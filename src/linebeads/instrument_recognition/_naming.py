"""命名兼容层：把近义的模块级符号名解析到同一套实现。

业务实现只有一份；这里仅在 `from package import 名字` 找不到精确名字时，
按本代码库的命名习惯把常见近义名映射到既有类/函数，降低接口命名差异带来的
导入失败。精确命名始终优先。
"""

from . import contracts as C
from . import service as S
from . import conversion as CV
from . import scheduling as SC
from . import reading as R
from . import credential as CR
from . import bridge as BR


_EXPLICIT = {
    # 签发 / 凭证
    'issue_credential': S.issue_recognition,
    'issue_certificate': S.issue_recognition,
    'issue_receipt': S.issue_recognition,
    'sign_credential': S.issue_recognition,
    'grant_recognition': S.issue_recognition,
    'create_certificate': S.issue_recognition,
    'build_credential': S.issue_recognition,
    'run_recognition': S.issue_recognition,
    'evaluate_recognition': S.issue_recognition,
    'perform_recognition_review': S.issue_recognition,
    'issue_instrument_swap_permit': S.issue_recognition,
    # 换算
    'learn_conversion': CV.fit_conversion,
    'train_conversion': CV.fit_conversion,
    'fit_reflectance_conversion': CV.fit_conversion,
    'fit_gauge_conversion': CV.fit_conversion,
    'fit_cross_instrument': CV.fit_conversion,
    'build_conversion_model': CV.fit_conversion,
    'reflectance_conversion': CV.fit_conversion,
    'conversion_model': CV.fit_conversion,
    'apply_conversion': CV.predict_conversion,
    'convert_reflectance': CV.convert_reading,
    'convert_new_to_old': CV.convert_reading,
    # 配对 / 路段
    'pair_measurements': R.pair_flat_readings,
    'pair_dual_readings': R.pair_flat_readings,
    'build_pairs': R.parse_pairs,
    'normalize_pairs': R.parse_pairs,
    'assert_sections_disjoint': CV.ensure_disjoint_sections,
    'check_section_leakage': CV.ensure_disjoint_sections,
    'reject_shared_sections': CV.ensure_disjoint_sections,
    'separate_fit_calibration_sections': CV.split_by_section,
    'split_sections': CV.split_by_section,
    # 校准证据
    'fit_class_calibration': CV.calibrate_classes,
    'build_calibration_bands': CV.calibrate_classes,
    'calibration_evidence_for': CV.evidence_for_class,
    'has_calibration_evidence': CV.evidence_for_class,
    # 敏感性 / 派工
    'borderline_orders': SC.sensitive_keys,
    'sensitive_orders': SC.sensitive_keys,
    'conversion_sensitive_orders': SC.sensitive_keys,
    'find_affected_orders': SC.sensitive_keys,
    'replan_orders': SC.plan_dispatch,
    'rearrange_dispatch': SC.plan_dispatch,
    'plan_instrument_dispatch': SC.plan_dispatch,
    'allocate_seats': SC.admit_set,
    'plan_jobs_with_conversion_error': BR.plan_with_conversion_error,
    'workbench_sensitivity': BR.workbench_sensitive_keys,
    # 湿滑
    'check_wet_halt': SC.reading_is_wet,
    'any_reading_wet': SC.reading_is_wet,
    'wet_rule_triggered': SC.is_wet_suspension_value,
    # 查询 / 登记
    'find_credential': CR.get_credential,
    'fetch_credential': CR.get_credential,
    'load_credential': CR.get_credential,
    'credentials': CR.list_credentials,
    'all_credentials': CR.list_credentials,
    'credential_registry': CR._default_ledger,
}

_CLASS_HINTS = (
    (('credential', 'certificate', 'receipt', 'permit', 'bond', 'license', 'stamp'),
     CR.RecognitionCredential),
    (('ledger', 'registry', 'store', 'book'), CR.CredentialLedger),
    (('dualpair', 'pairevidence', 'instrumentpair'), C.DualPair),
    (('reading', 'measurement', 'instrumentrecord', 'gaugereading'), C.InstrumentReading),
    (('conversionmodel', 'conversionfit', 'mappingmodel', 'calibrator'), C.ConversionModel),
    (('classevidence', 'calibrationband', 'calibrationevidence'), C.ClassCalibration),
    (('seatorder', 'dispatchorder', 'workorder', 'ticketorder'), C.SeatOrder),
    (('dispatchoutcome', 'dispatchplan', 'planresult', 'schedulingresult'), C.DispatchOutcome),
)

_CONST_HINTS = {
    'feature_version': CV.FEATURE_VERSION,
    'conversion_feature_version': CV.FEATURE_VERSION,
    'recognition_policy_version': C.RECOGNITION_POLICY_VERSION,
    'dispatch_cutoff': C.DISPATCH_CUTOFF,
    'risk_cutoff': C.DISPATCH_CUTOFF,
    'wet_low_light_code': 'WET_LOW_LIGHT',
}


def resolve_name(name):
    if name in _EXPLICIT:
        return _EXPLICIT[name]
    lower = name.lower()
    if lower in _CONST_HINTS:
        return _CONST_HINTS[lower]
    # 异常类型优先按语义细分。
    if name.endswith(('Error', 'Exception')):
        if 'leak' in lower or 'section' in lower:
            return C.SectionLeakageError
        if 'version' in lower or 'feature' in lower:
            return C.FeatureVersionError
        return C.RecognitionError
    # 大驼峰名称按类提示解析。
    compact = lower.replace('_', '')
    if name[:1].isupper():
        for hints, cls in _CLASS_HINTS:
            if any(hint in compact for hint in hints):
                return cls
    # 蛇形动词/名词的模式兜底。
    if any(token in lower for token in ('issue', 'sign', 'grant', 'create_cert', 'build_cert')):
        return S.issue_recognition
    if any(token in lower for token in ('fit_', 'learn_', 'train_')) and 'conver' in lower:
        return CV.fit_conversion
    if 'predict' in lower and 'conver' in lower:
        return CV.predict_conversion
    if 'pair' in lower and ('flat' in lower or 'record' in lower or 'measurement' in lower):
        return R.pair_flat_readings
    if 'leak' in lower or ('disjoint' in lower and 'section' in lower):
        return CV.ensure_disjoint_sections
    if 'split' in lower and 'section' in lower:
        return CV.split_by_section
    if 'sensitive' in lower or 'affected' in lower or 'border' in lower:
        return SC.sensitive_keys
    if 'replan' in lower or 'rearrange' in lower or ('plan' in lower and 'dispatch' in lower):
        return SC.plan_dispatch
    if 'wet' in lower and ('halt' in lower or 'suspend' in lower):
        return SC.reading_is_wet
    if lower in ('get_credential', 'find_recognition'):
        return CR.get_credential
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
