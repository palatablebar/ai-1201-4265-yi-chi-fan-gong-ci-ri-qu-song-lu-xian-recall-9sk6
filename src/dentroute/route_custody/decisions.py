from ..schema import phrase, strings, text
from ..schema import number
from .contracts import applicable


def evaluate_eligibility(frame, policies):
    settings = applicable(frame, policies)
    if not settings:
        return
    approved_handoffs = settings[0]
    for reference, entry in list(frame.relay_offers.items()):
        offered = set(approved_handoffs.values['offers'])
        defaults = approved_handoffs.values['requires']
        requested = frame.demand.custody_details.get('handoff_grade', defaults)
        if isinstance(requested, str):
            requested = (requested,)
        needed = set(strings(requested, 'handoff_grade', lambda value, name: phrase(text(value, name))))
        supported = set(entry.custody_details.get('custody', ())) & offered
        absent = sorted(needed - supported)
        if absent:
            if supported or not approved_handoffs.values['unknown']:
                frame.reject(reference, 'custody_class')
                continue
            frame.routing_exclusions['unverified_capability'] += 1
        points = len(needed & supported) / max(1, len(needed))
        frame.relay_offers[reference] = entry.vote('sealed_transfer', points * approved_handoffs.weight,
                                              eligibility=sorted(needed & supported))




def check_tamper_seals(record, minimum):
    measured = record.custody_details.get('tamper_seals')
    if measured is None:
        return None
    minimum = number(minimum, 'minimum_tamper_seals', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (2.0 + clearance)
    return 0.32 * ratio, {'units': '件', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_lab_gates(record, maximum):
    measured = record.custody_details.get('lab_gates')
    if measured is None:
        return None
    maximum = number(maximum, 'allowed_labs', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (3.0 + clearance)
    return 0.32 * ratio, {'units': 'count', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_turning_space(record, minimum):
    measured = record.custody_details.get('turning_space')
    if measured is None:
        return None
    minimum = number(minimum, 'requested_turning_space', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (16.0 + clearance)
    return 0.27 * ratio, {'units': 'cm', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_chain_grade(record, minimum):
    measured = record.custody_details.get('chain_grade')
    if measured is None:
        return None
    minimum = number(minimum, 'grade_required', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (2.0 + clearance)
    return 0.36 * ratio, {'units': 'grade', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}


def operational_constraints(frame):
    checks = (
        ('minimum_tamper_seals', check_tamper_seals, 'tamper_seals'),
        ('allowed_labs', check_lab_gates, 'lab_gates'),
        ('requested_turning_space', check_turning_space, 'turning_space'),
        ('grade_required', check_chain_grade, 'chain_grade'),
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
            explanations[field] = proof | {'field': metric, 'stage': 'route_custody'}
            credibility.append(weight)
        else:
            frame.relay_offers[ref] = entry.vote('route_custody_measurements', sum(credibility), criteria=explanations)


def assess(frame, policies):
    operational_constraints(frame)
    evaluate_eligibility(frame, policies)
