import json
from pathlib import Path
from unittest import TestCase

from dentroute.schema import HandoffInquiry, CourierOffer, RouteReview
from dentroute.route_custody import service
from dentroute.route_custody import decisions as engine


DATA = json.loads((Path(__file__).resolve().parents[1] / 'sample_data' / 'prosthesis_dispatch.json').read_text(encoding='utf-8'))
ROWS = DATA['seed']['operations']['route_custody']
BASE_FACTS = ('pickup_from', 'pickup_at', 'handoff_grade')
CLOCK = DATA['demand']['at']


def incoming(at=CLOCK, **custody_details):
    request = DATA['demand'] | {'at': at, 'facts': {name: value for name, value in DATA['demand']['facts'].items()
                                                    if name in BASE_FACTS} | custody_details}
    return RouteReview(HandoffInquiry.parse(request))



def ready(values, **request):
    frame = incoming(**request)
    frame.relay_offers['option'] = CourierOffer('option','candidate','north',values)
    return frame


class TestBusinessRules(TestCase):
    def test_reject_duplicate_references(self):
        # TRAP-14: same sheet has two competing updates for a single business key.
        updates = [ROWS[0], ROWS[0]]
        stored, denied = service.apply_patch([], updates, 1)
        self.assertEqual(stored, [])
        self.assertEqual([row['code'] for row in denied], ['duplicate_patch_key'] * 2)

    def test_all_supplied_rows_round_trip(self):
        stored, denied = service.apply_patch([], ROWS, 1)
        self.assertEqual(denied, [])
        self.assertEqual(len(stored), len(ROWS))
        actual = [type(row['ref']) for row in stored]
        self.assertEqual(actual, [str] * len(ROWS))

    def test_tombstone_writes_one_record(self):
        stored, _ = service.apply_patch([], ROWS, 1)
        after, denied = service.apply_patch(stored, [{'ref': ROWS[0]['ref'], 'delete': True}], 2)
        self.assertEqual(denied, [])
        self.assertEqual(len(after), len(stored) - 1)
        self.assertNotIn(ROWS[0]['ref'], {row['ref'] for row in after})


    def test_accepts_compatible_class(self):
        frame = ready({'custody': ROWS[0]['requires']})
        service.evaluate(frame, ROWS)
        self.assertEqual(frame.relay_offers['option'].custody_details['eligibility'], sorted(ROWS[0]['requires']))

    def test_missing_custody_is_not_approximate(self):
        frame = ready({'custody': ['elsewhere']})
        service.evaluate(frame, ROWS)
        self.assertEqual(frame.routing_exclusions['custody_class'], 1)

    def test_fails_closed_for_an_unknown_class(self):
        result = ready({}, **{'handoff_grade': ['unregistered']})
        service.evaluate(result, ROWS)
        self.assertNotIn('option', result.relay_offers)
