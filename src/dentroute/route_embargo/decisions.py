from ..schema import number
from .contracts import applicable


def evaluate_restrictions(frame, policies):
    effective = applicable(frame, policies)
    by_target = {}
    for notice in effective:
        by_target.setdefault(notice.values['target'], []).append(notice)
    for reference, candidate in list(frame.relay_offers.items()):
        matches = [*by_target.get(reference, ()), *by_target.get('group:' + candidate.group, ())]
        if not matches:
            continue
        decision = min(matches, key=lambda p: (p.values['mode'] != 'deny', p.lane != frame.demand.scope,
                                                 -p.starts, p.ref))
        if decision.values['mode'] == 'deny':
            frame.reject(reference, 'handoff_frozen')
            frame.pickup_trace.setdefault('operational_reasons', []).append(decision.values['why'])
        else:
            frame.relay_offers[reference] = candidate.vote('dispatch_open', decision.weight, release_notice=decision.ref)
    if 'operational_reasons' in frame.pickup_trace:
        frame.pickup_trace['operational_reasons'] = sorted(set(frame.pickup_trace['operational_reasons']))




def check_freezer_pending(record, maximum):
    measured = record.custody_details.get('freezer_pending')
    if measured is None:
        return None
    maximum = number(maximum, 'max_freezer_pending', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (2.0 + clearance)
    return 0.37 * ratio, {'units': 'count', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_handoff_agents(record, minimum):
    measured = record.custody_details.get('handoff_agents')
    if measured is None:
        return None
    minimum = number(minimum, 'min_agents', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (2.0 + clearance)
    return 0.31 * ratio, {'units': 'count', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_return_delay(record, maximum):
    measured = record.custody_details.get('return_delay')
    if measured is None:
        return None
    maximum = number(maximum, 'max_return_delay', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (9.0 + clearance)
    return 0.29 * ratio, {'units': 'min', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_lockdown_reach(record, maximum):
    measured = record.custody_details.get('lockdown_reach')
    if measured is None:
        return None
    maximum = number(maximum, 'lockdown_limit', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (3.0 + clearance)
    return 0.29 * ratio, {'units': 'km', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}


def operational_constraints(frame):
    checks = (
        ('max_freezer_pending', check_freezer_pending, 'freezer_pending'),
        ('min_agents', check_handoff_agents, 'handoff_agents'),
        ('max_return_delay', check_return_delay, 'return_delay'),
        ('lockdown_limit', check_lockdown_reach, 'lockdown_reach'),
    )
    filtered = [(field, evaluator, metric, frame.demand.custody_details[field]) for field, evaluator, metric in checks
                if field in frame.demand.custody_details]
    if not filtered:
        return
    for ref, entry in list(frame.relay_offers.items()):
        explanations = dict(entry.custody_details.get('criteria', {}))
        credibility = []
        for field, verify, metric, value in filtered:
            admissible = verify(entry, value)
            if admissible is None:
                frame.reject(ref, metric + '_constraint')
                break
            weight, proof = admissible
            explanations[field] = proof | {'field': metric, 'stage': 'route_embargo'}
            credibility.append(weight)
        else:
            frame.relay_offers[ref] = entry.vote('route_embargo_measurements', sum(credibility), criteria=explanations)


def assess(frame, policies):
    operational_constraints(frame)
    evaluate_restrictions(frame, policies)
