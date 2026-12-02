"""批次承诺模块入口：发布补丁协议 + 查询时的批次规划。

``STAGE = 'batch_commitment'`` 可以随发布请求写入 SQLite 台账（与其他模块
一样的全量替换补丁协议），但它不加入 desk 的评估 ORDER：承诺清单始终由
``promise-handoff`` 主链路在 M7 交付选择处调用本模块生成，避免改变既有
七个模块的版本摘要契约。
"""
from __future__ import annotations

from collections import Counter
import json

from ..pickup_offer.contracts import HandoffEdition
from ..schema import ContractError, encode, key
from .contracts import BatchEdition, resolve_config, verify
from .planner import (
    build_manifest,
    build_standard_manifest,
    detect_urgent,
    select_batch,
)

STAGE = 'batch_commitment'


def apply_patch(previous, changes, revision):
    stored = {row['ref']: row for row in previous}
    failed = []
    refs = Counter(row.get('ref') for row in changes if isinstance(row, dict) and isinstance(row.get('ref'), str))
    for position, change in enumerate(changes, 1):
        try:
            if not isinstance(change, dict):
                raise ContractError('invalid_row', 'expected an object')
            reference = key(change.get('ref'), 'ref')
            if refs[reference] > 1:
                raise ContractError('duplicate_patch_key', reference)
            if change.get('delete') is True:
                if change.keys() != {'ref', 'delete'}:
                    raise ContractError('ambiguous_tombstone', reference)
                if reference not in stored:
                    raise ContractError('missing_tombstone', reference)
                del stored[reference]
                continue
            record = BatchEdition.parse(change)
            verify(record, stored)
            stored[reference] = json.loads(encode(record.dump()))
        except ContractError as rejected:
            failed.append({'row': position, 'code': rejected.code, 'detail': str(rejected)})
    return [stored[ref] for ref in sorted(stored)], failed


def config_for(frame, rows=()):
    source = rows or (frame.internal or {}).get('batch_config_rows') or ()
    return resolve_config(source, frame.demand.at)


def is_urgent(frame):
    config = config_for(frame)
    return detect_urgent(frame.demand.query, config.markers) is not None


def select_urgent(frame, control=None, batch_rows=()):
    """Run the reserved-slot batch selection and materialize the M7 result shape."""
    config = config_for(frame, batch_rows)
    if control is None:
        control = HandoffEdition('batch-delivery', config.group_cap, config.min_score,
                                 0, None, {})
    selection = select_batch(frame, control, config)
    manifest = build_manifest(frame, selection, mode='urgent_reserved', markers=config.markers)
    frame.batch_manifest = manifest
    frame.pickup_trace['batch_commitment'] = manifest

    # Reuse the M7 record contract so each batch item carries the same
    # custody / itinerary / criteria / source_trace shape as ordinary results.
    from ..pickup_offer import publication as offer_publication
    records = []
    for offer in selection.picked:
        record = offer_publication.result_record(offer, frame)
        if offer_publication.validate_proof(record, frame):
            records.append(record)
        else:
            frame.reject(offer.ref, 'publication_evidence_missing')
    offer_publication.finalize(frame, control, records)

    # finalize() owns the generic decision wording; keep the batch verdict aligned
    # with the actually materialized items.
    manifest['items'] = [record['ref'] for record in records]
    manifest['status'] = 'issued' if records and manifest['issuable'] else 'withheld'
    manifest['decision'] = ('batch_commitment_issued' if manifest['status'] == 'issued'
                             else 'batch_commitment_no_action')
    frame.pickup_trace['batch_decision'] = manifest['decision']
    frame.pickup_trace['batch_commitment'] = manifest
    return frame.approved_handoffs


def attach_manifest(frame):
    """Attach the batch manifest after the standard M7 publication ran."""
    if frame.batch_manifest is not None:
        frame.pickup_trace.setdefault('batch_commitment', frame.batch_manifest)
        return frame.batch_manifest
    if is_urgent(frame):
        return select_urgent(frame)
    manifest = build_standard_manifest(frame)
    frame.batch_manifest = manifest
    frame.pickup_trace['batch_commitment'] = manifest
    frame.pickup_trace['batch_decision'] = manifest['decision']
    return manifest


def evaluate(frame, source=None):
    """Module-style entry used by regression tests and the desk safety path."""
    rows = list(source or ())
    if rows:
        frame.internal['batch_config_rows'] = rows
    attach_manifest(frame)
    return frame.batch_manifest
