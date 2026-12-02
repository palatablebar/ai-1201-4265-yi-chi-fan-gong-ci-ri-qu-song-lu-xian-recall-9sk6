import json
from pathlib import Path
from unittest import TestCase

from dentroute.schema import HandoffInquiry, CourierOffer, RouteReview
from dentroute.pickup_offer import service
from dentroute.pickup_offer import publication as engine


DATA = json.loads((Path(__file__).resolve().parents[1] / 'sample_data' / 'prosthesis_dispatch.json').read_text(encoding='utf-8'))
ROWS = DATA['seed']['operations']['pickup_offer']
BASE_FACTS = ('pickup_from', 'pickup_at', 'handoff_grade')
CLOCK = DATA['demand']['at']


def incoming(at=CLOCK, **custody_details):
    request = DATA['demand'] | {'at': at, 'facts': {name: value for name, value in DATA['demand']['facts'].items()
                                                    if name in BASE_FACTS} | custody_details}
    return RouteReview(HandoffInquiry.parse(request))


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


    def test_empty_decision(self):
        # TRAP-43: a result with no entries has an explicit empty business action.
        result = incoming()
        service.evaluate(result, ROWS)
        self.assertEqual(result.approved_handoffs, [])
        self.assertTrue(result.pickup_trace['decision'].endswith('_no_action'))

    def test_output_rejects_below_minimum(self):
        result = incoming()
        result.relay_offers['weak'] = CourierOffer('weak', 'evidence', 'one', {}).vote('match', -1.)
        service.evaluate(result, ROWS)
        self.assertEqual(result.routing_exclusions['below_evidence_floor'], 1)
        self.assertEqual(result.approved_handoffs, [])

    def test_publication_respects_group_cap(self):
        result = incoming()
        result.relay_offers = {ref: CourierOffer(ref, 'available', 'north', {}).vote('match', float(score))
                          for score, ref in enumerate(('key-a', 'key-b', 'key-c'), 1)}
        service.evaluate(result, [dict(ROWS[0], group_cap=1)])
        self.assertEqual([row['ref'] for row in result.approved_handoffs], ['key-c'])
        self.assertEqual(result.routing_exclusions['publication_group_limit'], 2)
