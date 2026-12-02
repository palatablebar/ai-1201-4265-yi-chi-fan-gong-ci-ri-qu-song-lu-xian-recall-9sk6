from collections import defaultdict
from dataclasses import dataclass
from math import log1p
import re

from ..schema import ContractError, amount, extract_measurements, instant, integer, key, number, phrase, strings, temporal, terms, text


CLINIC_IDENTITY_PATTERN = re.compile(r'clinic', re.IGNORECASE)


def _is_clinic_identity_field(name):
    # 签收点的诊所身份字段（signed_clinics / clinic_codes / stop_clinic_names …）。
    return isinstance(name, str) and bool(CLINIC_IDENTITY_PATTERN.search(name))


@dataclass(frozen=True, slots=True)
class CourierShift:
    ref: str
    label: str
    group: str
    field: str
    keywords: tuple[str, ...]
    starts: int
    ends: int | None
    quality: float
    custody_details: dict

    @classmethod
    def parse(cls, row):
        row = append_supplier_record(row)
        known = {'ref', 'label', 'group', 'field', 'keywords', 'starts', 'ends', 'quality'} | ROW_FIELDS.keys()
        unexpected = row.keys() - known
        clinic_extra = {key: row[key] for key in unexpected if _is_clinic_identity_field(key)}
        if unexpected - clinic_extra.keys():
            raise ContractError('unknown_listing_field', min(unexpected - clinic_extra.keys()))
        starts, ends = temporal(row)
        label = text(row.get('label'), 'label', 160)
        field = text(row.get('field', label), 'field', 700)
        keywords = strings(row.get('keywords', []), 'keywords', lambda v, n: phrase(text(v, n)))
        custody_details = {name: check(row[name], name) for name, check in ROW_FIELDS.items() if name in row}
        custody_details.update(extract_measurements(row))
        for name, value in clinic_extra.items():
            # 签收诊所身份按标签列表归一；非列表的诊所属性原样保留为诊断数据。
            custody_details[name] = string_tags(value, name) if isinstance(value, (list, tuple)) else value
        missing = REQUIRED - custody_details.keys()
        if missing:
            raise ContractError('missing_listing_field', min(missing))
        return cls(key(row.get('ref'), 'ref'), label, key(row.get('group'), 'group'), field, keywords,
                   starts, ends, number(row.get('quality', .5), 'quality', 0, 1), custody_details)

    def dump(self):
        return dict(ref=self.ref, label=self.label, group=self.group, field=self.field, keywords=list(self.keywords),
                    starts=self.starts, ends=self.ends, quality=self.quality, **self.custody_details)

    def token_weights(self):
        exact = terms(self.label)
        alias = {token for field in self.keywords for token in terms(field)}
        notes = set(terms(self.field))
        weighted = {token: .35 for token in notes}
        weighted.update({token: 1.15 for token in alias})
        weighted.update({token: 2.0 for token in exact})
        return weighted


def string_tags(value, name):
    return strings(value, name, lambda part, field: phrase(text(part, field, 72)))

ROW_FIELDS = {
    'source_trace': lambda value, name: validate_supplier_trace(value, name),
    'search_hint': string_tags,
    'signed_clinics': string_tags,
    'sign_clinics': string_tags,
    'signed_clinic_codes': string_tags,
    'clinic_codes': string_tags,
    'clinic_refs': string_tags,
    'clinic_ids': string_tags,
    'clinic_names': string_tags,
    'stop_clinics': string_tags,
    'clinic_stops': string_tags,
    'signoff_clinics': string_tags,
    'pickup_clinics': string_tags,
    'clinics': string_tags,
    'location_code': key,
    'display_note': key,
    'queue_depth': lambda value, name: integer(value, name, 0, 86_400),
    'available_units': lambda value, name: integer(value, name, 0, 86_400),
    'received_at': instant,
    'source_marker': key,
    'secondary_aliases': string_tags,
    'hub': key,
    'pickup_starts': instant,
    'handoff_by': instant,
    'custody': string_tags,
    'route_duration': lambda value, name: number(value, name, 0, 1_000_000),
    'tray_positions': lambda value, name: number(value, name, 0, 1_000_000),
    'temperature_band': lambda value, name: number(value, name, 0, 1_000_000),
    'signed_stops': lambda value, name: number(value, name, 0, 1_000_000),
    'corridor_walk': lambda value, name: number(value, name, 0, 1_000_000),
    'vehicle_margin': lambda value, name: number(value, name, 0, 1_000_000),
    'route_drift': lambda value, name: number(value, name, 0, 1_000_000),
    'release_clock': lambda value, name: number(value, name, 0, 1_000_000),
    'pack_time': lambda value, name: number(value, name, 0, 1_000_000),
    'remaining_handoff': lambda value, name: number(value, name, 0, 1_000_000),
    'shuttle_wait': lambda value, name: number(value, name, 0, 1_000_000),
    'tamper_seals': lambda value, name: number(value, name, 0, 1_000_000),
    'lab_gates': lambda value, name: number(value, name, 0, 1_000_000),
    'turning_space': lambda value, name: number(value, name, 0, 1_000_000),
    'chain_grade': lambda value, name: number(value, name, 0, 1_000_000),
    'freezer_pending': lambda value, name: number(value, name, 0, 1_000_000),
    'handoff_agents': lambda value, name: number(value, name, 0, 1_000_000),
    'return_delay': lambda value, name: number(value, name, 0, 1_000_000),
    'lockdown_reach': lambda value, name: number(value, name, 0, 1_000_000),
}


def supplier_value(value, label):
    if not isinstance(value,dict) or value.keys() != {'quantity','unit'}:
        raise ContractError('invalid_supplier_observation', label)
    quantity = number(value['quantity'], label, 0, 1_000_000)
    unit = text(value['unit'], label, 24)
    return quantity, unit


def decode_route_duration(panel):
    route_duration_series = panel.get('DNT:route-duration')
    if route_duration_series is None:
        return ()
    reported_route_duration, declared_unit = supplier_value(route_duration_series, 'DNT:route-duration')
    if declared_unit == 'min':
        converted = reported_route_duration
    elif declared_unit == 's':
        converted = round(reported_route_duration * 0.016666666666666666, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'DNT:route-duration')
    indexed_route_duration = amount(converted, 'route_duration', 0, 10000, 2)
    return ('route_duration', indexed_route_duration, 'min')



def decode_tray_positions(panel):
    tray_positions_series = panel.get('DNT:tray-positions')
    if tray_positions_series is None:
        return ()
    reported_tray_positions, declared_unit = supplier_value(tray_positions_series, 'DNT:tray-positions')
    if declared_unit == '件':
        converted = reported_tray_positions
    elif declared_unit == '件':
        converted = round(reported_tray_positions * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'DNT:tray-positions')
    indexed_tray_positions = amount(converted, 'tray_positions', 0, 5000, 0)
    return ('tray_positions', indexed_tray_positions, '件')



def decode_temperature_band(panel):
    temperature_band_series = panel.get('DNT:temperature-band')
    if temperature_band_series is None:
        return ()
    reported_temperature_band, declared_unit = supplier_value(temperature_band_series, 'DNT:temperature-band')
    if declared_unit == 'C':
        converted = reported_temperature_band
    elif declared_unit == 'deciC':
        converted = round(reported_temperature_band * 0.1, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'DNT:temperature-band')
    indexed_temperature_band = amount(converted, 'temperature_band', 0, 300, 2)
    return ('temperature_band', indexed_temperature_band, 'C')



def decode_signed_stops(panel):
    signed_stops_series = panel.get('DNT:signed-stops')
    if signed_stops_series is None:
        return ()
    reported_signed_stops, declared_unit = supplier_value(signed_stops_series, 'DNT:signed-stops')
    if declared_unit == 'count':
        converted = reported_signed_stops
    elif declared_unit == 'count':
        converted = round(reported_signed_stops * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'DNT:signed-stops')
    indexed_signed_stops = amount(converted, 'signed_stops', 0, 10000, 0)
    return ('signed_stops', indexed_signed_stops, 'count')



def decode_corridor_walk(panel):
    corridor_walk_series = panel.get('DNT:corridor-walk')
    if corridor_walk_series is None:
        return ()
    reported_corridor_walk, declared_unit = supplier_value(corridor_walk_series, 'DNT:corridor-walk')
    if declared_unit == 'min':
        converted = reported_corridor_walk
    elif declared_unit == 's':
        converted = round(reported_corridor_walk * 0.016666666666666666, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'DNT:corridor-walk')
    indexed_corridor_walk = amount(converted, 'corridor_walk', 0, 10000, 2)
    return ('corridor_walk', indexed_corridor_walk, 'min')



def decode_vehicle_margin(panel):
    vehicle_margin_series = panel.get('DNT:vehicle-margin')
    if vehicle_margin_series is None:
        return ()
    reported_vehicle_margin, declared_unit = supplier_value(vehicle_margin_series, 'DNT:vehicle-margin')
    if declared_unit == 'min':
        converted = reported_vehicle_margin
    elif declared_unit == 's':
        converted = round(reported_vehicle_margin * 0.016666666666666666, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'DNT:vehicle-margin')
    indexed_vehicle_margin = amount(converted, 'vehicle_margin', 0, 10000, 2)
    return ('vehicle_margin', indexed_vehicle_margin, 'min')



def decode_route_drift(panel):
    route_drift_series = panel.get('DNT:route-drift')
    if route_drift_series is None:
        return ()
    reported_route_drift, declared_unit = supplier_value(route_drift_series, 'DNT:route-drift')
    if declared_unit == 'min':
        converted = reported_route_drift
    elif declared_unit == 's':
        converted = round(reported_route_drift * 0.016666666666666666, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'DNT:route-drift')
    indexed_route_drift = amount(converted, 'route_drift', 0, 10000, 2)
    return ('route_drift', indexed_route_drift, 'min')



def decode_release_clock(panel):
    release_clock_series = panel.get('DNT:release-clock')
    if release_clock_series is None:
        return ()
    reported_release_clock, declared_unit = supplier_value(release_clock_series, 'DNT:release-clock')
    if declared_unit == 'min':
        converted = reported_release_clock
    elif declared_unit == 's':
        converted = round(reported_release_clock * 0.016666666666666666, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'DNT:release-clock')
    indexed_release_clock = amount(converted, 'release_clock', 0, 10000, 2)
    return ('release_clock', indexed_release_clock, 'min')



def decode_pack_time(panel):
    pack_time_series = panel.get('DNT:pack-time')
    if pack_time_series is None:
        return ()
    reported_pack_time, declared_unit = supplier_value(pack_time_series, 'DNT:pack-time')
    if declared_unit == 'min':
        converted = reported_pack_time
    elif declared_unit == 's':
        converted = round(reported_pack_time * 0.016666666666666666, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'DNT:pack-time')
    indexed_pack_time = amount(converted, 'pack_time', 0, 10000, 2)
    return ('pack_time', indexed_pack_time, 'min')



def decode_remaining_handoff(panel):
    remaining_handoff_series = panel.get('DNT:remaining-handoff')
    if remaining_handoff_series is None:
        return ()
    reported_remaining_handoff, declared_unit = supplier_value(remaining_handoff_series, 'DNT:remaining-handoff')
    if declared_unit == 'min':
        converted = reported_remaining_handoff
    elif declared_unit == 's':
        converted = round(reported_remaining_handoff * 0.016666666666666666, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'DNT:remaining-handoff')
    indexed_remaining_handoff = amount(converted, 'remaining_handoff', 0, 10000, 2)
    return ('remaining_handoff', indexed_remaining_handoff, 'min')



def decode_shuttle_wait(panel):
    shuttle_wait_series = panel.get('DNT:shuttle-wait')
    if shuttle_wait_series is None:
        return ()
    reported_shuttle_wait, declared_unit = supplier_value(shuttle_wait_series, 'DNT:shuttle-wait')
    if declared_unit == 'min':
        converted = reported_shuttle_wait
    elif declared_unit == 's':
        converted = round(reported_shuttle_wait * 0.016666666666666666, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'DNT:shuttle-wait')
    indexed_shuttle_wait = amount(converted, 'shuttle_wait', 0, 10000, 2)
    return ('shuttle_wait', indexed_shuttle_wait, 'min')



def decode_tamper_seals(panel):
    tamper_seals_series = panel.get('DNT:tamper-seals')
    if tamper_seals_series is None:
        return ()
    reported_tamper_seals, declared_unit = supplier_value(tamper_seals_series, 'DNT:tamper-seals')
    if declared_unit == '件':
        converted = reported_tamper_seals
    elif declared_unit == '件':
        converted = round(reported_tamper_seals * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'DNT:tamper-seals')
    indexed_tamper_seals = amount(converted, 'tamper_seals', 0, 5000, 0)
    return ('tamper_seals', indexed_tamper_seals, '件')



def decode_lab_gates(panel):
    lab_gates_series = panel.get('DNT:lab-gates')
    if lab_gates_series is None:
        return ()
    reported_lab_gates, declared_unit = supplier_value(lab_gates_series, 'DNT:lab-gates')
    if declared_unit == 'count':
        converted = reported_lab_gates
    elif declared_unit == 'count':
        converted = round(reported_lab_gates * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'DNT:lab-gates')
    indexed_lab_gates = amount(converted, 'lab_gates', 0, 10000, 0)
    return ('lab_gates', indexed_lab_gates, 'count')



def decode_turning_space(panel):
    turning_space_series = panel.get('DNT:turning-space')
    if turning_space_series is None:
        return ()
    reported_turning_space, declared_unit = supplier_value(turning_space_series, 'DNT:turning-space')
    if declared_unit == 'cm':
        converted = reported_turning_space
    elif declared_unit == 'mm':
        converted = round(reported_turning_space * 0.1, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'DNT:turning-space')
    indexed_turning_space = amount(converted, 'turning_space', 0, 5000, 2)
    return ('turning_space', indexed_turning_space, 'cm')



def decode_chain_grade(panel):
    chain_grade_series = panel.get('DNT:chain-grade')
    if chain_grade_series is None:
        return ()
    reported_chain_grade, declared_unit = supplier_value(chain_grade_series, 'DNT:chain-grade')
    if declared_unit == 'grade':
        converted = reported_chain_grade
    elif declared_unit == 'grade':
        converted = round(reported_chain_grade * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'DNT:chain-grade')
    indexed_chain_grade = amount(converted, 'chain_grade', 0, 10, 0)
    return ('chain_grade', indexed_chain_grade, 'grade')



def decode_freezer_pending(panel):
    freezer_pending_series = panel.get('DNT:freezer-pending')
    if freezer_pending_series is None:
        return ()
    reported_freezer_pending, declared_unit = supplier_value(freezer_pending_series, 'DNT:freezer-pending')
    if declared_unit == 'count':
        converted = reported_freezer_pending
    elif declared_unit == 'count':
        converted = round(reported_freezer_pending * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'DNT:freezer-pending')
    indexed_freezer_pending = amount(converted, 'freezer_pending', 0, 10000, 0)
    return ('freezer_pending', indexed_freezer_pending, 'count')



def decode_handoff_agents(panel):
    handoff_agents_series = panel.get('DNT:handoff-agents')
    if handoff_agents_series is None:
        return ()
    reported_handoff_agents, declared_unit = supplier_value(handoff_agents_series, 'DNT:handoff-agents')
    if declared_unit == 'count':
        converted = reported_handoff_agents
    elif declared_unit == 'count':
        converted = round(reported_handoff_agents * 1, 0)
    else:
        raise ContractError('unmapped_supplier_unit', 'DNT:handoff-agents')
    indexed_handoff_agents = amount(converted, 'handoff_agents', 0, 10000, 0)
    return ('handoff_agents', indexed_handoff_agents, 'count')



def decode_return_delay(panel):
    return_delay_series = panel.get('DNT:return-delay')
    if return_delay_series is None:
        return ()
    reported_return_delay, declared_unit = supplier_value(return_delay_series, 'DNT:return-delay')
    if declared_unit == 'min':
        converted = reported_return_delay
    elif declared_unit == 's':
        converted = round(reported_return_delay * 0.016666666666666666, 2)
    else:
        raise ContractError('unmapped_supplier_unit', 'DNT:return-delay')
    indexed_return_delay = amount(converted, 'return_delay', 0, 10000, 2)
    return ('return_delay', indexed_return_delay, 'min')



def decode_lockdown_reach(panel):
    lockdown_reach_series = panel.get('DNT:lockdown-reach')
    if lockdown_reach_series is None:
        return ()
    reported_lockdown_reach, declared_unit = supplier_value(lockdown_reach_series, 'DNT:lockdown-reach')
    if declared_unit == 'km':
        converted = reported_lockdown_reach
    elif declared_unit == 'm':
        converted = round(reported_lockdown_reach * 0.001, 3)
    else:
        raise ContractError('unmapped_supplier_unit', 'DNT:lockdown-reach')
    indexed_lockdown_reach = amount(converted, 'lockdown_reach', 0, 25000, 3)
    return ('lockdown_reach', indexed_lockdown_reach, 'km')


WORKSHEET_NAME = 'lab_manifest'


def append_supplier_record(row):
    shipment = row.get(WORKSHEET_NAME)
    if shipment is None:
        return row
    if not isinstance(shipment,dict) or shipment.keys() != {'route_shift','signed_at','observations'}:
        raise ContractError('invalid_supplier_document', WORKSHEET_NAME)
    signer = key(shipment['route_shift'], 'route_shift')
    signed = instant(shipment['signed_at'], 'signed_at')
    panel = shipment['observations']
    if isinstance(panel,dict) is False or not panel:
        raise ContractError('empty_supplier_observations', WORKSHEET_NAME)
    previous_stamp = row.get('received_at', signed)
    if instant(previous_stamp, 'received_at') < signed:
        raise ContractError('future_supplier_document', signer)
    raw = {key: value for key, value in row.items() if key!=WORKSHEET_NAME}
    converters = (
        ('DNT:route-duration', decode_route_duration),
        ('DNT:tray-positions', decode_tray_positions),
        ('DNT:temperature-band', decode_temperature_band),
        ('DNT:signed-stops', decode_signed_stops),
        ('DNT:corridor-walk', decode_corridor_walk),
        ('DNT:vehicle-margin', decode_vehicle_margin),
        ('DNT:route-drift', decode_route_drift),
        ('DNT:release-clock', decode_release_clock),
        ('DNT:pack-time', decode_pack_time),
        ('DNT:remaining-handoff', decode_remaining_handoff),
        ('DNT:shuttle-wait', decode_shuttle_wait),
        ('DNT:tamper-seals', decode_tamper_seals),
        ('DNT:lab-gates', decode_lab_gates),
        ('DNT:turning-space', decode_turning_space),
        ('DNT:chain-grade', decode_chain_grade),
        ('DNT:freezer-pending', decode_freezer_pending),
        ('DNT:handoff-agents', decode_handoff_agents),
        ('DNT:return-delay', decode_return_delay),
        ('DNT:lockdown-reach', decode_lockdown_reach),
    )
    roster = {name for name,_ in converters}
    invalid = panel.keys() - roster
    if invalid:
        raise ContractError('unknown_supplier_metric', min(invalid))
    worksheet = {'batch':signer,'signed_at':signed,'unit_map':{},'kind':'handoff_plan'}
    for header, decoder in converters:
        verified = decoder(panel)
        if not verified:
            continue
        measurement, net_value, unit = verified
        if measurement in raw and raw[measurement] != net_value:
            raise ContractError('supplier_value_disagrees', header)
        raw[measurement] = net_value
        worksheet['unit_map'][measurement] = unit
    raw['source_trace'] = worksheet
    raw['received_at'] = previous_stamp
    return raw


def validate_supplier_trace(published, name):
    if not isinstance(published,dict) or published.keys() != {'batch','signed_at','unit_map','kind'}:
        raise ContractError('invalid_supplier_trace',name)
    if published['kind'] != 'handoff_plan':
        raise ContractError('unexpected_supplier_source',name)
    units = published['unit_map']
    unit_reference = {'route_duration': 'min', 'tray_positions': '件', 'temperature_band': 'C', 'signed_stops': 'count', 'corridor_walk': 'min', 'vehicle_margin': 'min', 'route_drift': 'min', 'release_clock': 'min', 'pack_time': 'min', 'remaining_handoff': 'min', 'shuttle_wait': 'min', 'tamper_seals': '件', 'lab_gates': 'count', 'turning_space': 'cm', 'chain_grade': 'grade', 'freezer_pending': 'count', 'handoff_agents': 'count', 'return_delay': 'min', 'lockdown_reach': 'km'}
    if not isinstance(units,dict) or not units or any(unit_reference.get(field) != unit for field,unit in units.items()):
        raise ContractError('unmapped_supplier_trace',name)
    return {'batch':key(published['batch']), 'signed_at':instant(published['signed_at'],name),
             'unit_map':units, 'kind':'handoff_plan'}

REQUIRED = frozenset(())


def verify(row, existing):
    for starts, stops in (('pickup_starts', 'handoff_by'),):
        begin, end = row.custody_details.get(starts), row.custody_details.get(stops)
        if (begin is None) != (end is None) or (begin is not None and begin >= end):
            raise ContractError('invalid_listing_window', row.ref)
    if not row.token_weights():
        raise ContractError('empty_search_index', row.ref)
    earlier = existing.get(row.ref)
    observed = row.custody_details.get('received_at')
    if earlier and observed is not None and earlier.get('received_at', 0) > observed:
        raise ContractError('late_listing_update', row.ref)
