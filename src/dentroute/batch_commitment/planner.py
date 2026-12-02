"""次日批次承诺清单的选择规则。

规则顺序（与业务叙述一一对应）：

1. 查询后段的急件词命中唯一一条专线；前段诊所别名展开受配额截断时，
   召回秩融合仍可能让普通备线排位反超，因此预留名额不按召回名次分配。
2. 名额留给急件专线：专线通过全部交接时限/资格/冻结闸门且截止时刻晚于
   查询时刻时，留在清单的预留位。
3. 专线一旦在交接时限或资格上被淘汰（含冻结、测量约束、钟点边界），
   预留位由召回排位最靠前的下一条合格普通线补位；没有合格普通线时
   批次空缺，给出显式 no_action 结论。
4. 签收点按诊所计数，同一诊所跨路线只算一个。
5. 批次截止取所选路线中最早的承诺截止；只有严格晚于查询时刻才签发。
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from ..schema import phrase, terms
from .contracts import DEFAULT_MARKERS


# 路线记录上可能承载“签收诊所”身份的字段名。参考数据可能使用其中任一命名，
# 解析层会把未登记但名字含 clinic 的列表字段同样收进 custody_details。
CLINIC_LIST_KEYS = (
    'signed_clinics', 'sign_clinics', 'signed_clinic_codes', 'clinic_codes',
    'clinic_refs', 'clinic_ids', 'clinic_names', 'stop_clinics', 'clinic_stops',
    'signoff_clinics', 'pickup_clinics', 'clinics',
)
STOP_RECORD_KEYS = ('sign_stops', 'stop_points', 'signed_stop_points', 'signoff_stops', 'stops')
CLINIC_IDENTITY_KEYS = ('clinic_code', 'clinic_ref', 'clinic_id', 'clinic_name',
                        'clinic', 'pickup_clinic', 'location_code')


@dataclass(frozen=True, slots=True)
class UrgentHit:
    marker: str
    position: int
    segment: str


def detect_urgent(query, markers=DEFAULT_MARKERS):
    """Return the earliest urgent marker hit in the normalized query, or None."""
    normalized = phrase(query or '')
    if not normalized:
        return None
    hits = []
    for marker in markers or DEFAULT_MARKERS:
        needle = phrase(marker)
        if not needle:
            continue
        start = normalized.find(needle)
        if start >= 0:
            hits.append((start, len(needle), needle))
    if not hits:
        return None
    start, length, marker = min(hits, key=lambda item: (item[0], item[1], item[2]))
    center = (start + length / 2) / max(1, len(normalized))
    segment = 'back' if center >= 0.5 else 'front'
    return UrgentHit(marker=marker, position=start, segment=segment)


def offer_text(offer):
    details = getattr(offer, 'custody_details', None) or {}
    pieces = [getattr(offer, 'label', '') or '', details.get('field', '') or '']
    keywords = details.get('keywords', ())
    if isinstance(keywords, str):
        keywords = (keywords,)
    pieces.extend(str(item) for item in keywords or ())
    return phrase(' '.join(pieces))


def marker_match(offer, marker):
    """Score how directly the urgent word hits a route's title/aliases/notes."""
    needle = phrase(marker)
    details = getattr(offer, 'custody_details', None) or {}
    label = phrase(getattr(offer, 'label', '') or '')
    field_text = phrase(details.get('field', '') or '')
    keywords = details.get('keywords', ())
    if isinstance(keywords, str):
        keywords = (keywords,)
    keyword_text = phrase(' '.join(str(item) for item in keywords or ()))
    channels = []
    score = 0.0
    if needle and needle in label:
        score += 3.0
        channels.append('label')
    if needle and needle in keyword_text:
        score += 2.0
        channels.append('keywords')
    if needle and needle in field_text:
        score += 1.0
        channels.append('field')
    if needle and needle in terms(label):
        score += 0.5
        channels.append('label_token')
    if needle and needle in terms(keyword_text):
        score += 0.5
        channels.append('keyword_token')
    return score, tuple(dict.fromkeys(channels))


def identify_dedicated(frame, hit):
    """Find the single dedicated line the urgent word hits.

    The pool covers surviving offers, offers dropped by the gate modules (so a
    disqualified dedicated line is still identifiable for the fallback trail)
    and withdrawal-only refs backed by raw inventory rows.
    """
    pool = dict(getattr(frame, 'relay_offers', {}) or {})
    pool.update(getattr(frame, 'dropped_offers', {}) or {})
    candidates = []
    for ref, offer in pool.items():
        score, channels = marker_match(offer, hit.marker)
        if score > 0:
            candidates.append((score, ref, channels, offer))
    inventory = (getattr(frame, 'internal', {}) or {}).get('courier_rows') or {}
    if isinstance(inventory, list):
        inventory = {row.get('ref'): row for row in inventory if isinstance(row, dict)}
    for ref, row in inventory.items():
        if ref in pool:
            continue
        offer = RowLikeOffer(row)
        score, channels = marker_match(offer, hit.marker)
        if score > 0:
            candidates.append((score, ref, channels, offer))
    if not candidates:
        return None, None, ()
    candidates.sort(key=lambda item: (-item[0], item[1]))
    _score, ref, channels, offer = candidates[0]
    return ref, offer, channels


@dataclass(frozen=True, slots=True)
class RowLikeOffer:
    """Adapter so raw published courier rows can be scored like CourierOffer."""
    ref: str
    label: str
    group: str
    custody_details: dict

    def __init__(self, row):
        object.__setattr__(self, 'ref', str(row.get('ref', '')))
        object.__setattr__(self, 'label', str(row.get('label', '') or ''))
        object.__setattr__(self, 'group', str(row.get('group', '') or ''))
        details = {key: value for key, value in row.items()
                   if key not in ('ref', 'label', 'group', 'starts', 'ends', 'quality')}
        object.__setattr__(self, 'custody_details', details)


def clinic_identities(offer):
    """Ordered, de-duplicated clinic codes signed for by one route."""
    details = getattr(offer, 'custody_details', None) or {}
    identities = []

    def add(value):
        code = phrase(str(value))
        if code and code not in identities:
            identities.append(code)

    for key in CLINIC_LIST_KEYS:
        value = details.get(key)
        if isinstance(value, (list, tuple)):
            for item in value:
                if isinstance(item, str):
                    add(item)
    for key in STOP_RECORD_KEYS:
        value = details.get(key)
        if isinstance(value, (list, tuple)):
            for stop in value:
                if isinstance(stop, str):
                    add(stop)
                elif isinstance(stop, dict):
                    code = (stop.get('clinic_code') or stop.get('clinic_ref') or stop.get('clinic_id')
                            or stop.get('clinic') or stop.get('clinic_name') or stop.get('location')
                            or stop.get('name'))
                    if code is not None:
                        add(code)
    if not identities:
        for key in CLINIC_IDENTITY_KEYS:
            value = details.get(key)
            if isinstance(value, str) and value.strip():
                add(value)
                break
    return tuple(identities)


def count_sign_off_clinics(selected):
    """Count sign-off points by clinic; the same clinic across routes counts once."""
    per_route = {ref: clinic_identities(offer) for ref, offer in selected}
    union = tuple(sorted({code for codes in per_route.values() for code in codes}))
    appearances = defaultdict(list)
    for ref, codes in per_route.items():
        for code in codes:
            appearances[code].append(ref)
    shared = tuple(sorted(code for code, refs in appearances.items() if len(set(refs)) > 1))
    reported_stops = 0
    for _ref, offer in selected:
        measured = (getattr(offer, 'custody_details', None) or {}).get('signed_stops')
        if isinstance(measured, (int, float)) and not isinstance(measured, bool):
            reported_stops += int(measured)
    return {
        'counting': 'clinic',
        'clinic_count': len(union),
        'clinics': list(union),
        'shared_clinics': list(shared),
        'stops_reported': reported_stops,
        'per_route': {ref: list(codes) for ref, codes in per_route.items()},
    }


def commitment_deadline(offer):
    details = getattr(offer, 'custody_details', None) or {}
    itinerary = details.get('itinerary')
    if isinstance(itinerary, dict) and itinerary.get('deadline') is not None:
        return itinerary['deadline']
    return details.get('handoff_by')


def earliest_deadline(offers):
    known = []
    for offer in offers:
        deadline = commitment_deadline(offer)
        if isinstance(deadline, int) and not isinstance(deadline, bool):
            known.append((deadline, getattr(offer, 'ref', None)))
    if not known:
        return None, None
    deadline, ref = min(known, key=lambda item: (item[0], str(item[1] or '')))
    return deadline, ref


def deadline_is_later(deadline, at):
    return deadline is None or deadline > at


def ordinary_order(offers):
    """Recall ranking order: fused score descending, record ref as tie-break."""
    return sorted(offers.values(), key=lambda offer: (-offer.score, offer.ref))


@dataclass(slots=True)
class BatchSelection:
    picked: list = field(default_factory=list)          # list[CourierOffer]
    roles: dict = field(default_factory=dict)           # ref -> role
    dedicated_ref: str | None = None
    dedicated_channels: tuple = ()
    outcome: str = 'no_dedicated_hit'
    elimination_reason: str | None = None
    replacement_ref: str | None = None
    order: list = field(default_factory=list)


def select_batch(frame, control, config):
    """Apply the reserved urgent slot with qualified ordinary fallback."""
    at = frame.demand.at
    limit = max(1, min(int(frame.demand.limit), 20))
    markers = getattr(config, 'markers', None) or DEFAULT_MARKERS
    hit = detect_urgent(frame.demand.query, markers)
    selection = BatchSelection()
    if hit is None:
        # Not an urgent batch: the caller keeps the ordinary publication result.
        return selection

    selection.order = [offer.ref for offer in ordinary_order(frame.relay_offers)]
    dedicated_ref, _dedicated_offer, channels = identify_dedicated(frame, hit)
    selection.dedicated_ref = dedicated_ref
    selection.dedicated_channels = channels

    cap = max(1, int(getattr(control, 'group_cap', 20) or 20))
    raw_floor = getattr(control, 'min_score', -10)
    floor = float(raw_floor if raw_floor is not None else -10)
    counts = defaultdict(int)
    picked_refs = set()

    def eligible(offer):
        if offer.score < floor:
            frame.reject(offer.ref, 'below_evidence_floor')
            return False
        if counts[offer.group] >= cap:
            frame.reject(offer.ref, 'publication_group_limit')
            return False
        deadline = commitment_deadline(offer)
        if not deadline_is_later(deadline, at):
            frame.reject(offer.ref, 'batch_deadline_expired')
            return False
        return True

    def take(offer, role):
        selection.picked.append(offer)
        selection.roles[offer.ref] = role
        picked_refs.add(offer.ref)
        counts[offer.group] += 1

    survivors = frame.relay_offers
    dedicated_committed = False
    if dedicated_ref is not None:
        dedicated_offer = survivors.get(dedicated_ref)
        if dedicated_offer is not None and eligible(dedicated_offer):
            take(dedicated_offer, 'urgent_dedicated')
            selection.outcome = 'dedicated_committed'
            dedicated_committed = True
        else:
            # eligible() already recorded the precise rejection reason when the
            # line was still live; a missing offer means an earlier gate dropped it.
            selection.elimination_reason = (
                frame.excluded_refs.get(dedicated_ref)
                or ('withdrawn' if dedicated_ref in getattr(frame, 'withdrawn', set()) else 'not_recalled'))
            frame.routing_exclusions['urgent_dedicated_unavailable'] += 1

    # Fill the reserved slot (when the dedicated is gone) and the remaining list
    # with the next qualified ordinary lines in recall-ranking order.
    queue = [offer for offer in ordinary_order(survivors) if offer.ref != dedicated_ref]
    fallback_filled = False
    for offer in queue:
        if len(selection.picked) >= limit:
            break
        if offer.ref in picked_refs:
            continue
        if not eligible(offer):
            continue
        if dedicated_ref is not None and not dedicated_committed and not fallback_filled:
            take(offer, 'urgent_slot_fallback')
            selection.outcome = 'ordinary_fallback'
            selection.replacement_ref = offer.ref
            fallback_filled = True
            frame.routing_exclusions['urgent_slot_fallback_filled'] += 1
        else:
            take(offer, 'ordinary_backup')

    if not selection.picked:
        selection.outcome = 'vacant' if dedicated_ref is not None else 'no_action'
    elif dedicated_ref is None:
        selection.outcome = 'ordinary_only'
    elif selection.outcome == 'no_dedicated_hit':
        # The dedicated was identified but neither it nor any ordinary line qualified.
        selection.outcome = 'vacant'
    return selection


def build_manifest(frame, selection, *, mode, markers=DEFAULT_MARKERS):
    """Assemble the serializable batch commitment manifest."""
    at = frame.demand.at
    selected_pairs = [(offer.ref, offer) for offer in selection.picked]
    deadline, deadline_ref = earliest_deadline(selection.picked)
    issuable = bool(selection.picked) and deadline_is_later(deadline, at)
    sign_off = count_sign_off_clinics(selected_pairs)
    hit = detect_urgent(frame.demand.query, markers)
    manifest = {
        'mode': mode,
        'status': 'issued' if issuable else 'withheld',
        'decision': 'batch_commitment_issued' if issuable else 'batch_commitment_no_action',
        'query_at': at,
        'limit': frame.demand.limit,
        'urgent': None,
        'reservation': None,
        'deadline': deadline,
        'deadline_ref': deadline_ref,
        'seconds_to_deadline': (deadline - at) if isinstance(deadline, int) else None,
        'issuable': issuable,
        'sign_off': sign_off,
        'items': [ref for ref, _ in selected_pairs],
        'roles': dict(selection.roles),
    }
    if hit is not None:
        manifest['urgent'] = {
            'marker': hit.marker,
            'position': hit.position,
            'segment': hit.segment,
            'dedicated_ref': selection.dedicated_ref,
            'match_channels': list(selection.dedicated_channels),
        }
        manifest['reservation'] = {
            'slot': 'urgent',
            'reserved_ref': selection.dedicated_ref,
            'selected_ref': selection.picked[0].ref if selection.picked else None,
            'outcome': selection.outcome,
            'elimination_reason': selection.elimination_reason,
            'replacement_ref': selection.replacement_ref,
            'recall_order': selection.order,
        }
    return manifest


class RecordOffer:
    """Adapter for already-materialized result records."""

    def __init__(self, record):
        self.ref = record.get('ref', '')
        self.label = record.get('label', '') or ''
        self.group = record.get('group', '') or ''
        self.score = float(record.get('score', 0.0) or 0.0)
        details = dict(record)
        commitment = record.get('handoff_commitment') or {}
        if commitment.get('cutoff') is not None:
            itinerary = dict(details.get('itinerary') or {})
            itinerary['deadline'] = commitment['cutoff']
            details['itinerary'] = itinerary
        self.custody_details = details


def build_standard_manifest(frame):
    """Manifest for a non-urgent promise-handoff result list."""
    records = frame.approved_handoffs or []
    pairs = []
    for record in records:
        ref = record.get('ref')
        offer = frame.relay_offers.get(ref) or frame.dropped_offers.get(ref) or RecordOffer(record)
        pairs.append((ref, offer))
    deadline, deadline_ref = earliest_deadline([offer for _, offer in pairs])
    at = frame.demand.at
    issuable = bool(records) and deadline_is_later(deadline, at)
    return {
        'mode': 'standard',
        'status': 'issued' if issuable else 'withheld',
        'decision': 'batch_commitment_issued' if issuable else 'batch_commitment_no_action',
        'query_at': at,
        'limit': frame.demand.limit,
        'urgent': None,
        'reservation': None,
        'deadline': deadline,
        'deadline_ref': deadline_ref,
        'seconds_to_deadline': (deadline - at) if isinstance(deadline, int) else None,
        'issuable': issuable,
        'sign_off': count_sign_off_clinics(pairs),
        'items': [ref for ref, _ in pairs if ref is not None],
        'roles': {ref: 'publication' for ref, _ in pairs if ref is not None},
    }
