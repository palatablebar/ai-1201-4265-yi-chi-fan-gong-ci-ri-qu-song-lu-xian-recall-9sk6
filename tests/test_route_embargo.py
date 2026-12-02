import json
from pathlib import Path
from unittest import TestCase

from dentroute.schema import HandoffInquiry, CourierOffer, RouteReview
from dentroute.route_embargo import service
from dentroute.route_embargo import decisions as engine


DATA = json.loads((Path(__file__).resolve().parents[1] / 'sample_data' / 'prosthesis_dispatch.json').read_text(encoding='utf-8'))
ROWS = DATA['seed']['operations']['route_embargo']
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


    def test_deny_beats_newer_or_local_allow(self):
        closed = dict(ROWS[0], ref='ban', target='option', starts=CLOCK-2, ends=None)
        active = dict(closed, ref='clear', mode='allow', lane='desk', starts=CLOCK-1)
        frame = ready({})
        service.evaluate(frame, [active, closed])
        self.assertEqual(frame.routing_exclusions['handoff_frozen'], 1)

    def test_expired_notice_has_no_effect(self):
        expired = dict(ROWS[0], target='option', ends=CLOCK)
        frame = ready({})
        service.evaluate(frame, [expired])
        self.assertIn('option', frame.relay_offers)

    def test_group_wide_hold(self):
        notice = dict(ROWS[0], target='group:north', ends=None)
        frame = ready({})
        service.evaluate(frame, [notice])
        self.assertEqual(frame.pickup_trace['operational_reasons'], [notice['why']])
