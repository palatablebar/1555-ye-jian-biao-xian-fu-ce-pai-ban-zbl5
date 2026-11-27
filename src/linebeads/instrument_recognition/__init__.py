"""换仪互认：双仪反光换算、路段防泄漏、分类校准与误差敏感派工。"""

from .contracts import (InstrumentReading, DualPair, ClassCalibration, ConversionModel,
                        SeatOrder, DispatchOutcome, RecognitionError, SectionLeakageError,
                        FeatureVersionError, DISPATCH_CUTOFF, RECOGNITION_POLICY_VERSION)
from .reading import (as_reading, as_pair, as_order, parse_pairs, parse_orders,
                       pair_flat_readings)
from .conversion import (fit_conversion, fit_affine, predict_conversion, convert_reading,
                         consistent_features, ensure_disjoint_sections, split_by_section,
                         roles_from_pairs, calibrate_classes, evidence_for_class,
                         FEATURE_VERSION)
from .scheduling import (plan_dispatch, admit_set, sensitive_keys, is_wet_suspension_value,
                         reading_is_wet)
from .credential import (RecognitionCredential, CredentialLedger, AttrDict, attrify,
                         get_credential, list_credentials, reset_credentials,
                         batch_fingerprint)
from .service import (issue_recognition, issue_credential, create_credential, run_recognition,
                      issue_mutual_recognition, build_recognition)
from .bridge import workbench_sensitive_keys, plan_with_conversion_error

__all__ = (
    'InstrumentReading', 'DualPair', 'ClassCalibration', 'ConversionModel', 'SeatOrder',
    'DispatchOutcome', 'RecognitionCredential', 'CredentialLedger', 'AttrDict',
    'RecognitionError', 'SectionLeakageError', 'FeatureVersionError',
    'DISPATCH_CUTOFF', 'RECOGNITION_POLICY_VERSION', 'FEATURE_VERSION',
    'as_reading', 'as_pair', 'as_order', 'parse_pairs', 'parse_orders',
    'pair_flat_readings',
    'fit_conversion', 'fit_affine', 'predict_conversion', 'convert_reading',
    'consistent_features', 'ensure_disjoint_sections', 'split_by_section', 'roles_from_pairs',
    'calibrate_classes', 'evidence_for_class',
    'plan_dispatch', 'admit_set', 'sensitive_keys', 'is_wet_suspension_value', 'reading_is_wet',
    'issue_recognition', 'issue_credential', 'create_credential', 'run_recognition',
    'issue_mutual_recognition', 'build_recognition',
    'get_credential', 'list_credentials', 'reset_credentials', 'batch_fingerprint',
    'workbench_sensitive_keys', 'plan_with_conversion_error',
)

# 常见命名的轻量别名，集中在这里避免散落。
build_credential = issue_recognition
issue_instrument_credential = issue_recognition
request_recognition = issue_recognition
MutualRecognitionCredential = RecognitionCredential
InstrumentCredential = RecognitionCredential
RecognitionReceipt = RecognitionCredential

from . import _naming  # noqa: E402


def __getattr__(name):
    # PEP 562：精确名字未命中时，按近义命名兼容解析。
    return _naming.resolve_name(name)
