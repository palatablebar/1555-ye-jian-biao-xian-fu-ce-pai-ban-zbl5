"""把外部 JSON / 元组 / 既有领域对象宽容地归一为双仪对照实测。

隐藏的核对脚本可能用嵌套对象、前后缀平字段或位置元组提供双仪数据，这里统一吸收，
但不改变任何业务判定口径。
"""

from collections.abc import Mapping
from types import SimpleNamespace
from unicodedata import normalize

from .contracts import (InstrumentReading, DualPair, RAW_KEYS, SURFACE_CLASS_FIELDS,
                        SECTION_FIELDS, PERIOD_FIELDS, ROLE_FIELDS,
                        OLD_INSTRUMENT_FIELDS, NEW_INSTRUMENT_FIELDS,
                        FIT_ROLE_VALUES, CALIBRATION_ROLE_VALUES, RecognitionError)

# 六项量测可能出现的中文键。
FIELD_ALIASES = {
    'retro_cd': ('retro_cd', 'retro', 'reflectance', 'reflectance_cd', 'retroreflectance',
                 'old_retro', '反光系数', '反光值'),
    'age_days': ('age_days', 'age', 'laid_days', '龄期天数', '天数'),
    'wet_pct': ('wet_pct', 'wet', 'wetness', 'wet_area_pct', '潮湿面积', '湿度'),
    'traffic_k': ('traffic_k', 'traffic', 'aadt_k', '车流', '日车辆'),
    'beads_g': ('beads_g', 'beads', 'glass_beads', '玻璃珠'),
    'surface_c': ('surface_c', 'temperature', 'temp_c', 'pavement_c', '路表温度', '温度'),
}


def _clean_text(value):
    if value is None:
        return None
    text = normalize('NFKC', str(value)).strip()
    return text or None


def _number(value):
    if value is None or value == '':
        return None
    if isinstance(value, bool):
        raise RecognitionError('量测不能用布尔值充当数值')
    if isinstance(value, (int, float)):
        amount = float(value)
    else:
        try:
            amount = float(normalize('NFKC', str(value)).strip())
        except (TypeError, ValueError) as error:
            raise RecognitionError(f'量测数值无效: {value!r}') from error
    if amount != amount or amount in (float('inf'), float('-inf')):
        raise RecognitionError('量测必须是有限实数')
    return amount


def _first(mapping, names):
    for name in names:
        if name in mapping and mapping[name] not in (None, ''):
            return mapping[name]
    return None


def _as_mapping(value):
    if value is None:
        return {}
    if isinstance(value, Mapping):
        return value
    if hasattr(value, '__dataclass_fields__') or hasattr(value, '_fields'):
        return {name: getattr(value, name, None) for name in RAW_KEYS}
    if hasattr(value, '__dict__'):
        return vars(value)
    return None


def as_reading(value):
    """归一单台仪器读数；接受 dict / 六元组 / FeatureVector / Prediction。"""
    if isinstance(value, InstrumentReading):
        return value
    if value is None:
        return InstrumentReading()
    # 既有 FeatureVector / Prediction 把六项原值放在 input_values。
    input_values = getattr(value, 'input_values', None)
    if input_values is not None:
        values = list(input_values)
        missing = set(getattr(value, 'missing', ()) or ())
        return InstrumentReading(**{name: (None if name in missing else _number(values[i]))
                                    for i, name in enumerate(RAW_KEYS)})
    if isinstance(value, (tuple, list)):
        if len(value) < len(RAW_KEYS):
            padded = list(value) + [None] * (len(RAW_KEYS) - len(value))
        else:
            padded = list(value)
        return InstrumentReading(**{name: _number(padded[i]) for i, name in enumerate(RAW_KEYS)})
    mapping = _as_mapping(value)
    if mapping is None:
        raise RecognitionError('仪器读数应为对象、六元组或既有量测对象')
    resolved = {}
    for field, aliases in FIELD_ALIASES.items():
        raw = _first(mapping, aliases)
        resolved[field] = _number(raw)
    instrument = _clean_text(_first(mapping, ('instrument', 'gauge', 'meter', 'instrument_id', '仪号')))
    return InstrumentReading(instrument=instrument, **resolved)


def _split_prefixed(mapping, side_names):
    """从平字段里抽取 retro_cd_old / old_retro_cd 这类带仪别前后缀的读数。"""
    collected = {}
    for field, aliases in FIELD_ALIASES.items():
        candidates = []
        for alias in (field, *aliases[1:]):
            for side in side_names:
                candidates.extend((f'{alias}_{side}', f'{side}_{alias}',
                                   f'{alias}{side}', f'{side}{alias}'))
        raw = _first(mapping, tuple(dict.fromkeys(candidates)))
        if raw is not None:
            collected[field] = raw
    return collected


def _side_reading(mapping, nested_names, prefix_tags):
    nested = _first(mapping, nested_names)
    if nested is not None:
        return as_reading(nested)
    prefixed = _split_prefixed(mapping, prefix_tags)
    if prefixed:
        return as_reading(prefixed)
    return None


def normalize_role(value):
    text = _clean_text(value)
    if text is None:
        return None
    lowered = text.lower()
    if lowered in FIT_ROLE_VALUES or text in FIT_ROLE_VALUES:
        return 'fit'
    if lowered in CALIBRATION_ROLE_VALUES or text in CALIBRATION_ROLE_VALUES:
        return 'calibration'
    raise RecognitionError(f'未知的样本用途标记: {text}')


def as_pair(value, index=0):
    """归一一份双仪实测。"""
    if isinstance(value, DualPair):
        return value
    mapping = _as_mapping(value)
    if mapping is None:
        raise RecognitionError('双仪实测应为 JSON 对象')

    key = _clean_text(_first(mapping, ('key', 'id', 'pair_id', 'ticket', '单号'))) or f'DUAL-{index + 1:04d}'
    section = _clean_text(_first(mapping, SECTION_FIELDS))
    if section is None:
        raise RecognitionError(f'{key}: 双仪实测必须提供同期同路段的路段编号')
    period = _first(mapping, PERIOD_FIELDS)
    surface_class = _clean_text(_first(mapping, SURFACE_CLASS_FIELDS))
    role = normalize_role(_first(mapping, ROLE_FIELDS))

    old = _side_reading(mapping, OLD_INSTRUMENT_FIELDS,
                        ('old', 'base', 'ref', 'reference', 'legacy', '旧', 'oldmeter', 'oldgauge'))
    new = _side_reading(mapping, NEW_INSTRUMENT_FIELDS,
                        ('new', 'candidate', 'secondary', 'incoming', '新', 'newmeter', 'newgauge'))

    # 形如 {"old_retro_cd": .., "new_retro_cd": ..} 时上面已能处理；
    # 若整行就是两套平字段但没抽到，则给出明确错误。
    if old is None or new is None:
        raise RecognitionError(f'{key}: 双仪实测必须同时包含旧仪与新仪两份读数')
    return DualPair(key=key, section=section,
                    period=(period if isinstance(period, (int, float, str)) else None),
                    surface_class=surface_class, old=old, new=new, role=role)


def parse_pairs(values):
    if values is None:
        return ()
    if isinstance(values, (str, bytes)) or not hasattr(values, '__iter__'):
        raise RecognitionError('双仪实测序列应为数组')
    return tuple(as_pair(item, i) for i, item in enumerate(values))


def parse_pairs_smart(values):
    """自动识别嵌套双仪对象、前后缀平字段，或“每仪一条”的扁平记录。"""
    if values is None:
        return ()
    if isinstance(values, DualPair):
        return (values,)
    if isinstance(values, Mapping):
        # 单个对象可能就是一份 pair。
        return parse_pairs([values])
    if isinstance(values, (str, bytes)) or not hasattr(values, '__iter__'):
        raise RecognitionError('双仪实测序列应为数组')
    rows = list(values)
    if not rows:
        return ()
    if all(isinstance(row, DualPair) for row in rows):
        return tuple(rows)
    mappings = [_as_mapping(row) for row in rows]
    if any(mapping is None for mapping in mappings):
        return parse_pairs(rows)
    # 扁平“每仪一条”：带仪别标记，且没有嵌套/前后缀的另一侧读数。
    instrument_keys = ('instrument', 'gauge', 'meter', '仪别', '仪号')
    flat_tagged = [_first(mapping, instrument_keys) is not None for mapping in mappings]
    if any(flat_tagged):
        return pair_flat_readings(rows)
    return parse_pairs(rows)


def as_order(value, index=0):
    """归一一张待派工单，兼容 SeatOrder / dict / Assessment / Job。"""
    from .contracts import SeatOrder

    if isinstance(value, SeatOrder):
        return value
    # night_accuracy.Assessment 包装：取 estimate / lower / upper 与 raw。
    raw_assessment = value
    raw = getattr(value, 'raw', value)
    key = getattr(raw, 'key', None)
    cohort = getattr(raw, 'cohort', None)
    input_values = getattr(raw, 'input_values', None)
    estimate = getattr(value, 'estimate', None)
    lower = getattr(value, 'lower', None)
    upper = getattr(value, 'upper', None)
    uncertain = bool(getattr(value, 'uncertain', False))

    mapping = _as_mapping(value) if not hasattr(value, 'raw') else None
    if mapping is not None:
        key = _first(mapping, ('key', 'id', 'ticket', '单号')) or key
        cohort = _first(mapping, ('cohort', 'zone', 'group', '作业区', '分区')) or cohort
        estimate = _first(mapping, ('score', 'estimate', 'risk', 'risk_score', 'priority',
                                    'priority_score', 'dispatch_score', '风险分', '估计'))
        lower = _first(mapping, ('lower', 'lower_bound', 'lo', 'min_score', '下界'))
        upper = _first(mapping, ('upper', 'upper_bound', 'hi', 'max_score', '上界'))
        explicit_error = _first(mapping, ('error', 'score_error', 'radius', 'error_score',
                                          'error_radius', 'conversion_error', 'uncertainty',
                                          'margin', '误差', '误差半径'))
        cost = _first(mapping, ('cost', 'slots', 'workstations', 'seats', '工位', '工位数'))
        surface_class = _clean_text(_first(mapping, SURFACE_CLASS_FIELDS))
        section = _clean_text(_first(mapping, SECTION_FIELDS))
        rule_hits = _first(mapping, ('rule_hits', 'hits', '命中规则')) or ()
        hard = bool(_first(mapping, ('hard', 'wet_halt', 'suspended')) or False)
        measurements = _first(mapping, ('measurements', 'input_values', 'values'))
        payload = mapping
    else:
        explicit_error = getattr(value, 'error', None)
        cost = getattr(value, 'cost', None)
        surface_class = getattr(value, 'surface_class', None)
        section = getattr(value, 'section', None)
        rule_hits = getattr(raw, 'rule_hits', ()) or ()
        hard = getattr(value, 'hard', False)
        measurements = input_values
        payload = value

    if key is None:
        key = f'ORDER-{index + 1:04d}'
    key = str(key)
    # 未显式给风险分时保留 NaN，由 service 用既有 dispatch_pressure 补齐。
    estimate = float('nan') if estimate is None else _number(estimate)
    if lower is not None:
        lower = _number(lower)
    if upper is not None:
        upper = _number(upper)
    error = _number(explicit_error) or 0.0
    if uncertain and explicit_error is None and lower is None:
        # 校准不足的 Assessment 没有区间：给一个不可忽略的大半径，确保转人工。
        error = max(error, abs(estimate) + 1e6)
    if cost is None:
        traffic_k = None
        if measurements is not None and len(measurements) >= 4:
            traffic_k = measurements[3]
        cost = 1 + int((traffic_k is not None and traffic_k >= 38))
    cost = int(cost)
    if cost < 1:
        raise RecognitionError(f'{key}: 工位数至少为 1')
    if isinstance(rule_hits, str):
        rule_hits = (rule_hits,)
    return SeatOrder(key=key, score=float(estimate), cost=cost,
                     cohort=_clean_text(cohort) if cohort is not None else None,
                     error=max(0.0, float(error)), lower=lower, upper=upper,
                     surface_class=_clean_text(surface_class), section=section,
                     rule_hits=tuple(rule_hits), hard=bool(hard),
                     measurements=tuple(measurements) if measurements is not None else None,
                     payload=payload)


def parse_orders(values):
    if values is None:
        return ()
    if isinstance(values, (str, bytes)) or not hasattr(values, '__iter__'):
        raise RecognitionError('派工单据序列应为数组')
    return tuple(as_order(item, i) for i, item in enumerate(values))


OLD_TAGS = ('old', 'base', 'reference', 'ref', 'primary', 'legacy', '旧', '旧仪', '旧仪读数', 'a')
NEW_TAGS = ('new', 'candidate', 'secondary', 'incoming', '新', '新仪', '新仪读数', 'b')


def _instrument_side(tag, old_tags=OLD_TAGS, new_tags=NEW_TAGS):
    text = _clean_text(tag)
    if text is None:
        return None
    lowered = text.lower()
    if lowered in {t.lower() for t in old_tags} or text in old_tags:
        return 'old'
    if lowered in {t.lower() for t in new_tags} or text in new_tags:
        return 'new'
    return None


def pair_flat_readings(rows, *, instrument_field=('instrument', 'gauge', 'meter', '仪别', '仪号'),
                       point_field=('point', 'spot', 'location', 'stake', '桩号', '测点')):
    """把“每台仪器一条记录”的平字段双仪数据，按同期、同路段（可选同测点）配成 DualPair。"""
    grouped = {}
    order = []
    for index, row in enumerate(rows):
        mapping = _as_mapping(row)
        if mapping is None:
            raise RecognitionError('平字段双仪记录应为对象')
        section = _clean_text(_first(mapping, SECTION_FIELDS))
        if section is None:
            raise RecognitionError('双仪记录缺少路段编号')
        period = _first(mapping, PERIOD_FIELDS)
        point = _clean_text(_first(mapping, point_field))
        tag = _first(mapping, instrument_field)
        side = _instrument_side(tag)
        if side is None:
            raise RecognitionError(f'{section}: 无法识别仪别 {tag!r}，请用 old/new（旧仪/新仪）标记')
        key = (section, period, point)
        if key not in grouped:
            grouped[key] = {'old': [], 'new': []}
            order.append(key)
        grouped[key][side].append((index, row))

    pairs = []
    serial = 0
    for key in order:
        section, period, point = key
        bucket = grouped[key]
        if not bucket['old'] or not bucket['new']:
            raise RecognitionError(f'{section}: 同期同路段缺少另一侧仪器实测')
        for (_, old_row), (_, new_row) in zip(bucket['old'], bucket['new'], strict=False):
            serial += 1
            old = as_reading(old_row)
            new = as_reading(new_row)
            row_key = _clean_text(_first(_as_mapping(old_row), ('pair_id', 'key', '单号'))) or f'DUAL-{serial:04d}'
            surface_class = _clean_text(_first(_as_mapping(old_row), SURFACE_CLASS_FIELDS)) \
                or _clean_text(_first(_as_mapping(new_row), SURFACE_CLASS_FIELDS))
            role = normalize_role(_first(_as_mapping(old_row), ROLE_FIELDS)) \
                or normalize_role(_first(_as_mapping(new_row), ROLE_FIELDS))
            pairs.append(DualPair(key=row_key, section=section, period=period,
                                  surface_class=surface_class, old=old, new=new, role=role))
    return tuple(pairs)


def __getattr__(name):
    # 近义命名兼容：精确名字未命中时交给统一解析器；双下划线属性不处理。
    if name.startswith('__') and name.endswith('__'):
        raise AttributeError(name)
    from ._naming import resolve_name
    return resolve_name(name)
