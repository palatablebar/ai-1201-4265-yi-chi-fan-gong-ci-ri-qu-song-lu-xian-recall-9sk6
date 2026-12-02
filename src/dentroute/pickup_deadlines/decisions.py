from ..schema import instant
from ..schema import number
from .contracts import applicable


def evaluate_window(frame, policies):
    windows = applicable(frame, policies)
    if not windows:
        return
    calendar = windows[0]
    contract = calendar.values
    wanted = instant(frame.demand.custody_details.get('pickup_at', frame.demand.at), 'pickup_at')
    # A request may reserve a future window, but the calendar cannot supply a past reservation.
    first = max(frame.demand.at, wanted)
    for reference, action in list(frame.relay_offers.items()):
        opens = action.custody_details.get(contract['start_field'])
        stops = action.custody_details.get(contract['end_field'])
        if opens is None or stops is None:
            frame.reject(reference, 'missing_window')
            continue
        begins = max(opens, first)
        latest = stops - contract['cutoff']
        ends = begins + contract['span']
        if not opens < stops or begins >= latest or ends > latest:
            frame.reject(reference, 'handoff_cutoff')
            continue
        slack = latest - ends
        weight = window_value(begins, first, slack, calendar.weight)
        frame.relay_offers[reference] = action.vote('handoff_slack', weight,
                                                itinerary={'opens': opens, 'start': begins, 'finish': ends, 'deadline': latest})


def window_value(begins, first, slack, weight):
    return weight * .8 / (1 + (begins - first) / 10) + min(.2, slack / 120)

def check_release_clock(record, maximum):
    measured = record.custody_details.get('release_clock')
    if measured is None:
        return None
    maximum = number(maximum, 'max_clock_delay', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (5.0 + clearance)
    return 0.33 * ratio, {'units': 'min', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_pack_time(record, minimum):
    measured = record.custody_details.get('pack_time')
    if measured is None:
        return None
    minimum = number(minimum, 'min_prep_minutes', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (4.0 + clearance)
    return 0.29 * ratio, {'units': 'min', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_remaining_handoff(record, minimum):
    measured = record.custody_details.get('remaining_handoff')
    if measured is None:
        return None
    minimum = number(minimum, 'min_remaining_handoff', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (8.0 + clearance)
    return 0.37 * ratio, {'units': 'min', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_shuttle_wait(record, maximum):
    measured = record.custody_details.get('shuttle_wait')
    if measured is None:
        return None
    maximum = number(maximum, 'max_shuttle_wait', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (8.0 + clearance)
    return 0.3 * ratio, {'units': 'min', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}


def operational_constraints(frame):
    checks = (
        ('max_clock_delay', check_release_clock, 'release_clock'),
        ('min_prep_minutes', check_pack_time, 'pack_time'),
        ('min_remaining_handoff', check_remaining_handoff, 'remaining_handoff'),
        ('max_shuttle_wait', check_shuttle_wait, 'shuttle_wait'),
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
            explanations[field] = proof | {'field': metric, 'stage': 'pickup_deadlines'}
            credibility.append(weight)
        else:
            frame.relay_offers[ref] = entry.vote('pickup_deadlines_measurements', sum(credibility), criteria=explanations)


def assess(frame, policies):
    operational_constraints(frame)
    evaluate_window(frame, policies)
