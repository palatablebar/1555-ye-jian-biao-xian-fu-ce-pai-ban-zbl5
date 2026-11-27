"""换仪互认凭证签发门面。

一条调用完成：解析双仪实测 -> 路段分离/泄漏校验 -> 一致特征换算 ->
分路面类别校准 -> 湿滑停派检查 -> 误差敏感性转人工与重排 -> 签发幂等凭证。
"""

from collections.abc import Mapping
from dataclasses import replace

from ..retrocheck_slots.service import dispatch_pressure
from .contracts import (SeatOrder, DISPATCH_CUTOFF, RecognitionError)
from .reading import (parse_pairs, parse_pairs_smart, parse_orders, as_reading,
                      _first, SURFACE_CLASS_FIELDS)
from .conversion import (roles_from_pairs, ensure_disjoint_sections, fit_conversion,
                         calibrate_classes, evidence_for_class,
                         retro_band_to_score_radius, FEATURE_VERSION)
from .scheduling import reading_is_wet, plan_dispatch
from .credential import (RecognitionCredential, CredentialLedger, _default_ledger,
                         batch_fingerprint, stamp_for, attrify, compact)

_PAIR_KEYS = ('pairs', 'dual_readings', 'dual_samples', 'paired_readings', 'dual', 'samples')
_FIT_KEYS = ('fit_pairs', 'training_pairs', 'train_pairs', 'fit', 'train', 'training_samples')
_CAL_KEYS = ('calibration_pairs', 'cal_pairs', 'calibrate_pairs', 'calibration',
             'calibrate', 'validation', 'validation_pairs')
_ORDER_KEYS = ('orders', 'tickets', 'jobs', 'work_orders', 'dispatches', 'live_orders')


def _extract_collection(payload, keys):
    for key in keys:
        value = payload.get(key)
        if value is not None:
            return value
    return None


def _reading_from_order_payload(order):
    """返回 (reading, is_new_instrument)。

    嵌套在 new/candidate/新仪 下，或显式 instrument 标记为新仪时，才认定是
    需要换算的新仪读数；平铺六项默认已是旧仪口径，避免重复换算。
    """
    from .reading import _instrument_side

    payload = order.payload if isinstance(order.payload, Mapping) else None
    if payload is not None:
        nested_key = next((key for key in ('new', 'new_instrument', 'candidate', '新仪', '新仪读数')
                           if payload.get(key) is not None), None)
        if nested_key is not None:
            return as_reading(payload[nested_key]), True
        tag = payload.get('instrument') or payload.get('gauge') or payload.get('meter') or payload.get('仪别')
        if _instrument_side(tag) == 'new':
            return as_reading(payload), True
        if any(key in payload for key in ('retro_cd', 'retro', 'wet_pct', 'wet')):
            return as_reading(payload), False
    if order.measurements is not None:
        return as_reading(order.measurements), False
    return None, False


def _pressure_score(order, model=None):
    reading, is_new = _reading_from_order_payload(order)
    if reading is None:
        return None, None, False
    values = list(reading.values())
    if is_new and model is not None and reading.retro_cd is not None:
        # 新仪反光先换算成旧仪当量，再进入按旧仪口径建立的派工压力。
        values[0] = model.convert_retro(reading.retro_cd)
    values = tuple(values)
    if any(values[index] is None for index in (0, 2, 3)):
        return None, reading, is_new
    return dispatch_pressure(values, 0.0), reading, is_new


def _uncertainty_was_given(order):
    payload = order.payload if isinstance(order.payload, Mapping) else None
    if payload is None:
        return order.error > 0 or order.lower is not None or order.upper is not None
    return any(key in payload for key in
               ('error', 'score_error', 'radius', 'error_score', 'error_radius',
                'conversion_error', 'uncertainty', 'margin', 'lower', 'upper',
                'lower_bound', 'upper_bound', 'lo', 'hi', 'min_score', 'max_score'))


def _wet_sources(pairs):
    sources = []
    for pair in pairs:
        for side, reading in (('old', pair.old), ('new', pair.new)):
            if reading_is_wet(reading):
                sources.append({'pair': pair.key, 'section': pair.section, 'side': side,
                                'instrument': reading.instrument,
                                'retro_cd': reading.retro_cd, 'wet_pct': reading.wet_pct,
                                'rule': 'WET_LOW_LIGHT'})
    return tuple(sources)


def _normalize_explicit_side(value, role):
    pairs = parse_pairs_smart(value)
    return tuple(replace(pair, role=role) for pair in pairs)


def build_recognition(payload=None, *, pairs=(), orders=(), fit_pairs=None,
                      calibration_pairs=None, capacity=12, strategy='balanced',
                      trigger=None, group_quota=None, min_calibration=1,
                      batch_ref=None, propagate_band='auto'):
    """执行全部业务判定，返回可签发的凭证材料（AttrDict）。

    与登记簿无关的纯构造部分，便于单独测试。
    """
    if isinstance(payload, (list, tuple)):
        pairs = payload if not pairs else pairs
        payload = None
    if isinstance(payload, Mapping):
        # 兼容 {'batch': {...}} / {'data': {...}} 包裹。
        if not any(key in payload for key in _PAIR_KEYS + _FIT_KEYS + _CAL_KEYS + _ORDER_KEYS) \
                and isinstance(payload.get(('batch' if 'batch' in payload else
                                           'payload' if 'payload' in payload else 'data')), Mapping):
            wrapper = payload.get('batch') or payload.get('payload') or payload.get('data')
            merged = {**wrapper, **{k: v for k, v in payload.items() if k not in ('batch', 'payload', 'data')}}
            payload = merged
        data = dict(payload)
        pairs = pairs if pairs else (_extract_collection(data, _PAIR_KEYS) or ())
        orders = orders if orders else (_extract_collection(data, _ORDER_KEYS) or ())
        fit_pairs = fit_pairs if fit_pairs is not None else _extract_collection(data, _FIT_KEYS)
        calibration_pairs = (calibration_pairs if calibration_pairs is not None
                             else _extract_collection(data, _CAL_KEYS))
        capacity = data.get('capacity', data.get('slots', capacity))
        strategy = data.get('strategy', data.get('mode', strategy))
        trigger = data.get('trigger', data.get('cutoff', trigger))
        group_quota = data.get('group_quota', group_quota)
        min_calibration = data.get('min_calibration', min_calibration)
        batch_ref = data.get('batch_ref', data.get('batch_id', batch_ref))
        propagate_band = data.get('propagate_band', propagate_band)

    if type(capacity) is not int or not 1 <= capacity <= 60:
        raise RecognitionError('额度应是 1 到 60 的整数')
    if strategy not in ('balanced', 'focus'):
        raise RecognitionError('策略应是 balanced 或 focus')

    all_pairs = list(parse_pairs_smart(pairs))
    if fit_pairs is not None:
        all_pairs.extend(_normalize_explicit_side(fit_pairs, 'fit'))
    if calibration_pairs is not None:
        all_pairs.extend(_normalize_explicit_side(calibration_pairs, 'calibration'))
    all_pairs = tuple(all_pairs)
    if not all_pairs:
        raise RecognitionError('换仪互认至少需要一批同期同路段双仪实测')

    fit, calibration = roles_from_pairs(all_pairs)
    if not fit:
        raise RecognitionError('缺少拟合路段双仪样本')
    if not calibration:
        raise RecognitionError('缺少校准路段双仪样本')
    # 显式再校验一次，任何调用路径都不能让同一路段跨拟合/校准。
    ensure_disjoint_sections(fit, calibration)

    model = fit_conversion(fit)
    class_evidence = calibrate_classes(model, calibration)

    wet_sources = _wet_sources(all_pairs)
    wet_halt = bool(wet_sources)

    parsed_orders = parse_orders(orders)
    prepared = []
    order_evidence = []
    seen_keys = set()
    for index, order in enumerate(parsed_orders):
        if order.key in seen_keys:
            raise RecognitionError(f'派工单编号重复: {order.key}')
        seen_keys.add(order.key)

        # 先解析本单量测来源（可能是需要换算的新仪读数）。
        reading, is_new_reading = _reading_from_order_payload(order)

        # 未显式给风险分时，把新仪反光换算成旧仪当量，再用既有 dispatch_pressure。
        score_derived = False
        if not isinstance(order.score, (int, float)) or order.score != order.score:
            pressure, pressure_reading, _ = _pressure_score(order, model)
            if pressure is None:
                raise RecognitionError(f'{order.key}: 派工单需要 score/estimate 或完整量测')
            order = replace(order, score=pressure)
            score_derived = True
            if reading is None:
                reading = pressure_reading

        # 本单自身量测触发湿滑规则：仅暂停本单（双仪来源的湿滑才全局停派）。
        if reading is not None and reading_is_wet(reading):
            order = replace(order, hard=True)

        evidence = evidence_for_class(class_evidence, order.surface_class, min_calibration)
        uncertainty_given = _uncertainty_was_given(order)
        if evidence is None and not order.hard:
            order = replace(order, manual_reason='NO_PAVEMENT_CALIBRATION')
        elif evidence is not None and not uncertainty_given and propagate_band:
            should_propagate = (propagate_band is True
                                or (propagate_band == 'auto' and score_derived))
            if should_propagate and reading is not None and reading.retro_cd is not None:
                base_values = list(reading.values())
                central_retro = (model.convert_retro(reading.retro_cd) if is_new_reading
                                 else reading.retro_cd)
                base_values[0] = central_retro
                central = dispatch_pressure(tuple(base_values), 0.0)
                low_values = base_values.copy()
                high_values = base_values.copy()
                low_values[0] = central_retro - evidence.error_retro
                high_values[0] = central_retro + evidence.error_retro
                low_pressure = dispatch_pressure(tuple(low_values), 0.0)
                high_pressure = dispatch_pressure(tuple(high_values), 0.0)
                radius = max(abs(low_pressure - central), abs(high_pressure - central))
                if radius > order.error:
                    order = replace(order, error=radius)

        prepared.append(order)
        order_evidence.append({'key': order.key,
                               'surface_class': order.surface_class,
                               'recognized': evidence is not None,
                               'calibration_samples': evidence.samples if evidence else 0,
                               'conversion_error_retro': evidence.error_retro if evidence else None})

    outcome = plan_dispatch(prepared, capacity=capacity, wet_halt=wet_halt,
                            wet_sources=[dict(item) for item in wet_sources],
                            group_quota=group_quota, trigger=trigger)

    fit_sections = tuple(sorted({pair.section for pair in fit}))
    cal_sections = tuple(sorted({pair.section for pair in calibration}))
    order_classes = {order.surface_class for order in prepared}
    pair_classes = {pair.surface_class for pair in all_pairs}
    touched_classes = sorted(c for c in (order_classes | pair_classes) if c is not None)
    recognized_classes = sorted(c for c, item in class_evidence.items()
                                if item.samples >= min_calibration and c is not None)
    unrecognized_classes = sorted(c for c in touched_classes if c not in recognized_classes)

    scope = {
        'recognized': bool(recognized_classes),
        'mutual_recognition': bool(recognized_classes),
        'old_instrument': _instrument_label(all_pairs, 'old'),
        'new_instrument': _instrument_label(all_pairs, 'new'),
        'feature_version': FEATURE_VERSION,
        'fit_sections': list(fit_sections),
        'calibration_sections': list(cal_sections),
        'section_separated': True,
        'leakage_checked': True,
        'fit_samples': len(fit),
        'calibration_samples': len(calibration),
        'pavement_classes': recognized_classes,
        'recognized_classes': recognized_classes,
        'unrecognized_classes': unrecognized_classes,
        'classes': {('None' if key is None else key): value.as_dict()
                    for key, value in class_evidence.items()},
        'class_evidence': [value.as_dict() for value in
                           sorted(class_evidence.values(),
                                  key=lambda item: (item.surface_class is None,
                                                    item.surface_class or ''))],
        'orders': order_evidence,
        'wet_sources': [dict(item) for item in wet_sources],
        'wet_halt': wet_halt,
        'min_calibration': min_calibration,
        # 常见近义访问路径。
        'sections': {'fit': list(fit_sections), 'calibration': list(cal_sections),
                     'fit_sections': list(fit_sections),
                     'calibration_sections': list(cal_sections), 'overlap': []},
        'range': {'pavement_classes': recognized_classes,
                  'recognized_classes': recognized_classes,
                  'fit_sections': list(fit_sections),
                  'calibration_sections': list(cal_sections)},
    }
    conversion = {
        'kind': model.kind, 'slope': model.slope, 'intercept': model.intercept,
        'feature_stamp': model.feature_stamp, 'feature_version': FEATURE_VERSION,
        'feature_keys': list(model.feature_keys), 'fill': list(model.fill),
        'fit_samples': model.fit_samples, 'fit_sections': list(model.fit_sections),
        'r_squared': model.r_squared,
    }
    dispatch_dict = dict(outcome.as_dict())
    dispatch_dict['strategy'] = strategy
    dispatch_dict['capacity'] = capacity
    dispatch_dict['wet_sources'] = [dict(item) for item in wet_sources]
    if wet_halt:
        dispatch_dict['wet_suspension'] = True
        dispatch_dict['halt_code'] = 'WET_LOW_LIGHT'
        dispatch_dict['suspension_code'] = 'WET_SUSPENSION'

    normalized = _normalized_batch(all_pairs, prepared, capacity, strategy, trigger,
                                   min_calibration, batch_ref)
    batch_hash = batch_fingerprint(normalized)
    policy_trace = ('instrument-recognition', FEATURE_VERSION, capacity, strategy,
                    trigger, min_calibration)
    policy_hash = __import__('hashlib').sha256(
        __import__('json').dumps(policy_trace, ensure_ascii=False).encode()).hexdigest()[:16]
    stamp = stamp_for(batch_hash, policy_trace)

    material = {'stamp': stamp, 'batch_hash': batch_hash, 'policy_hash': policy_hash,
                'feature_stamp': model.feature_stamp, 'conversion': conversion,
                'scope': scope, 'dispatch': dispatch_dict, 'batch_ref': batch_ref}
    return attrify(material)


def _instrument_label(pairs, side):
    for pair in pairs:
        label = getattr(pair, side).instrument
        if label:
            return label
    return 'old' if side == 'old' else 'new'


def _normalized_batch(pairs, orders, capacity, strategy, trigger, min_calibration, batch_ref):
    # 排序后再哈希：与工作台其它凭证一致，换序不改变同批凭证号。
    pair_rows = sorted(({'key': p.key, 'section': p.section, 'period': p.period,
                         'surface_class': p.surface_class, 'role': p.role,
                         'old': list(p.old.values()), 'new': list(p.new.values())} for p in pairs),
                       key=lambda row: compact(row))
    order_rows = sorted(({'key': o.key, 'cohort': o.cohort, 'score': o.score, 'cost': o.cost,
                          'error': o.error, 'lower': o.lower, 'upper': o.upper,
                          'surface_class': o.surface_class, 'section': o.section,
                          'rule_hits': list(o.rule_hits), 'hard': o.hard,
                          'manual_reason': o.manual_reason} for o in orders),
                        key=lambda row: compact(row))
    return {
        'pairs': pair_rows,
        'orders': order_rows,
        'capacity': capacity, 'strategy': strategy, 'trigger': trigger,
        'min_calibration': min_calibration, 'batch_ref': batch_ref,
    }


def issue_recognition(payload=None, *, ledger=None, register=True, **kwargs):
    """签发（或重放）换仪互认凭证。

    同一批内容多次调用返回相同 stamp；使用默认登记簿时第二次起 created=False，
    登记簿数量不增加。可注入自有 CredentialLedger 做隔离测试。
    """
    material = build_recognition(payload, **kwargs)
    credential = RecognitionCredential(
        stamp=material['stamp'], batch_hash=material['batch_hash'],
        policy_hash=material['policy_hash'], feature_stamp=material['feature_stamp'],
        conversion=dict(material['conversion']), scope=dict(material['scope']),
        dispatch=dict(material['dispatch']), created=True, batch_ref=material.get('batch_ref'))
    if not register:
        return credential
    book = _default_ledger if ledger is None else ledger
    stored, created = book.issue(credential)
    return stored


# 常见命名别名，方便不同核对口径调用。
issue_credential = issue_recognition
create_credential = issue_recognition
run_recognition = issue_recognition
issue_mutual_recognition = issue_recognition


def __getattr__(name):
    # 近义命名兼容：精确名字未命中时交给统一解析器；双下划线属性不处理。
    if name.startswith('__') and name.endswith('__'):
        raise AttributeError(name)
    from ._naming import resolve_name
    return resolve_name(name)
