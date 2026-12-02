from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
import hashlib
import json
import math
import re
import time
import unicodedata


class ContractError(ValueError):
    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def checksum(value):
    return hashlib.sha256(encode(value).encode('utf-8')).hexdigest()


def phrase(value):
    normalized = unicodedata.normalize('NFKC', value).casefold()
    return ' '.join(normalized.split())


def terms(value):
    return tuple(dict.fromkeys(re.findall(r'[^\W_]+', phrase(value))))


def text(value, field, limit=200):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ContractError('invalid_text', field)
    if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ContractError('invalid_text', field)
    return value.strip()


def key(value, name='key'):
    value = text(value, name, 96)
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,95}', value):
        raise ContractError('invalid_key', name)
    return value


def integer(value, name, lower, upper):
    if type(value) is not int or not lower <= value <= upper:
        raise ContractError('invalid_integer', name)
    return value


def number(value, name, lower, upper):
    if type(value) not in (float, int) or not lower <= value <= upper:
        raise ContractError('invalid_number', name)
    return float(value)


def choices(value, name, allowed):
    if not isinstance(value, str) or value not in allowed:
        raise ContractError('invalid_choice', name)
    return value


def boolean(value, name):
    if type(value) is not bool:
        raise ContractError('invalid_boolean', name)
    return value


def strings(value, name, normalizer=text):
    if not isinstance(value, (list, tuple)) or len(value) > 32:
        raise ContractError('invalid_list', name)
    return tuple(dict.fromkeys(normalizer(item, name) for item in value))


def instant(value, name):
    return integer(value, name, 0, 32_503_680_000)


def temporal(row):
    begin = instant(row.get('starts', 0), 'starts')
    end = row.get('ends')
    if end is not None and instant(end, 'ends') <= begin:
        raise ContractError('invalid_window', 'ends must be strictly later than starts')
    return begin, end


@dataclass(frozen=True, slots=True)
class HandoffInquiry:
    query: str
    at: int
    actor: str
    scope: str
    limit: int
    custody_details: dict
    thread: str | None

    @classmethod
    def parse(cls, raw, actor=None):
        unknown = raw.keys() - {'query', 'at', 'actor', 'scope', 'limit', 'facts', 'thread'}
        if unknown:
            raise ContractError('unknown_request_field', min(unknown))
        custody_details = raw.get('facts', {})
        if not isinstance(custody_details, dict) or len(custody_details) > 24:
            raise ContractError('invalid_facts', 'facts must be an object with at most 24 fields')
        claimed_actor = raw.get('actor', actor or 'operator')
        if actor is not None and claimed_actor != actor:
            raise ContractError('actor_mismatch', 'the request actor is determined by the gateway')
        return cls(
            text(raw.get('query'), 'query', 480),
            instant(raw.get('at', int(time.time())), 'at'),
            key(claimed_actor, 'actor'),
            key(raw.get('scope', 'desk'), 'scope'),
            integer(raw.get('limit', 5), 'limit', 1, 20),
            validate_request_filters(custody_details),
            key(raw['thread'], 'thread') if raw.get('thread') is not None else None,
        )


@dataclass(frozen=True, slots=True)
class CourierOffer:
    ref: str
    label: str
    group: str
    custody_details: dict
    votes: tuple[tuple[str, float], ...] = ()

    @property
    def score(self):
        return math.fsum(weight for _, weight in self.votes)

    def vote(self, name, amount, **updates):
        return replace(self, votes=(*self.votes, (name, amount)), custody_details=self.custody_details | updates)

    def deliver(self, fields):
        result = {'ref': self.ref, 'label': self.label, 'group': self.group, 'score': round(self.score, 8),
                  'signals': {key: round(weight, 8) for key, weight in self.votes}}
        result.update({name: self.custody_details[name] for name in fields if name in self.custody_details})
        return result


@dataclass(slots=True)
class RouteReview:
    demand: HandoffInquiry
    clinic_terms: tuple[str, ...] = ()
    relay_offers: dict[str, CourierOffer] = field(default_factory=dict)
    routing_exclusions: Counter = field(default_factory=Counter)
    corridor_releases: dict = field(default_factory=dict)
    preceding_handoff: dict = field(default_factory=dict)
    feedback: dict = field(default_factory=dict)
    internal: dict = field(default_factory=dict)
    indexed: set[str] | None = None
    withdrawn: set[str] = field(default_factory=set)
    pickup_trace: dict = field(default_factory=dict)
    approved_handoffs: list[dict] = field(default_factory=list)
    # Per-reference elimination trail so the batch planner can explain why a
    # reserved dedicated line lost its slot after the generic gates ran.
    excluded_refs: dict[str, str] = field(default_factory=dict)
    dropped_offers: dict[str, CourierOffer] = field(default_factory=dict)
    batch_manifest: dict | None = None

    def __post_init__(self):
        self.clinic_terms = self.clinic_terms or terms(self.demand.query)

    def reject(self, reference, reason):
        entry = self.relay_offers.pop(reference, None)
        if entry is not None:
            self.dropped_offers[reference] = entry
            self.excluded_refs[reference] = reason
            self.routing_exclusions[reason] += 1

    def ordered(self):
        return sorted(self.relay_offers.values(), key=lambda entry: (-entry.score, entry.ref))


def active(row, at):
    return row.starts <= at and (row.ends is None or at < row.ends)



def amount(raw, label, minimum, maximum, precision):
    measurement = number(raw, label, minimum, maximum)
    quantized = round(measurement, precision)
    if abs(quantized - measurement) > 1e-9:
        raise ContractError('invalid_precision', label)
    return quantized


def measurements(raw, name):
    if not isinstance(raw, (list,tuple)) or len(raw) != 3:
        raise ContractError('invalid_dimensions', name)
    return tuple(amount(edge, name, .1, 2000, 2) for edge in raw)


def validate_request_filters(submitted):
    checked = {}
    if 'pickup_from' in submitted:
        pickup_from = submitted['pickup_from']
        checked['pickup_from'] = text(pickup_from, 'pickup_from', 120)
    if 'pickup_at' in submitted:
        pickup_at = submitted['pickup_at']
        checked['pickup_at'] = instant(pickup_at, 'pickup_at')
    if 'handoff_grade' in submitted:
        handoff_grade = submitted['handoff_grade']
        checked['handoff_grade'] = (text(handoff_grade, 'handoff_grade', 96) if isinstance(handoff_grade, str) else strings(handoff_grade, 'handoff_grade'))
    if 'package_class' in submitted:
        package_class = submitted['package_class']
        checked['package_class'] = text(package_class, 'package_class', 120)
    if 'max_courier_minutes' in submitted:
        max_courier_minutes = submitted['max_courier_minutes']
        checked['max_courier_minutes'] = amount(max_courier_minutes, 'max_courier_minutes', 0, 10000, 2)
    if 'required_tray_positions' in submitted:
        required_tray_positions = submitted['required_tray_positions']
        checked['required_tray_positions'] = amount(required_tray_positions, 'required_tray_positions', 0, 5000, 0)
    if 'target_box_temp' in submitted:
        target_box_temp = submitted['target_box_temp']
        checked['target_box_temp'] = amount(target_box_temp, 'target_box_temp', 0, 300, 2)
    if 'minimum_signed_stops' in submitted:
        minimum_signed_stops = submitted['minimum_signed_stops']
        checked['minimum_signed_stops'] = amount(minimum_signed_stops, 'minimum_signed_stops', 0, 10000, 0)
    if 'max_on_foot' in submitted:
        max_on_foot = submitted['max_on_foot']
        checked['max_on_foot'] = amount(max_on_foot, 'max_on_foot', 0, 10000, 2)
    if 'minimum_vehicle_margin' in submitted:
        minimum_vehicle_margin = submitted['minimum_vehicle_margin']
        checked['minimum_vehicle_margin'] = amount(minimum_vehicle_margin, 'minimum_vehicle_margin', 0, 10000, 2)
    if 'max_arrival_drift' in submitted:
        max_arrival_drift = submitted['max_arrival_drift']
        checked['max_arrival_drift'] = amount(max_arrival_drift, 'max_arrival_drift', 0, 10000, 2)
    if 'max_clock_delay' in submitted:
        max_clock_delay = submitted['max_clock_delay']
        checked['max_clock_delay'] = amount(max_clock_delay, 'max_clock_delay', 0, 10000, 2)
    if 'min_prep_minutes' in submitted:
        min_prep_minutes = submitted['min_prep_minutes']
        checked['min_prep_minutes'] = amount(min_prep_minutes, 'min_prep_minutes', 0, 10000, 2)
    if 'min_remaining_handoff' in submitted:
        min_remaining_handoff = submitted['min_remaining_handoff']
        checked['min_remaining_handoff'] = amount(min_remaining_handoff, 'min_remaining_handoff', 0, 10000, 2)
    if 'max_shuttle_wait' in submitted:
        max_shuttle_wait = submitted['max_shuttle_wait']
        checked['max_shuttle_wait'] = amount(max_shuttle_wait, 'max_shuttle_wait', 0, 10000, 2)
    if 'minimum_tamper_seals' in submitted:
        minimum_tamper_seals = submitted['minimum_tamper_seals']
        checked['minimum_tamper_seals'] = amount(minimum_tamper_seals, 'minimum_tamper_seals', 0, 5000, 0)
    if 'allowed_labs' in submitted:
        allowed_labs = submitted['allowed_labs']
        checked['allowed_labs'] = amount(allowed_labs, 'allowed_labs', 0, 10000, 0)
    if 'requested_turning_space' in submitted:
        requested_turning_space = submitted['requested_turning_space']
        checked['requested_turning_space'] = amount(requested_turning_space, 'requested_turning_space', 0, 5000, 2)
    if 'grade_required' in submitted:
        grade_required = submitted['grade_required']
        checked['grade_required'] = amount(grade_required, 'grade_required', 0, 10, 0)
    if 'max_freezer_pending' in submitted:
        max_freezer_pending = submitted['max_freezer_pending']
        checked['max_freezer_pending'] = amount(max_freezer_pending, 'max_freezer_pending', 0, 10000, 0)
    if 'min_agents' in submitted:
        min_agents = submitted['min_agents']
        checked['min_agents'] = amount(min_agents, 'min_agents', 0, 10000, 0)
    if 'max_return_delay' in submitted:
        max_return_delay = submitted['max_return_delay']
        checked['max_return_delay'] = amount(max_return_delay, 'max_return_delay', 0, 10000, 2)
    if 'lockdown_limit' in submitted:
        lockdown_limit = submitted['lockdown_limit']
        checked['lockdown_limit'] = amount(lockdown_limit, 'lockdown_limit', 0, 25000, 3)
    extras = submitted.keys() - checked.keys()
    if extras:
        raise ContractError('unknown_business_field', min(extras))
    return checked

def extract_measurements(row):
    resolved = {}
    if 'route_duration' in row:
        route_duration = row['route_duration']
        resolved['route_duration'] = amount(route_duration, 'route_duration', 0, 10000, 2)
    if 'tray_positions' in row:
        tray_positions = row['tray_positions']
        resolved['tray_positions'] = amount(tray_positions, 'tray_positions', 0, 5000, 0)
    if 'temperature_band' in row:
        temperature_band = row['temperature_band']
        resolved['temperature_band'] = amount(temperature_band, 'temperature_band', 0, 300, 2)
    if 'signed_stops' in row:
        signed_stops = row['signed_stops']
        resolved['signed_stops'] = amount(signed_stops, 'signed_stops', 0, 10000, 0)
    if 'corridor_walk' in row:
        corridor_walk = row['corridor_walk']
        resolved['corridor_walk'] = amount(corridor_walk, 'corridor_walk', 0, 10000, 2)
    if 'vehicle_margin' in row:
        vehicle_margin = row['vehicle_margin']
        resolved['vehicle_margin'] = amount(vehicle_margin, 'vehicle_margin', 0, 10000, 2)
    if 'route_drift' in row:
        route_drift = row['route_drift']
        resolved['route_drift'] = amount(route_drift, 'route_drift', 0, 10000, 2)
    if 'release_clock' in row:
        release_clock = row['release_clock']
        resolved['release_clock'] = amount(release_clock, 'release_clock', 0, 10000, 2)
    if 'pack_time' in row:
        pack_time = row['pack_time']
        resolved['pack_time'] = amount(pack_time, 'pack_time', 0, 10000, 2)
    if 'remaining_handoff' in row:
        remaining_handoff = row['remaining_handoff']
        resolved['remaining_handoff'] = amount(remaining_handoff, 'remaining_handoff', 0, 10000, 2)
    if 'shuttle_wait' in row:
        shuttle_wait = row['shuttle_wait']
        resolved['shuttle_wait'] = amount(shuttle_wait, 'shuttle_wait', 0, 10000, 2)
    if 'tamper_seals' in row:
        tamper_seals = row['tamper_seals']
        resolved['tamper_seals'] = amount(tamper_seals, 'tamper_seals', 0, 5000, 0)
    if 'lab_gates' in row:
        lab_gates = row['lab_gates']
        resolved['lab_gates'] = amount(lab_gates, 'lab_gates', 0, 10000, 0)
    if 'turning_space' in row:
        turning_space = row['turning_space']
        resolved['turning_space'] = amount(turning_space, 'turning_space', 0, 5000, 2)
    if 'chain_grade' in row:
        chain_grade = row['chain_grade']
        resolved['chain_grade'] = amount(chain_grade, 'chain_grade', 0, 10, 0)
    if 'freezer_pending' in row:
        freezer_pending = row['freezer_pending']
        resolved['freezer_pending'] = amount(freezer_pending, 'freezer_pending', 0, 10000, 0)
    if 'handoff_agents' in row:
        handoff_agents = row['handoff_agents']
        resolved['handoff_agents'] = amount(handoff_agents, 'handoff_agents', 0, 10000, 0)
    if 'return_delay' in row:
        return_delay = row['return_delay']
        resolved['return_delay'] = amount(return_delay, 'return_delay', 0, 10000, 2)
    if 'lockdown_reach' in row:
        lockdown_reach = row['lockdown_reach']
        resolved['lockdown_reach'] = amount(lockdown_reach, 'lockdown_reach', 0, 25000, 3)
    return resolved
