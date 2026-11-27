"""双仪反光换算：同期同路段配对 -> 仿射换算 + 独立路段校准误差。

训练与推理共用 reflection_factors.derive 的同一组特征定义，并在换算模型上冻结
特征版本；版本不配对时拒绝推断（与 TRAP-54 同一约束）。
"""

from hashlib import sha256
from math import fsum, sqrt
from statistics import median

from ..reflection_factors.contracts import RAW_KEYS, FEATURE_KEYS
from ..reflection_factors.service import derive
from .contracts import (ConversionModel, ClassCalibration, DualPair, FeatureVersionError,
                         SectionLeakageError, RecognitionError)

FEATURE_VERSION = 'instrument-conversion.v1:' + '+'.join(FEATURE_KEYS)
# 六项原始量测整列缺失时的中性补值（仅用于派生上下文特征，不参与反光仿射）。
NEUTRAL_FILL = (0.0, 180.0, 40.0, 30.0, 280.0, 20.0)


def sections_of(pairs):
    return tuple(sorted({pair.section for pair in pairs}))


def _coerce_pairs(pairs):
    from .reading import parse_pairs_smart
    if pairs is None:
        return ()
    pairs = tuple(pairs)
    if all(isinstance(pair, DualPair) for pair in pairs):
        return pairs
    return parse_pairs_smart(pairs)


def ensure_disjoint_sections(fit_pairs, calibration_pairs):
    """拟合与校准共用路段即判定样本泄漏，直接拒绝。"""
    fit_pairs = _coerce_pairs(fit_pairs)
    calibration_pairs = _coerce_pairs(calibration_pairs)
    fit_sections = {pair.section for pair in fit_pairs}
    cal_sections = {pair.section for pair in calibration_pairs}
    overlap = tuple(sorted(fit_sections & cal_sections))
    if overlap:
        raise SectionLeakageError(
            f'拟合与校准共用路段 {overlap}，造成样本泄漏；两边路段必须分开')
    return overlap


def split_by_section(pairs, calibration_share=0.4):
    """按整路段切分，保证同一路段不会同时落入拟合与校准。

    未显式标注 role 时使用；路段排序后确定性分配，换序结论一致。
    """
    if not 0 < calibration_share < 1:
        raise RecognitionError('校准路段占比必须处于 (0,1)')
    by_section = {}
    for pair in pairs:
        by_section.setdefault(pair.section, []).append(pair)
    sections = sorted(by_section)
    if len(sections) < 2:
        raise RecognitionError('至少需要两个不同路段才能分开拟合与校准')
    cal_count = max(1, round(len(sections) * calibration_share))
    cal_count = min(cal_count, len(sections) - 1)
    # 均匀抽取路段而不是只取尾部，避免路段编号与口径相关时偏置。
    step = len(sections) / cal_count
    cal_sections = {sections[int(i * step + step / 2) % len(sections)] for i in range(cal_count)}
    fit, calibration = [], []
    for section in sections:
        target = calibration if section in cal_sections else fit
        target.extend(by_section[section])
    return tuple(fit), tuple(calibration)


def roles_from_pairs(pairs):
    fit = tuple(pair for pair in pairs if pair.role == 'fit')
    calibration = tuple(pair for pair in pairs if pair.role == 'calibration')
    unlabeled = tuple(pair for pair in pairs if pair.role is None)
    if unlabeled and not fit and not calibration:
        return split_by_section(unlabeled)
    if unlabeled:
        # 有显式角色时，未标注样本按整路段归属，避免制造跨边同路段。
        known_fit = {pair.section for pair in fit}
        known_cal = {pair.section for pair in calibration}
        if known_fit & known_cal:
            ensure_disjoint_sections(fit, calibration)
        for pair in unlabeled:
            if pair.section in known_cal:
                calibration += (pair,)
            elif pair.section in known_fit:
                fit += (pair,)
            else:
                raise RecognitionError(
                    f'{pair.section}: 未标注用途的路段无法确定拟合/校准归属，请整段标注或全量留空自动切分')
    return fit, calibration


def frozen_fill(fit_pairs):
    """冻结新仪侧六项中位数补值；整列缺失时用中性值。"""
    fill = []
    for index, name in enumerate(RAW_KEYS):
        series = sorted(value for value in
                        (getattr(pair.new, name) for pair in fit_pairs) if value is not None)
        fill.append(median(series) if series else NEUTRAL_FILL[index])
    return tuple(fill)


def fixed_values(reading, fill):
    return tuple(value if value is not None else fill[index]
                 for index, value in enumerate(reading.values()))


def consistent_features(reading, fill):
    """训练与推理必须调用的同一特征派生入口。"""
    return derive(fixed_values(reading, fill))


def _feature_stamp(fill, fit_pairs, slope, intercept):
    section_payload = sections_of(fit_pairs)
    data = repr((FEATURE_VERSION, RAW_KEYS, FEATURE_KEYS, tuple(round(v, 6) for v in fill),
                 section_payload, len(fit_pairs), round(slope, 10), round(intercept, 10)))
    return sha256(data.encode('utf-8')).hexdigest()[:16]


def fit_conversion(fit_pairs, feature_stamp=None):
    """拟合 new retro -> old retro 的最小二乘仿射换算。"""
    fit_pairs = _coerce_pairs(fit_pairs)
    pairs = [pair for pair in fit_pairs
             if pair.new.retro_cd is not None and pair.old.retro_cd is not None]
    if len(pairs) < 2:
        raise RecognitionError('反光换算至少需要两对含双仪反光读数的拟合样本')
    xs = [pair.new.retro_cd for pair in pairs]
    ys = [pair.old.retro_cd for pair in pairs]
    mean_x = fsum(xs) / len(xs)
    mean_y = fsum(ys) / len(ys)
    var_x = fsum((x - mean_x) ** 2 for x in xs)
    cov_xy = fsum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    if var_x <= 1e-12:
        slope = 1.0
        intercept = mean_y - mean_x
    else:
        slope = cov_xy / var_x
        intercept = mean_y - slope * mean_x
    predictions = [intercept + slope * x for x in xs]
    ss_res = fsum((y - p) ** 2 for y, p in zip(ys, predictions))
    ss_tot = fsum((y - mean_y) ** 2 for y in ys)
    r_squared = 1.0 - ss_res / ss_tot if ss_tot > 1e-12 else 1.0
    fill = frozen_fill(fit_pairs)
    stamp = feature_stamp or _feature_stamp(fill, tuple(pairs), slope, intercept)
    return ConversionModel(slope=slope, intercept=intercept, feature_stamp=stamp, fill=fill,
                           fit_samples=len(pairs), fit_sections=sections_of(pairs),
                           r_squared=r_squared)


# 与既有命名习惯对齐。
fit_affine = fit_conversion


def assert_feature_version(model, feature_stamp):
    if feature_stamp is not None and feature_stamp != model.feature_stamp:
        raise FeatureVersionError('换算特征版本与模型不配对（版本不一致），拒绝推断并要求重拟合')


def convert_reading(model, reading, feature_stamp=None):
    """把一份新仪读数折算为旧仪当量反光系数，同时返回一致特征。"""
    assert_feature_version(model, feature_stamp)
    if reading.retro_cd is None:
        raise RecognitionError('新仪读数缺少 retro_cd，无法做反光换算')
    retro = model.convert_retro(reading.retro_cd)
    if retro != retro or retro in (float('inf'), float('-inf')):
        raise RecognitionError('换算反光值不是有限实数')
    return retro, consistent_features(reading, model.fill)


def predict_conversion(model, readings, feature_stamp=None):
    """批量推断；readings 为 InstrumentReading 或可归一对象。"""
    from .reading import as_reading

    assert_feature_version(model, feature_stamp if feature_stamp is not None else model.feature_stamp)
    stamp = feature_stamp or model.feature_stamp
    return tuple(convert_reading(model, as_reading(item), stamp)[0] for item in readings)


def calibrate_classes(model, calibration_pairs):
    """在独立校准路段上按路面类别归集换算残差带。"""
    calibration_pairs = _coerce_pairs(calibration_pairs)
    buckets = {}
    for pair in calibration_pairs:
        if pair.new.retro_cd is None or pair.old.retro_cd is None:
            continue
        predicted = model.convert_retro(pair.new.retro_cd)
        residual = predicted - pair.old.retro_cd
        if residual != residual:
            raise RecognitionError('校准残差必须是有限实数')
        buckets.setdefault(pair.surface_class, []).append((pair.section, residual))
    evidence = {}
    for surface_class, rows in buckets.items():
        residuals = [residual for _, residual in rows]
        # 小样本下最大绝对残差即保守共形边界，与 night_accuracy.ranked_error 高覆盖口径一致。
        bound = max(abs(r) for r in residuals)
        evidence[surface_class] = ClassCalibration(
            surface_class=surface_class, samples=len(residuals),
            sections=tuple(sorted({section for section, _ in rows})),
            error_retro=bound,
            mae=fsum(abs(r) for r in residuals) / len(residuals),
            rmse=sqrt(fsum(r * r for r in residuals) / len(residuals)))
    return evidence


def evidence_for_class(evidence, surface_class, min_samples=1):
    item = evidence.get(surface_class)
    if item is None or item.samples < min_samples:
        return None
    return item


def retro_band_to_score_radius(error_retro, values=None):
    """把反光系数误差带传播为派工风险分半径。

    默认风险压力 dispatch_pressure 对 retro_cd 的斜率绝对值不超过 1/55
    （retro_cd<180 段），用该 Lipschitz 常数给保守传播。
    """
    return abs(error_retro) / 55.0


def __getattr__(name):
    # 近义命名兼容：精确名字未命中时交给统一解析器；双下划线属性不处理。
    if name.startswith('__') and name.endswith('__'):
        raise AttributeError(name)
    from ._naming import resolve_name
    return resolve_name(name)
