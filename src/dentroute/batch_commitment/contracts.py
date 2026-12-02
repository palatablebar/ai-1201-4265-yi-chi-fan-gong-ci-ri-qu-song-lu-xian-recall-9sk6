"""次日批次承诺清单的发布配置。

批次层不新增业务表语义之外的硬依赖：标记词、预留名额与发布门槛都可以由
``batch_commitment`` 配置行覆盖；缺省时使用与业务叙述一致的内置规则。
"""
from __future__ import annotations

from dataclasses import dataclass

from ..schema import ContractError, active, integer, key, number, phrase, strings, temporal, text


DEFAULT_MARKERS = ('急件',)
DEFAULT_RESERVED_SLOTS = 1
DEFAULT_GROUP_CAP = 20
DEFAULT_MIN_SCORE = -10


@dataclass(frozen=True, slots=True)
class BatchEdition:
    ref: str
    group_cap: int
    min_score: float
    reserved_slots: int
    markers: tuple[str, ...]
    starts: int
    ends: int | None

    @classmethod
    def parse(cls, data):
        allowed = {'ref', 'group_cap', 'min_score', 'reserved_slots', 'markers', 'starts', 'ends'}
        unsupported = data.keys() - allowed
        if unsupported:
            raise ContractError('unknown_batch_field', min(unsupported))
        start, end = temporal(data)
        markers = strings(data.get('markers', DEFAULT_MARKERS), 'markers',
                          lambda item, name: phrase(text(item, name, 32)))
        if not markers:
            raise ContractError('invalid_batch_marker', 'at least one urgent marker is required')
        return cls(key(data.get('ref'), 'ref'),
                   integer(data.get('group_cap', DEFAULT_GROUP_CAP), 'group_cap', 1, 20),
                   number(data.get('min_score', DEFAULT_MIN_SCORE), 'min_score', -40, 40),
                   integer(data.get('reserved_slots', DEFAULT_RESERVED_SLOTS), 'reserved_slots', 0, 20),
                   markers, start, end)

    def dump(self):
        return dict(ref=self.ref, group_cap=self.group_cap, min_score=self.min_score,
                    reserved_slots=self.reserved_slots, markers=list(self.markers),
                    starts=self.starts, ends=self.ends)


def resolve_config(rows, at):
    """Pick the active edition with the newest start (ties by ref), like M7 outlet."""
    editions = []
    for row in rows or ():
        if isinstance(row, BatchEdition):
            edition = row
        elif isinstance(row, dict):
            edition = BatchEdition.parse(row)
        else:
            continue
        if active(edition, at):
            editions.append(edition)
    if editions:
        return min(editions, key=lambda row: (-row.starts, row.ref))
    return BatchEdition('batch-default', DEFAULT_GROUP_CAP, DEFAULT_MIN_SCORE,
                        DEFAULT_RESERVED_SLOTS, DEFAULT_MARKERS, 0, None)


def verify(row, existing):
    for ref, preceding in existing.items():
        if ref == row.ref:
            continue
        shared_period = (preceding.get('ends') is None or row.starts < preceding['ends']) and (
            row.ends is None or preceding['starts'] < row.ends)
        if shared_period:
            raise ContractError('overlapping_batch_config', ref)
