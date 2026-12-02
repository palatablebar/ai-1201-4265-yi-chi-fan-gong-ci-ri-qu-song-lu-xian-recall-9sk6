import json
from pathlib import Path
from unittest import TestCase

from dentroute.schema import HandoffInquiry, CourierOffer, RouteReview
from dentroute.laboratory_corridors import service
from dentroute.laboratory_corridors import transitions as engine


DATA = json.loads((Path(__file__).resolve().parents[1] / 'sample_data' / 'prosthesis_dispatch.json').read_text(encoding='utf-8'))
ROWS = DATA['seed']['operations']['laboratory_corridors']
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


    def test_prefers_shorter_pipeline(self):
        row = ROWS[0]
        current = ready({'hub': row['target']}, **{'pickup_from': row['origin']})
        service.evaluate(current, ROWS)
        self.assertEqual(current.relay_offers['option'].custody_details['transfer_cost'], row['cost'])
        self.assertEqual(current.relay_offers['option'].custody_details['transfer_path'], [row['ref']])

    def test_rejects_disconnected_destination(self):
        other = ready({'hub': 'some-other-node'})
        service.evaluate(other, ROWS)
        self.assertEqual(other.routing_exclusions['corridor_unreachable'], 1)

    def test_transfer_cycle(self):
        # TRAP-20: a reachable back edge cannot endlessly expand the route.
        from dentroute.laboratory_corridors.contracts import TransferCorridor
        row = ROWS[0]
        back = dict(row, ref='reverse-corridor', origin=row['target'], target=row['origin'])
        known = engine.shortest(row['origin'], [TransferCorridor.parse(row), TransferCorridor.parse(back)], row['cap'])
        self.assertEqual(known[row['origin']], (0, ()))
        self.assertEqual(known[row['target']][0], row['cost'])
