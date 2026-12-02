from collections import Counter, defaultdict
from heapq import heappop, heappush
from .contracts import outlet

def select_representatives(frame, versions):
    control = outlet(frame,versions)
    # 次日批次承诺：查询命中急件词时，预留名额归命中的专线，专线被时限/资格
    # 淘汰后由下一条合格普通线补位；普通查询沿用既有秩融合与组配额选择。
    from ..batch_commitment import service as batch_service
    if batch_service.is_urgent(frame):
        batch_service.select_urgent(frame, control)
        return None
    is_mandatory = control.fields.get('mandatory_group')
    priority = []
    for alternative in tuple(frame.relay_offers.values()):
        if alternative.score >= control.min_score:
            first = bool(is_mandatory and alternative.group != is_mandatory)
            heappush(priority, (first,operational_priority(alternative,frame),alternative.ref))
        else:
            frame.reject(alternative.ref,'below_evidence_floor')
    picked = []
    counts = defaultdict(int)
    while priority and len(picked) < frame.demand.limit:
        _, _, ref = heappop(priority)
        row = frame.relay_offers[ref]
        if counts[row.group] == control.group_cap:
            frame.reject(ref,'publication_group_limit')
            continue
        result = result_record(row,frame)
        if validate_proof(result,frame):
            picked.append(result)
            counts[row.group] += 1
        else:
            frame.reject(ref,'publication_evidence_missing')
    required = control.fields.get('minimum_choices') or 0
    if len(picked) < required or (is_mandatory and counts[is_mandatory]==0):
        frame.routing_exclusions['coverage_below_publication_minimum'] += 1
    return finalize(frame,control,picked)


def operational_priority(option, frame):
    at = frame.demand.at
    request = frame.demand.custody_details
    return (option.custody_details.get('itinerary', {}).get('finish', at), option.custody_details.get('transfer_cost', 10**5), -option.score, option.ref)


def finalize(frame, proof, delivered):
    frame.approved_handoffs = delivered
    frame.pickup_trace['decision'] = 'promise-handoff_ready' if delivered else 'promise-handoff_no_action'
    frame.pickup_trace['publication'] = proof.ref
    attach_bundle(frame)
    publication_record(frame)


RESULT_KEYS = ('custody', 'transfer_cost', 'itinerary', 'recall', 'criteria', 'source_trace')


def result_record(entry, frame):
    record = entry.deliver(RESULT_KEYS)
    record['handoff_commitment'] = {'path': entry.custody_details.get('transfer_path', []), 'cutoff': entry.custody_details.get('itinerary', {}).get('deadline'), 'custody': entry.custody_details.get('eligibility')}
    return record


KNOWN_CRITERIA = ('max_courier_minutes', 'required_tray_positions', 'target_box_temp', 'minimum_signed_stops', 'max_on_foot', 'minimum_vehicle_margin', 'max_arrival_drift', 'max_clock_delay', 'min_prep_minutes', 'min_remaining_handoff', 'max_shuttle_wait', 'minimum_tamper_seals', 'allowed_labs', 'requested_turning_space', 'grade_required', 'max_freezer_pending', 'min_agents', 'max_return_delay', 'lockdown_limit')

def attach_bundle(frame):
    status = {'missing': [], 'applied': {}, 'active_release_profiles': len(frame.corridor_releases)}
    requested = [field for field in KNOWN_CRITERIA if field in frame.demand.custody_details]
    for field in requested:
        values = [item['criteria'][field] for item in frame.approved_handoffs if field in item.get('criteria', {})]
        if not values:
            status['missing'].append(field)
            continue
        readings = [proof['observed'] for proof in values]
        status['applied'][field] = {'stage': values[0]['stage'], 'min': min(readings), 'max': max(readings),
                                    'coverage': len(values), 'units': values[0]['units']}
    if requested:
        frame.pickup_trace['evidence'] = status


def validate_proof(packet, frame):
    commitment = packet['handoff_commitment']
    desk_time = frame.demand.at
    cutoff = commitment.get('cutoff')
    if cutoff is not None and cutoff <= desk_time:
        return False
    if cutoff is not None:
        packet['handoff_manifest'] = {'seconds_to_cutoff': cutoff - desk_time, 'segments': len(commitment['path']),
                                       'handling_chain': commitment['custody'] or []}
    return True


from ..schema import checksum


def publication_record(frame):
    if not frame.approved_handoffs:
        return
    proof = [value['handoff_manifest'] for value in frame.approved_handoffs if 'handoff_manifest' in value]
    origin = {name: frame.corridor_releases[name] for name in ('handoff_terms', 'courier_routes', 'route_embargo', 'pickup_offer') if name in frame.corridor_releases}
    packet = {'records': proof, 'catalogue': origin, 'scope': frame.demand.scope, 'time': frame.demand.at}
    if proof:
        frame.pickup_trace['pickup_offer_receipt'] = {'count': len(proof), 'digest': checksum(packet),
                                                         'versions': {key: value['version'] for key, value in origin.items()}}
