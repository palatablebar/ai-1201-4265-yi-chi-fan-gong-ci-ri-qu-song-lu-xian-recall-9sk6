from heapq import heappop, heappush
import re

from ..schema import ContractError, active, number, phrase, terms, validate_request_filters


# 前段诊所别名沿规则展开的配额：达到上限即截断后续展开，避免别名表淹没查询主词。
EXPANSION_QUOTA = 18


def resolve_glossary(rows, scope, at):
    applicable = [row for row in rows if active(row, at) and row.scope in ('global', scope)]
    applicable.sort(key=lambda row: (-(row.scope == scope), -row.priority, -row.starts, row.ref))
    references = {}
    for row in applicable:
        references.setdefault(row.form, row)
    return references


def resolve_terms(query, glossary, matches, expansion_limit=EXPANSION_QUOTA):
    # Keep phrases close to the start of the dispatch or edition request ahead of incidental text.
    initial = [term for term in glossary if matches(query,term)]
    initial.sort(key=lambda term:(query.index(term),-glossary[term].priority,-len(term),term))
    expansions = []
    versions = []
    rejected = set()
    consulted = set()

    def traverse(word, ancestors):
        if len(ancestors)>5 or len(expansions)>=expansion_limit:
            return
        if word in consulted:
            return
        rule = glossary[word]
        consulted.add(word)
        versions.append(rule.ref)
        chain = (*ancestors,word)
        for term in rule.expansions:
            if term in chain:
                rejected.add(term)
                continue
            if term not in expansions:
                expansions.append(term)
            if term in glossary:
                traverse(term,chain)
            if len(expansions)>=expansion_limit:
                return

    for root in initial:
        traverse(root,())
    return expansions, versions, rejected


def bounded_phrase(query, form):
    return re.search(r'(?<!\w)' + re.escape(form) + r'(?!\w)', query) is not None


def rewrite(frame, rows):
    normalized = normalize(frame.demand)
    cleaned = normalized
    cleaned = strip_facets(frame, cleaned)
    dictionary = resolve_glossary(rows, frame.demand.scope, frame.demand.at)
    expansions, triggered, cycles = resolve_terms(cleaned, dictionary, matcher)
    clue_tokens = (token for form in (cleaned, *expansions) for token in terms(form))
    frame.clinic_terms = tuple(dict.fromkeys(clue_tokens))[:40]
    frame.pickup_trace['rewritten'] = cleaned
    frame.pickup_trace['glossary_rules'] = triggered
    if cycles:
        frame.routing_exclusions['alias_cycle_stopped'] += len(cycles)
    annotate(frame, normalized, expansions)


def normalize(demand):
    return phrase(re.sub(r'\b(?:no[.]|case)\s*([0-9]+)', r'\1', demand.query, flags=re.I))


def matcher(query, form):
    return bounded_phrase(query, form)


def annotate(frame, cleaned, expansions):
    if triggered := frame.pickup_trace.get('glossary_rules'):
        frame.pickup_trace['expansion_count'] = len(expansions)
        frame.pickup_trace['expansion_quota'] = EXPANSION_QUOTA
        # 展开数达到配额上限即说明配额截断可能发生（配额一满就截断后续展开）。
        frame.pickup_trace['expansion_truncated'] = len(expansions) >= EXPANSION_QUOTA


UNIT_TOKENS = {'件': ('件','units'), 'count': ('count','pcs'), 'h': ('h','小时'), 'mm': ('mm','毫米'),
               'Nm3/h': ('nm3/h','标方每小时'), 'kPa': ('kpa','千帕'), 'percent': ('%','％'),
               'Nm': ('nm','牛米'), 'grade': ('grade','级'), 'legs': ('legs','段'), 'days': ('d','天'),
               'records': ('records','条'), 'm': ('m','米'), 'deg': ('°','度'), 'Hz': ('hz','赫兹'),
               'parts': ('parts','份'), 'ratio': ('ratio','倍'), '册': ('册',), 'km': ('km','千米'),
               '张': ('张',), 'kW': ('kw','千瓦'), 'm/s': ('m/s','米每秒'), 'min': ('min','分钟'),
               'C': ('c','℃','摄氏度'), 'cm': ('cm','厘米'), 'kg': ('kg','千克'), 'kg/m3': ('kg/m3','千克每立方米'),
               '元': ('元',), '千元': ('千元',), '百人': ('百人',), '行': ('行',), '个': ('个',),
               '人': ('人',), '处': ('处',), 's': ('s','秒'), 'lph': ('l/h','升每小时'), 'years': ('y','年'),
               'months': ('months','月'), 'N': ('n','牛'), 'ms': ('ms','毫秒'), 'minutes': ('min','分钟'),
               'dB': ('db','分贝'), 'chars': ('chars','字符'), '晚': ('晚','夜')}


def decode_quantity(raw, unit):
    source = phrase(raw)
    accepted = sorted(UNIT_TOKENS[unit], key=len, reverse=True)
    for suffix in accepted:
        if source.endswith(suffix):
            source = source[:-len(suffix)].strip()
            break
    if not re.fullmatch(r'(?:[0-9]{1,7})(?:\.[0-9]{1,4})?', source):
        raise ContractError('invalid_query_measurement', raw)
    return number(float(source), unit, 0, 1_000_000)


MEASUREMENT_FIELDS = {
    'max_courier_minutes': 'min',
    'required_tray_positions': '件',
    'target_box_temp': 'C',
    'minimum_signed_stops': 'count',
    'max_on_foot': 'min',
    'minimum_vehicle_margin': 'min',
    'max_arrival_drift': 'min',
    'max_clock_delay': 'min',
    'min_prep_minutes': 'min',
    'min_remaining_handoff': 'min',
    'max_shuttle_wait': 'min',
    'minimum_tamper_seals': '件',
    'allowed_labs': 'count',
    'requested_turning_space': 'cm',
    'grade_required': 'grade',
    'max_freezer_pending': 'count',
    'min_agents': 'count',
    'max_return_delay': 'min',
    'lockdown_limit': 'km',
}


def strip_facets(frame, normalized):
    markers = re.compile(r'(?<!\w)([a-z][a-z0-9_]{2,63})\s*[=:]\s*([^ \t,;，；]+)')
    configured = {}
    parts = []
    previous = 0
    for marker in markers.finditer(normalized):
        name, raw = marker.group(1, 2)
        if name not in MEASUREMENT_FIELDS:
            continue
        if name in configured:
            raise ContractError('duplicate_query_measurement', name)
        configured[name] = decode_quantity(raw, MEASUREMENT_FIELDS[name])
        parts.append(normalized[previous:marker.start()])
        previous = marker.end()
    parts.append(normalized[previous:])
    for name, inferred in configured.items():
        if name in frame.demand.custody_details and frame.demand.custody_details[name] != inferred:
            raise ContractError('conflicting_query_measurement', name)
    if configured:
        from dataclasses import replace
        effective = validate_request_filters(configured | frame.demand.custody_details)
        frame.demand = replace(frame.demand, custody_details=effective)
        frame.pickup_trace['quantities'] = configured
    return phrase(' '.join(parts))
