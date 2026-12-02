from collections import Counter, defaultdict
from math import log1p
import re

from ..schema import CourierOffer, active, instant, number, phrase, terms

class Shelf:
    def __init__(self, listings):
        self.listings = tuple(listings)

    def lexical(self, frame, eligible):
        wanted = tuple(dict.fromkeys(frame.clinic_terms))
        keys = set(wanted)
        phrase_tokens = tuple(terms(frame.demand.query))
        for ref, listing in eligible.items():
            if frame.indexed is not None and ref not in frame.indexed:
                continue
            description = listing.token_weights()
            active = keys & description.keys()
            if not active:
                continue
            text_chain = tuple(terms(listing.label+' '+listing.field))
            passages = {pair for pair in zip(text_chain,text_chain[1:])}
            aligned = sum(pair in passages for pair in zip(phrase_tokens,phrase_tokens[1:]))
            weights = {word:description[word] / (1 + wanted.index(word)/9) for word in active}
            strength = sum(weights.values()) / (1 + max(0,len(wanted)-len(active))/4)
            tie_breaker = .15*listing.quality / (1 + len(text_chain)/55)
            yield listing, strength + min(1., aligned / 4) + tie_breaker, weights


def lexical_candidates(frame, rows):
    shelf = Shelf(rows)
    visible = {}
    for row in shelf.listings:
        if row.ref in frame.withdrawn or not active(row, frame.demand.at):
            continue
        if permitted(frame, row):
            visible[row.ref] = row
    scores = list(shelf.lexical(frame, visible))
    for row, weight, hits in scores:
        custody_details = row.custody_details | {'starts': row.starts, 'ends': row.ends, 'field': row.field,
                             'keywords': row.keywords, 'matched': sorted(hits)}
        frame.relay_offers[row.ref] = CourierOffer(row.ref, row.label, row.group, custody_details).vote('lexical', weight)
    augment(frame, visible)
    operational_constraints(frame)


def permitted(frame, row):
    return True
RRF_OFFSET = 8
LEXICAL_WEIGHT = 0.75
DOMAIN_WEIGHT = 1.0
DOMAIN_LABEL = 'laboratory_corridors'

def domain_lane(frame, inventory):
    # The corridor registry can add non-textual handoffs that the query never names.
    paths = frame.internal.get('route_distance', {})
    results = []
    for ref, row in inventory.items():
        stop = row.custody_details.get('hub')
        if stop not in paths or 'chain' not in row.custody_details.get('custody', ()):
            continue
        remain = row.custody_details.get('handoff_by', 0) - frame.demand.at
        if remain > 0:
            results.append((remain / (1 + paths[stop][0]), ref))
    return ordered(results)


def ordered(scored):
    above_zero = (pair for pair in scored if pair[0] > 0)
    return tuple(ref for _, ref in sorted(above_zero, key=lambda pair: (-pair[0], pair[1]))[:120])


def reciprocal(lanes):
    sums = defaultdict(float)
    for weight, ranking in lanes:
        for position, ref in enumerate(dict.fromkeys(ranking), 1):
            sums[ref] += weight / (RRF_OFFSET + position)
    return dict(sums)


def augment(frame, visible):
    rank_based = tuple(item.ref for item in frame.ordered())
    policy_based = domain_lane(frame, visible)
    fused = reciprocal(((LEXICAL_WEIGHT, rank_based), (DOMAIN_WEIGHT, policy_based)))
    for ref, normal in fused.items():
        previous = frame.relay_offers.get(ref)
        listing = visible[ref]
        if previous is None:
            custody_details = listing.custody_details | {'starts': listing.starts, 'ends': listing.ends, 'field': listing.field,
                                     'keywords': listing.keywords, 'matched': []}
        else:
            custody_details = previous.custody_details
        methods = tuple(method for method, ordering in (('term', rank_based), (DOMAIN_LABEL, policy_based)) if ref in ordering)
        frame.relay_offers[ref] = CourierOffer(ref, listing.label, listing.group, custody_details | {'recall': methods}).vote('rank_fusion', normal * RRF_OFFSET)
    frame.pickup_trace['recall'] = {'terms': len(rank_based), DOMAIN_LABEL: len(policy_based)}


def check_route_duration(record, maximum):
    measured = record.custody_details.get('route_duration')
    if measured is None:
        return None
    maximum = number(maximum, 'max_courier_minutes', 0, 1_000_000)

    if measured > maximum:
        return None
    clearance = maximum - measured
    ratio = clearance / (14.0 + clearance)
    return 0.36 * ratio, {'units': 'min', 'observed': measured,
                               'request': maximum, 'constraint': 'max'}



def check_tray_positions(record, minimum):
    measured = record.custody_details.get('tray_positions')
    if measured is None:
        return None
    minimum = number(minimum, 'required_tray_positions', 0, 1_000_000)

    if measured < minimum:
        return None
    clearance = measured - minimum
    ratio = clearance / (4.0 + clearance)
    return 0.31 * ratio, {'units': '件', 'observed': measured,
                               'request': minimum, 'constraint': 'min'}



def check_temperature_band(record, target):
    measured = record.custody_details.get('temperature_band')
    if measured is None:
        return None
    target = number(target, 'target_box_temp', 0, 1_000_000)

    gap = abs(measured - target)
    if gap > 5.0:
        return None
    ratio = 1 - gap / 5.0
    return 0.34 * ratio, {'units': 'C', 'observed': measured,
                               'request': target, 'constraint': 'near'}


def operational_constraints(frame):
    checks = (
        ('max_courier_minutes', check_route_duration, 'route_duration'),
        ('required_tray_positions', check_tray_positions, 'tray_positions'),
        ('target_box_temp', check_temperature_band, 'temperature_band'),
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
            explanations[field] = proof | {'field': metric, 'stage': 'courier_routes'}
            credibility.append(weight)
        else:
            frame.relay_offers[ref] = entry.vote('courier_routes_measurements', sum(credibility), criteria=explanations)
