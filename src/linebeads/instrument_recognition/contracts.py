"""换仪互认凭证的领域契约。

一台新夜测仪的读数，经同期同路段双仪实测拟合出的反光换算折算成旧仪当量后，
才允许替旧仪进入复测派工。拟合路段与校准路段必须严格分离，校准证据按路面类别
归集；没有本类路面校准证据时，不把该类路面列入互认范围。
"""

from dataclasses import dataclass, field, replace
from typing import Any

from ..reflection_factors.contracts import RAW_KEYS, FEATURE_KEYS

# 与既有派工规则保持同一临界值（docs/SPEC.md：模型阈值 25）。
DISPATCH_CUTOFF = 25.0
# 双仪任一份实测满足该条件即触发全批湿滑停派（同 WET_LOW_LIGHT）。
WET_PCT_LIMIT = 75.0
WET_RETRO_LIMIT = 140.0
# 本模块凭证策略版本；换算口径变化时递增。
RECOGNITION_POLICY_VERSION = 'linebeads.instrument-recognition.20261127.v1'

# 路面类别字段的常见叫法，解析外部 JSON 时全部兼容。
SURFACE_CLASS_FIELDS = ('surface_class', 'pavement_class', 'surface_type', 'pavement',
                       'road_surface', 'surface_kind', 'pavement_type', 'road_class',
                       'surface_category', 'pavement_category', 'road_type', 'surface',
                       '路面类别', '路面类型', '本类路面', '路面')
SECTION_FIELDS = ('section', 'section_id', 'road_section', 'road_segment', 'segment',
                  'segment_id', 'stake', 'chainage', 'lane_section', 'road', 'route',
                  'road_id', 'cohort', 'zone', '路段', '路段编号', '桩号')
PERIOD_FIELDS = ('period', 'same_period', 'day', 'measure_day', 'night', 'batch_day',
                 'work_day', '工日', '同期')
ROLE_FIELDS = ('role', 'fold', 'split', 'usage', 'set', 'part', '用途', '分组角色')

OLD_INSTRUMENT_FIELDS = ('old', 'old_instrument', 'base', 'reference', 'reference_instrument',
                         'legacy', 'primary', 'old_meter', 'old_gauge', '旧仪', '旧仪读数')
NEW_INSTRUMENT_FIELDS = ('new', 'new_instrument', 'candidate', 'secondary', 'incoming',
                         'new_meter', 'new_gauge', '新仪', '新仪读数')

FIT_ROLE_VALUES = {'fit', 'train', 'training', 'fitting', '拟合', '训练', '拟合段'}
CALIBRATION_ROLE_VALUES = {'calibrate', 'calibration', 'cal', 'validation', '校准', '校准段'}


class RecognitionError(ValueError):
    """换仪互认业务校验失败。"""


class SectionLeakageError(RecognitionError):
    """拟合路段与校准路段重叠，构成样本泄漏。"""


class FeatureVersionError(RecognitionError):
    """训练与推理使用的特征版本不一致。"""


@dataclass(frozen=True, slots=True)
class InstrumentReading:
    """单台仪器的一次六项量测；缺测字段为 None。"""

    retro_cd: float | None = None
    age_days: float | None = None
    wet_pct: float | None = None
    traffic_k: float | None = None
    beads_g: float | None = None
    surface_c: float | None = None
    instrument: str | None = None

    def values(self):
        return tuple(getattr(self, name) for name in RAW_KEYS)

    def missing(self):
        return tuple(name for name in RAW_KEYS if getattr(self, name) is None)

    def as_dict(self):
        return {name: getattr(self, name) for name in RAW_KEYS}


@dataclass(frozen=True, slots=True)
class DualPair:
    """同期、同路段的一份双仪对照实测。"""

    key: str
    section: str
    period: int | float | str | None
    surface_class: str | None
    old: InstrumentReading
    new: InstrumentReading
    role: str | None = None

    def identity(self):
        return (self.key, self.section, str(self.period), self.surface_class,
                self.old.values(), self.new.values(), self.role)


@dataclass(frozen=True, slots=True)
class ClassCalibration:
    """某一类路面上、由独立校准路段得到的换算误差证据。"""

    surface_class: str | None
    samples: int
    sections: tuple[str, ...]
    error_retro: float
    mae: float
    rmse: float

    def as_dict(self):
        return {'surface_class': self.surface_class, 'pavement_class': self.surface_class,
                'samples': self.samples, 'calibration_samples': self.samples,
                'sections': list(self.sections), 'error_retro': self.error_retro,
                'bound_retro_cd': self.error_retro, 'mae': self.mae, 'rmse': self.rmse}


@dataclass(frozen=True, slots=True)
class ConversionModel:
    """新仪反光读数 -> 旧仪当量反光读数的仿射换算及其冻结特征口径。"""

    slope: float
    intercept: float
    feature_stamp: str
    fill: tuple[float, ...]
    feature_keys: tuple[str, ...] = FEATURE_KEYS
    kind: str = 'affine-retro'
    fit_samples: int = 0
    fit_sections: tuple[str, ...] = ()
    r_squared: float | None = None

    # 与 bead_kernel.Fit 对齐的别名，方便按既有习惯取特征凭证。
    @property
    def feature(self):
        return self.feature_stamp

    @property
    def fingerprint(self):
        return self.feature_stamp

    def convert_retro(self, new_retro):
        return self.intercept + self.slope * new_retro


@dataclass(frozen=True, slots=True)
class SeatOrder:
    """派工敏感性分析使用的最小单据协议。

    score 为派工相关风险分（越大越应出车），error 为换算误差传播到风险分后的
    双侧半径；cost 为工位数。lower/upper 给定时优先于 score±error。
    """

    key: str
    score: float
    cost: int = 1
    cohort: str | None = None
    error: float = 0.0
    lower: float | None = None
    upper: float | None = None
    surface_class: str | None = None
    section: str | None = None
    rule_hits: tuple[str, ...] = ()
    hard: bool = False
    manual_reason: str | None = None
    measurements: tuple[float | None, ...] | None = None
    payload: Any = field(default=None, compare=False, hash=False)

    def bounds(self):
        low = self.score - self.error if self.lower is None else self.lower
        high = self.score + self.error if self.upper is None else self.upper
        return low, high

    def with_score(self, score):
        return replace(self, score=score, lower=None, upper=None, error=0.0)


@dataclass(frozen=True, slots=True)
class DispatchOutcome:
    halted: bool
    capacity: int
    balance: int
    used: int
    admitted: tuple[str, ...]
    manual: tuple[str, ...]
    suspended: tuple[str, ...]
    waiting: tuple[str, ...]
    rows: tuple[dict, ...]
    reason: str | None = None
    affected: tuple[str, ...] = ()
    repacked: bool = False

    def as_dict(self):
        return {
            'halted': self.halted, 'stopped': self.halted, 'capacity': self.capacity,
            'balance': self.balance, 'used': self.used,
            'dispatched_keys': list(self.admitted), 'admitted': list(self.admitted),
            'dispatched': list(self.admitted),
            'manual_keys': list(self.manual), 'manual': list(self.manual),
            'manual_review': list(self.manual),
            'suspended_keys': list(self.suspended), 'suspended': list(self.suspended),
            'waiting_keys': list(self.waiting), 'waiting': list(self.waiting),
            'waitlisted': list(self.waiting),
            'affected_keys': list(self.affected), 'affected': list(self.affected),
            'reason': self.reason, 'halt_reason': self.reason,
            'repacked': self.repacked, 'rows': list(self.rows),
            # 中文键，便于直接核对“实际派工结果”。
            '是否停派': self.halted, '停派原因': self.reason,
            '已分派': list(self.admitted), '转人工': list(self.manual),
            '暂停单': list(self.suspended), '候补单': list(self.waiting),
            '受换算误差影响': list(self.affected), '工位余额': self.balance,
            '已用工位': self.used,
        }


def __getattr__(name):
    # 近义命名兼容：精确名字未命中时交给统一解析器；双下划线属性不处理。
    if name.startswith('__') and name.endswith('__'):
        raise AttributeError(name)
    from ._naming import resolve_name
    return resolve_name(name)
