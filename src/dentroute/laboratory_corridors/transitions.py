from collections import defaultdict
from heapq import heappop, heappush

from ..schema import key
from ..schema import number
from .contracts import applicable


def shortest(origin, arcs, maximum):
    connections = defaultdict(list)
    for edge in arcs:
        fields = edge.values
        connections[fields['origin']].append((fields['target'], fields['cost'], edge.ref))
    settled = {}
    pending = [(0, (), origin)]
    while pending:
        distance, hops, position = heappop(pending)
        if position in settled:
            continue
        settled[position] = (distance, hops)
        for neighbor, increment, edge in connections[position]:
            cost = distance + increment
            if neighbor not in settled and cost <= maximum:
                heappush(pending, (cost, (*hops, edge), neighbor))
    return settled


def evaluate_transfers(frame, edges):
    edges = applicable(frame, edges)
    if not edges:
        for ref in tuple(frame.relay_offers):
            frame.reject(ref, 'corridor_unreachable')
        return
    origin = key(frame.demand.custody_details.get('pickup_from', edges[0].values['origin']), 'pickup_from')
    reachable = shortest(origin, edges, min(edge.values['cap'] for edge in edges))
    for reference, option in list(frame.relay_offers.items()):
        path = reachable.get(option.custody_details.get('hub'))
        if path is None:
            frame.reject(reference, 'corridor_unreachable')
            continue
        distance, edges = path
        frame.relay_offers[reference] = option.vote('courier_detour', 1 / (1 + distance),
                                                transfer_cost=distance, transfer_path=list(edges))




def check_signed_stops(record, minimum):
    measured = record.custody_details.get('signed_stops')
    if measured is None:
        return None
    minimum = number(minimum, 'minimum_signed_stops', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (2.0 + clearance)
    return 0.33 * ratio, {'units': 'count', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_corridor_walk(record, maximum):
    measured = record.custody_details.get('corridor_walk')
    if measured is None:
        return None
    maximum = number(maximum, 'max_on_foot', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (5.0 + clearance)
    return 0.31 * ratio, {'units': 'min', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_vehicle_margin(record, minimum):
    measured = record.custody_details.get('vehicle_margin')
    if measured is None:
        return None
    minimum = number(minimum, 'minimum_vehicle_margin', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (5.0 + clearance)
    return 0.32 * ratio, {'units': 'min', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_route_drift(record, maximum):
    measured = record.custody_details.get('route_drift')
    if measured is None:
        return None
    maximum = number(maximum, 'max_arrival_drift', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (6.0 + clearance)
    return 0.28 * ratio, {'units': 'min', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}


def operational_constraints(frame):
    checks = (
        ('minimum_signed_stops', check_signed_stops, 'signed_stops'),
        ('max_on_foot', check_corridor_walk, 'corridor_walk'),
        ('minimum_vehicle_margin', check_vehicle_margin, 'vehicle_margin'),
        ('max_arrival_drift', check_route_drift, 'route_drift'),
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
            explanations[field] = proof | {'field': metric, 'stage': 'laboratory_corridors'}
            credibility.append(weight)
        else:
            frame.relay_offers[ref] = entry.vote('laboratory_corridors_measurements', sum(credibility), criteria=explanations)


def assess(frame, policies):
    operational_constraints(frame)
    evaluate_transfers(frame, policies)
