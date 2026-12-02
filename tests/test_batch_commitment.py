"""次日批次承诺清单的规则回归。

覆盖业务叙述中的五条边界：
- 急件词命中唯一专线，别名展开配额截断后普通备线召回排位反超；
- 预留名额归专线，专线可兑现时留在清单首位；
- 专线在交接时限/资格/冻结上被淘汰时，由下一条合格普通线补位；
- 签收点按诊所计数，同一诊所跨路线只算一个；
- 批次截止取所选路线最早值，严格晚于查询时刻才可签发。
"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from dentroute.batch_commitment import service, planner
from dentroute.batch_commitment.contracts import BatchEdition
from dentroute.desk import CourierDesk
from dentroute.pickup_offer.contracts import HandoffEdition
from dentroute.schema import CourierOffer, HandoffInquiry, RouteReview


AT = 50000
EXPANSIONS = [f'仁安别名{i:02d}' for i in range(1, 20)]  # 19 条，超过 18 的展开配额

CONTROL = HandoffEdition('test-delivery', 20, -10, 0, None, {})
CONFIG = BatchEdition('test-batch', 20, -10, 1, ('急件',), 0, None)


def make_frame(query='仁安口腔 急件 次日取送', at=AT, limit=5, facts=None):
    request = {
        'query': query, 'at': at, 'actor': 'operator', 'scope': 'desk', 'limit': limit,
        'facts': facts or {'pickup_from': 'clinic-renan-hub', 'handoff_grade': 'chain'},
    }
    return RouteReview(HandoffInquiry.parse(request))


def make_offer(ref, score, group='backup', *, label=None, keywords=None, deadline=50100,
               clinics=None, custody=('chain',), signed_stops=2.0):
    details = {
        'itinerary': {'opens': 49900, 'start': 50005, 'finish': deadline - 20, 'deadline': deadline},
        'custody': list(custody), 'signed_stops': signed_stops,
    }
    if keywords is not None:
        details['keywords'] = keywords
    if clinics is not None:
        details['signed_clinics'] = clinics
    return CourierOffer(ref, label or ref, group, details).vote('match', float(score))


class TestUrgentDetection(TestCase):
    def test_marker_in_back_segment(self):
        hit = planner.detect_urgent('仁安口腔 急件 次日取送')
        self.assertEqual(hit.marker, '急件')
        self.assertEqual(hit.segment, 'back')

    def test_no_marker(self):
        self.assertIsNone(planner.detect_urgent('白桥 返工 取送'))
        self.assertIsNone(planner.detect_urgent(''))

    def test_custom_markers(self):
        hit = planner.detect_urgent('仁安口腔 加急 取送', ('加急',))
        self.assertEqual(hit.marker, '加急')


class TestClinicSignOffCounting(TestCase):
    def test_same_clinic_counts_once_across_routes(self):
        selected = [
            ('express', make_offer('express', 3.0, 'express', clinics=['clinic-main', 'clinic-west'])),
            ('backup-a', make_offer('backup-a', 2.0, clinics=['clinic-main'])),
            ('backup-b', make_offer('backup-b', 1.0, clinics=['clinic-east', 'clinic-west'])),
        ]
        summary = planner.count_sign_off_clinics(selected)
        self.assertEqual(summary['counting'], 'clinic')
        self.assertEqual(summary['clinic_count'], 3)
        self.assertEqual(summary['clinics'], ['clinic-east', 'clinic-main', 'clinic-west'])
        self.assertEqual(summary['shared_clinics'], ['clinic-main', 'clinic-west'])
        self.assertEqual(summary['stops_reported'], 6)

    def test_structured_stop_records(self):
        offer = CourierOffer('r', 'r', 'g', {'sign_stops': [
            {'clinic_code': 'c1'}, {'clinic': 'c2'}, {'name': 'c1'}]})
        self.assertEqual(planner.clinic_identities(offer), ('c1', 'c2'))


class TestEarliestDeadline(TestCase):
    def test_takes_earliest_and_ignores_missing(self):
        offers = [make_offer('a', 1.0, deadline=50120),
                  make_offer('b', 1.0, deadline=50070),
                  CourierOffer('c', 'c', 'g', {})]
        deadline, ref = planner.earliest_deadline(offers)
        self.assertEqual((deadline, ref), (50070, 'b'))

    def test_boundary_is_strictly_later(self):
        self.assertFalse(planner.deadline_is_later(AT, AT))
        self.assertTrue(planner.deadline_is_later(AT + 1, AT))
        self.assertTrue(planner.deadline_is_later(None, AT))


class TestReservationSelection(TestCase):
    def test_dedicated_kept_first_even_when_backup_ranks_higher(self):
        # 普通备线召回分反超专线，但预留名额仍归急件专线。
        frame = make_frame()
        frame.relay_offers = {
            'express': make_offer('express', 2.0, 'express', label='急件专线',
                                  keywords=['急件', '专线'], deadline=50120,
                                  clinics=['c-main', 'c-west']),
            'backup-a': make_offer('backup-a', 5.0, 'backup', deadline=50110, clinics=['c-main']),
            'backup-b': make_offer('backup-b', 4.0, 'backup', deadline=50070, clinics=['c-east']),
        }
        selection = planner.select_batch(frame, CONTROL, CONFIG)
        self.assertEqual([o.ref for o in selection.picked], ['express', 'backup-a', 'backup-b'])
        self.assertEqual(selection.roles['express'], 'urgent_dedicated')
        self.assertEqual(selection.outcome, 'dedicated_committed')
        manifest = planner.build_manifest(frame, selection, mode='urgent_reserved')
        self.assertEqual(manifest['items'][0], 'express')
        self.assertEqual(manifest['deadline'], 50070)  # 取所选路线中最早的截止
        self.assertEqual(manifest['deadline_ref'], 'backup-b')
        self.assertTrue(manifest['issuable'])
        self.assertEqual(manifest['sign_off']['clinic_count'], 3)
        self.assertEqual(manifest['sign_off']['shared_clinics'], ['c-main'])

    def test_dedicated_at_clock_boundary_falls_back(self):
        frame = make_frame(at=AT)
        frame.relay_offers = {
            'express': make_offer('express', 9.0, 'express', label='急件专线',
                                  keywords=['急件'], deadline=AT),
            'backup-a': make_offer('backup-a', 3.0, deadline=AT + 100),
        }
        selection = planner.select_batch(frame, CONTROL, CONFIG)
        self.assertEqual(selection.outcome, 'ordinary_fallback')
        self.assertEqual(selection.replacement_ref, 'backup-a')
        self.assertEqual(selection.picked[0].ref, 'backup-a')
        self.assertEqual(selection.roles['backup-a'], 'urgent_slot_fallback')
        self.assertEqual(selection.elimination_reason, 'batch_deadline_expired')
        self.assertEqual(frame.routing_exclusions['batch_deadline_expired'], 1)
        self.assertNotIn('express', frame.relay_offers)

    def test_dedicated_already_gated_out_uses_exclusion_trail(self):
        frame = make_frame()
        frame.relay_offers = {'backup-a': make_offer('backup-a', 3.0)}
        express = make_offer('express', 9.0, 'express', label='急件专线', keywords=['急件'])
        frame.dropped_offers['express'] = express
        frame.excluded_refs['express'] = 'custody_class'
        selection = planner.select_batch(frame, CONTROL, CONFIG)
        self.assertEqual(selection.outcome, 'ordinary_fallback')
        self.assertEqual(selection.replacement_ref, 'backup-a')
        self.assertEqual(selection.elimination_reason, 'custody_class')

    def test_no_qualified_ordinary_leaves_vacant(self):
        frame = make_frame()
        frame.relay_offers = {}
        frame.dropped_offers['express'] = make_offer('express', 9.0, 'express',
                                                     label='急件专线', keywords=['急件'])
        frame.excluded_refs['express'] = 'handoff_frozen'
        selection = planner.select_batch(frame, CONTROL, CONFIG)
        self.assertEqual(selection.outcome, 'vacant')
        self.assertEqual(selection.picked, [])

    def test_group_cap_still_applies_to_batch_fill(self):
        control = HandoffEdition('cap', 1, -10, 0, None, {})
        frame = make_frame()
        frame.relay_offers = {
            'express': make_offer('express', 2.0, 'express', label='急件专线', keywords=['急件']),
            'a1': make_offer('a1', 5.0, 'backup'),
            'a2': make_offer('a2', 4.0, 'backup'),
        }
        selection = planner.select_batch(frame, control, CONFIG)
        self.assertEqual([o.ref for o in selection.picked], ['express', 'a1'])
        self.assertEqual(frame.routing_exclusions['publication_group_limit'], 1)


class TestBatchServiceEntry(TestCase):
    def test_evaluate_materializes_result_records(self):
        frame = make_frame()
        frame.relay_offers = {
            'urgent-line': make_offer('urgent-line', 2.0, 'express', label='急件专线',
                                      keywords=['急件'], clinics=['c1']),
            'backup-1': make_offer('backup-1', 1.0, clinics=['c2']),
        }
        manifest = service.evaluate(frame)
        self.assertEqual([row['ref'] for row in frame.approved_handoffs], ['urgent-line', 'backup-1'])
        self.assertEqual(frame.pickup_trace['decision'], 'promise-handoff_ready')
        self.assertEqual(manifest['mode'], 'urgent_reserved')
        self.assertEqual(manifest['reservation']['outcome'], 'dedicated_committed')
        self.assertIn('batch_commitment', frame.pickup_trace)

    def test_custom_marker_configuration(self):
        rows = [{'ref': 'batch-cfg', 'group_cap': 20, 'min_score': -10,
                 'reserved_slots': 1, 'markers': ['加急'], 'starts': 1}]
        frame = make_frame(query='仁安口腔 加急 次日取送')
        frame.relay_offers = {
            'express-2': make_offer('express-2', 1.0, 'express', label='加急专线',
                                     keywords=['加急'], deadline=99999),
        }
        manifest = service.evaluate(frame, rows)
        self.assertEqual(manifest['urgent']['marker'], '加急')
        self.assertEqual(manifest['reservation']['reserved_ref'], 'express-2')
        self.assertEqual(manifest['reservation']['outcome'], 'dedicated_committed')


class TestPickupOfferHook(TestCase):
    def test_pickup_offer_selection_delegates_urgent_batch(self):
        # 直接走 M7 的 select_representatives：急件查询应进入批次预留选择，
        # 而不是原来的堆排序选择。
        from dentroute.pickup_offer import publication as offer_publication
        frame = make_frame()
        frame.relay_offers = {
            'urgent-line': make_offer('urgent-line', 2.0, 'express', label='急件专线',
                                      keywords=['急件'], clinics=['c1']),
            'backup-1': make_offer('backup-1', 5.0, 'backup', clinics=['c2']),
        }
        edition = HandoffEdition('delivery', 20, 0, 0, None, {})
        offer_publication.select_representatives(frame, [edition])
        self.assertEqual([row['ref'] for row in frame.approved_handoffs][0], 'urgent-line')
        self.assertEqual(frame.pickup_trace['decision'], 'promise-handoff_ready')
        self.assertEqual(frame.batch_manifest['reservation']['outcome'], 'dedicated_committed')

    def test_non_urgent_selection_keeps_legacy_path(self):
        from dentroute.pickup_offer import publication as offer_publication
        frame = make_frame(query='白桥 返工 取送')
        frame.relay_offers = {
            'weak': CourierOffer('weak', 'evidence', 'one', {}).vote('match', -1.0),
        }
        offer_publication.select_representatives(frame, [HandoffEdition('delivery', 20, 0, 0, None, {})])
        self.assertEqual(frame.approved_handoffs, [])
        self.assertTrue(frame.pickup_trace['decision'].endswith('_no_action'))


class TestBatchConfigPatchProtocol(TestCase):
    ROWS = [{'ref': 'batch-cfg', 'group_cap': 3, 'min_score': 0,
              'reserved_slots': 1, 'markers': ['急件'], 'starts': 100}]

    def test_reject_duplicate_references(self):
        stored, denied = service.apply_patch([], self.ROWS * 2, 1)
        self.assertEqual(stored, [])
        self.assertEqual([row['code'] for row in denied], ['duplicate_patch_key'] * 2)

    def test_round_trip(self):
        stored, denied = service.apply_patch([], self.ROWS, 1)
        self.assertEqual(denied, [])
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]['markers'], ['急件'])

    def test_tombstone(self):
        stored, _ = service.apply_patch([], self.ROWS, 1)
        after, denied = service.apply_patch(stored, [{'ref': 'batch-cfg', 'delete': True}], 2)
        self.assertEqual(denied, [])
        self.assertEqual(after, [])


# ---------------------------------------------------------------------------
# 端到端：完整台账 + 七模块链路 + 批次承诺入口
# ---------------------------------------------------------------------------

def route_row(ref, label, group, keywords, hub, clinics, **overrides):
    row = {
        'ref': ref, 'label': label, 'group': group,
        'field': f'{label} 义齿交接 返修 {overrides.pop("field_extra", "")}',
        'keywords': keywords, 'location_code': clinics[0],
        'starts': 49000, 'ends': None, 'quality': 0.8, 'hub': hub,
        'pickup_starts': 49900, 'handoff_by': 50120, 'custody': ['chain'],
        'route_duration': 18.0, 'tray_positions': 3.0, 'temperature_band': 21.0,
        'signed_stops': 2.0, 'corridor_walk': 6.0, 'vehicle_margin': 8.0,
        'route_drift': 9.0, 'release_clock': 5.0, 'pack_time': 7.0,
        'remaining_handoff': 14.0, 'shuttle_wait': 8.0, 'tamper_seals': 2.0,
        'lab_gates': 3.0, 'turning_space': 38.0, 'chain_grade': 3.0,
        'freezer_pending': 0, 'handoff_agents': 1.0, 'return_delay': 12.0,
        'lockdown_reach': 3.0, 'signed_clinics': clinics,
    }
    row.update(overrides)
    return row


def seed_document():
    return {
        'command': 'batch-seed', 'expected': 0, 'reason': '急件批次场景',
        'operations': {
            'handoff_terms': [{
                'ref': 'renan-alias', 'form': '仁安口腔', 'expansions': EXPANSIONS,
                'scope': 'desk', 'priority': 9, 'starts': 49000}],
            'courier_routes': [
                route_row('urgent-line', '急件专线', 'express', ['急件', '专线'], 'hub-express',
                          ['clinic-main', 'clinic-west'], quality=0.92, route_duration=15.0,
                          pack_time=6.0, handoff_by=50120),
                route_row('backup-a', '普通备线甲', 'backup',
                          ['仁安别名01', '仁安别名02', '仁安别名03', '取送'], 'hub-n1',
                          ['clinic-main'], quality=0.95, route_duration=17.0, pack_time=8.0,
                          handoff_by=50100, field_extra='仁安口腔 返工'),
                route_row('backup-b', '普通备线乙', 'backup', ['仁安别名04', '取送'], 'hub-n2',
                          ['clinic-east', 'clinic-west'], quality=0.7, route_duration=20.0,
                          handoff_by=50070),
                route_row('backup-c', '普通备线丙', 'backup', ['仁安别名05'], 'hub-n3',
                          ['clinic-south'], quality=0.6, route_duration=24.0,
                          pack_time=6.0, handoff_by=50130),
            ],
            'laboratory_corridors': [
                {'ref': 'corr-express', 'starts': 49000, 'weight': 0.55,
                 'origin': 'clinic-renan-hub', 'target': 'hub-express', 'cost': 8, 'cap': 60},
                {'ref': 'corr-n1', 'starts': 49000, 'weight': 0.55,
                 'origin': 'clinic-renan-hub', 'target': 'hub-n1', 'cost': 5, 'cap': 60},
                {'ref': 'corr-n2', 'starts': 49000, 'weight': 0.55,
                 'origin': 'clinic-renan-hub', 'target': 'hub-n2', 'cost': 12, 'cap': 60},
                {'ref': 'corr-n3', 'starts': 49000, 'weight': 0.55,
                 'origin': 'clinic-renan-hub', 'target': 'hub-n3', 'cost': 20, 'cap': 60},
            ],
            'pickup_deadlines': [
                {'ref': 'deadline-policy', 'starts': 49000, 'weight': 0.55,
                 'start_field': 'pickup_starts', 'end_field': 'handoff_by',
                 'span': 30, 'cutoff': 5}],
            'route_custody': [
                {'ref': 'custody-policy', 'starts': 49000, 'weight': 0.55,
                 'offers': ['chain', 'sealed'], 'requires': ['chain'], 'unknown': False}],
            'pickup_offer': [
                {'ref': 'delivery-config', 'group_cap': 20, 'min_score': 0, 'starts': 49000}],
        },
    }


def batch_request(*, query='仁安口腔 急件 次日取送', at=AT, grade='chain'):
    return {
        'query': query, 'at': at, 'actor': 'operator', 'scope': 'desk', 'limit': 5,
        'facts': {'pickup_from': 'clinic-renan-hub', 'pickup_at': AT + 5,
                  'handoff_grade': grade, 'max_courier_minutes': 30.0,
                  'minimum_signed_stops': 2.0, 'min_prep_minutes': 5.0},
    }


class TestBatchCommitmentEndToEnd(TestCase):
    def setUp(self):
        self.root = TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.desk = CourierDesk(Path(self.root.name) / 'batch.sqlite')
        self.desk.publish(seed_document())

    def publish_change(self, operations, command='change', expected=1):
        return self.desk.publish({'command': command, 'expected': expected,
                                  'reason': '场景变更', 'operations': operations})

    def test_dedicated_committed_with_clinic_dedup_and_earliest_deadline(self):
        resp = self.desk.lookup(batch_request())
        batch = resp['batch']
        self.assertEqual([row['ref'] for row in resp['result']],
                         ['urgent-line', 'backup-a', 'backup-b', 'backup-c'])
        self.assertEqual(batch['mode'], 'urgent_reserved')
        self.assertEqual(batch['status'], 'issued')
        self.assertTrue(batch['issuable'])
        self.assertEqual(batch['reservation']['outcome'], 'dedicated_committed')
        self.assertEqual(batch['reservation']['reserved_ref'], 'urgent-line')
        # backup-b 的 handoff_by=50070、cutoff=5 -> 批次最早截止 50065。
        self.assertEqual(batch['deadline'], 50065)
        self.assertEqual(batch['deadline_ref'], 'backup-b')
        self.assertEqual(batch['seconds_to_deadline'], 65)
        # 四个不同诊所；main 与 west 被专线和备线重复签收，只计一次。
        self.assertEqual(batch['sign_off']['clinic_count'], 4)
        self.assertEqual(batch['sign_off']['shared_clinics'], ['clinic-main', 'clinic-west'])
        # 别名展开配额 18 已满并截断。
        self.assertEqual(resp['context']['expansion_count'], 18)
        self.assertTrue(resp['context']['expansion_truncated'])
        # 召回排位里 backup-a 反超专线，但预留位仍属于专线。
        self.assertEqual(batch['reservation']['recall_order'][0], 'backup-a')
        self.assertNotEqual(batch['reservation']['recall_order'][0], 'urgent-line')

    def test_embargo_elimination_fills_next_ordinary(self):
        self.publish_change({'route_embargo': [
            {'ref': 'freeze-urgent', 'starts': 49000, 'weight': 1,
             'target': 'urgent-line', 'mode': 'deny', 'why': 'express_frozen'}]})
        resp = self.desk.lookup(batch_request())
        reservation = resp['batch']['reservation']
        self.assertEqual(reservation['outcome'], 'ordinary_fallback')
        self.assertEqual(reservation['elimination_reason'], 'handoff_frozen')
        self.assertEqual(reservation['replacement_ref'], 'backup-a')
        self.assertEqual([row['ref'] for row in resp['result']],
                         ['backup-a', 'backup-b', 'backup-c'])
        self.assertEqual(resp['context']['decision'], 'promise-handoff_ready')
        self.assertEqual(resp['reasons']['handoff_frozen'], 1)

    def test_custody_qualification_elimination_fills_next_ordinary(self):
        # 请求升级为 sealed 交接等级；新资格策略只认 sealed，专线只有 chain。
        self.publish_change({
            'route_custody': [
                {'ref': 'custody-sealed', 'lane': 'desk', 'starts': 49500, 'weight': 1,
                 'offers': ['chain', 'sealed'], 'requires': ['sealed'], 'unknown': False},
                {'ref': 'custody-policy', 'starts': 49000, 'weight': 0.55,
                 'offers': ['chain', 'sealed'], 'requires': ['chain'], 'unknown': False}],
            'courier_routes': [
                route_row('backup-a', '普通备线甲', 'backup',
                          ['仁安别名01', '仁安别名02', '仁安别名03', '取送'], 'hub-n1',
                          ['clinic-main'], quality=0.95, route_duration=17.0, pack_time=8.0,
                          handoff_by=50100, field_extra='仁安口腔 返工', custody=['chain', 'sealed']),
                route_row('backup-b', '普通备线乙', 'backup', ['仁安别名04', '取送'], 'hub-n2',
                          ['clinic-east', 'clinic-west'], quality=0.7, route_duration=20.0,
                          handoff_by=50070, custody=['chain', 'sealed']),
                route_row('backup-c', '普通备线丙', 'backup', ['仁安别名05'], 'hub-n3',
                          ['clinic-south'], quality=0.6, route_duration=24.0, pack_time=6.0,
                          handoff_by=50130, custody=['chain', 'sealed']),
            ],
        }, command='custody-tight')
        resp = self.desk.lookup(batch_request(grade='sealed'))
        reservation = resp['batch']['reservation']
        self.assertEqual(reservation['outcome'], 'ordinary_fallback')
        self.assertEqual(reservation['elimination_reason'], 'custody_class')
        self.assertEqual(reservation['replacement_ref'], 'backup-a')
        self.assertEqual(resp['result'][0]['ref'], 'backup-a')

    def test_handover_deadline_elimination_fills_next_ordinary(self):
        tight = route_row('urgent-line', '急件专线', 'express', ['急件', '专线'], 'hub-express',
                          ['clinic-main', 'clinic-west'], quality=0.92, route_duration=15.0,
                          pack_time=6.0, pickup_starts=49990, handoff_by=50010)
        self.publish_change({'courier_routes': [tight]}, command='tight-window')
        resp = self.desk.lookup(batch_request())
        reservation = resp['batch']['reservation']
        self.assertEqual(reservation['outcome'], 'ordinary_fallback')
        self.assertEqual(reservation['elimination_reason'], 'handoff_cutoff')
        self.assertEqual(reservation['replacement_ref'], 'backup-a')
        self.assertEqual(resp['result'][0]['ref'], 'backup-a')

    def test_all_lines_eliminated_leaves_empty_batch(self):
        self.publish_change({'route_embargo': [
            {'ref': 'freeze-urgent', 'starts': 49000, 'target': 'urgent-line',
             'mode': 'deny', 'why': 'express_frozen'},
            {'ref': 'freeze-backup-group', 'starts': 49000, 'target': 'group:backup',
             'mode': 'deny', 'why': 'backup_frozen'}]}, command='full-freeze')
        resp = self.desk.lookup(batch_request())
        self.assertEqual(resp['result'], [])
        self.assertTrue(resp['context']['decision'].endswith('_no_action'))
        self.assertEqual(resp['batch']['status'], 'withheld')
        self.assertEqual(resp['batch']['reservation']['outcome'], 'vacant')
        self.assertFalse(resp['batch']['issuable'])

    def test_non_urgent_query_uses_standard_publication(self):
        resp = self.desk.lookup(batch_request(query='仁安口腔 返工 取送'))
        self.assertEqual(resp['batch']['mode'], 'standard')
        self.assertIsNone(resp['batch']['reservation'])
        self.assertEqual(set(resp['batch']['roles'].values()), {'publication'})
        self.assertTrue(resp['result'])

    def test_batch_config_stage_is_publishable(self):
        receipt = self.publish_change(
            {'batch_commitment': [{'ref': 'batch-cfg', 'markers': ['加急'], 'starts': 49000}]},
            command='batch-config')
        self.assertEqual(receipt['revision'], 2)
        self.assertIn('batch_commitment', self.desk.status()['profiles'])
        resp = self.desk.lookup(batch_request(query='仁安口腔 加急 次日取送'))
        self.assertEqual(resp['batch']['urgent']['marker'], '加急')

    def test_legacy_sample_demand_unchanged(self):
        sample_path = Path(__file__).resolve().parents[1] / 'sample_data' / 'prosthesis_dispatch.json'
        sample = json.loads(sample_path.read_text(encoding='utf-8'))
        desk = CourierDesk(Path(self.root.name) / 'sample.sqlite')
        desk.publish(sample['seed'])
        resp = desk.lookup(sample['demand'])
        self.assertEqual([row['ref'] for row in resp['result']], ['replacement-a', 'replacement-b'])
        self.assertEqual(resp['batch']['mode'], 'standard')
