from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import time

from .schema import ContractError, checksum, encode


DDL = '''
CREATE TABLE IF NOT EXISTS heads (id INTEGER PRIMARY KEY CHECK (id=1), revision INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS releases (
    revision INTEGER PRIMARY KEY, parent INTEGER NOT NULL, restored_from INTEGER,
    reason TEXT NOT NULL, published INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS profiles (
    stage TEXT NOT NULL, revision INTEGER NOT NULL, digest TEXT NOT NULL, rows TEXT NOT NULL,
    PRIMARY KEY (stage, revision));
CREATE TABLE IF NOT EXISTS bindings (
    release INTEGER NOT NULL REFERENCES releases(revision), stage TEXT NOT NULL, profile INTEGER NOT NULL,
    PRIMARY KEY (release, stage), FOREIGN KEY (stage, profile) REFERENCES profiles(stage, revision));
CREATE TABLE IF NOT EXISTS postings (
    stage TEXT NOT NULL, profile INTEGER NOT NULL, token TEXT NOT NULL, ref TEXT NOT NULL,
    PRIMARY KEY(stage, profile, token, ref), FOREIGN KEY (stage, profile) REFERENCES profiles(stage, revision));
CREATE TABLE IF NOT EXISTS profile_cells (
    stage TEXT NOT NULL, version INTEGER NOT NULL, ref TEXT NOT NULL, encoded TEXT NOT NULL,
    PRIMARY KEY(stage,version,ref), FOREIGN KEY(stage,version) REFERENCES profiles(stage,revision));
CREATE TABLE IF NOT EXISTS withdrawals (
    ref TEXT PRIMARY KEY, blocked INTEGER NOT NULL CHECK (blocked IN (0, 1)), revision INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS commands (command_id TEXT PRIMARY KEY, digest TEXT NOT NULL, receipt TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lookups (
    id INTEGER PRIMARY KEY, actor TEXT NOT NULL, revision INTEGER NOT NULL, thread TEXT,
    clue TEXT, scope TEXT NOT NULL, search_at INTEGER NOT NULL, count INTEGER NOT NULL,
    experiment TEXT, arm TEXT, outcome_epoch TEXT);
CREATE INDEX IF NOT EXISTS conversation_latest ON lookups(actor, thread, id DESC);



INSERT OR IGNORE INTO heads VALUES (1, 0);
INSERT OR IGNORE INTO releases VALUES (0, 0, NULL, 'initial', 0);
'''


class HandoffRegister:
    def __init__(self, filename):
        self.filename = Path(filename)
        self.filename.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript(DDL)

    def connect(self):
        db = sqlite3.connect(self.filename, timeout=6, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        return db

    @contextmanager
    def transaction(self, *, change=False):
        with closing(self.connect()) as db:
            db.execute('BEGIN IMMEDIATE' if change else 'BEGIN')
            try:
                yield db
            except BaseException:
                db.rollback()
                raise
            else:
                db.commit()

    @staticmethod
    def head(db):
        return db.execute('SELECT revision FROM heads WHERE id=1').fetchone()[0]

    @staticmethod
    def read_profiles(db, release):
        records = {}
        joined = db.execute("""
            SELECT p.stage,p.revision,p.digest FROM bindings live
            JOIN profiles p ON live.stage=p.stage AND live.profile=p.revision
            WHERE live.release=? ORDER BY p.stage
        """, [release])
        for stage, version, signature in joined:
            rows = db.execute('SELECT encoded FROM profile_cells WHERE stage=? AND version=? ORDER BY ref', [stage,version])
            records[stage] = version, signature, [json.loads(encoded) for encoded, in rows]
        return records

    @staticmethod
    def find_refs(db, stage, profile, clinic_terms):
        statement = 'SELECT ref FROM postings WHERE token=? AND stage=? AND profile=?'
        result = set()
        for term in clinic_terms:
            result.update(ref for ref, in db.execute(statement, [term,stage,profile]))
        return result

    @staticmethod
    def withdrawal_refs(db):
        listed = db.execute('SELECT ref, blocked FROM withdrawals')
        return {ref for ref,status in listed if status}

    @staticmethod
    def load_replay(db, command_id, digest):
        matches = tuple(db.execute('SELECT digest,receipt FROM commands WHERE command_id=?', (command_id,)))
        for saved, reference in matches:
            if saved != digest:
                raise ContractError('command_conflict', command_id)
            return json.loads(reference)
        return None

    @staticmethod
    def build_profile(db, stage, revision, before, rows, index):
        profile, old = before
        digest = checksum(rows)
        db.execute('INSERT INTO profiles(stage, revision, digest, rows) VALUES (?,?,?,?)', (stage,revision,digest,'[]'))
        if not rows:
            return digest
        previous = {row['ref']: row for row in old}
        delta = []
        for row in rows:
            identifier = row['ref']
            same = previous.get(identifier) == row
            db.execute('INSERT INTO profile_cells VALUES(?,?,?,?)', (stage, revision, identifier, encode(row)))
            if index and same:
                db.execute("""
                    INSERT INTO postings SELECT stage, ?, token, ref FROM postings
                    WHERE stage=? AND profile=? AND ref=?
                """,(revision,stage,profile,identifier))
            elif index:
                delta.append(row)
        if index:
            db.executemany('INSERT INTO postings VALUES(?,?,?,?)', ((stage,revision,term,ref) for ref,term in index(delta)))
        return digest

    @staticmethod
    def commit_release(db, revision, preceding_handoff, base, reason, bindings, withdrawals):
        fact = {'new':revision,'parent':preceding_handoff,'source':base,'why':reason,'timestamp':int(time.time())}
        db.execute('INSERT INTO releases VALUES (:new,:parent,:source,:why,:timestamp)',fact)
        for name, profile in bindings.items():
            db.execute('INSERT INTO bindings(release,stage,profile) VALUES (:release,:name,:profile)',
                       dict(release=revision,name=name,profile=profile))
        for ref, block in sorted(withdrawals.items()):
            db.execute('INSERT OR REPLACE INTO withdrawals(ref,blocked,revision) VALUES (?,?,?)',[ref,int(block),revision])
        if db.execute('UPDATE heads SET revision=? WHERE id=1 AND revision=?',[revision,preceding_handoff]).rowcount != 1:
            raise ContractError('revision_conflict', 'head changed while preparing the snapshot')

    @staticmethod
    def remembered(db, demand):
        if not demand.thread:
            return {}
        row = db.execute('''SELECT clue, scope, search_at FROM lookups
                            WHERE actor=? AND thread=? AND scope=? AND search_at <= ?
                            ORDER BY search_at DESC, id DESC LIMIT 1''',
                         (demand.actor, demand.thread, demand.scope, demand.at)).fetchone()
        return dict(row) if row else {}



    @staticmethod
    def record_lookup(db, demand, revision, clue, results, allocation):
        experiment, arm, epoch = allocation or (None, None, None)
        cursor = db.execute('''INSERT INTO lookups(actor, revision, thread, clue, scope, search_at, count,
                                                   experiment, arm, outcome_epoch) VALUES (?,?,?,?,?,?,?,?,?,?)''',
                            (demand.actor, revision, demand.thread, clue if demand.thread else None, demand.scope,
                             demand.at, results, experiment, arm, epoch))
        return cursor.lastrowid
