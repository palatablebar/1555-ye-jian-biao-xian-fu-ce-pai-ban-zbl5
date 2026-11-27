"""换仪互认凭证的业务规则核对。

覆盖：一致特征、路段防泄漏、按路面类别校准、误差敏感转人工与重排、
双仪湿滑停派、同批幂等签发，以及凭证回查互认范围与实际派工结果。
"""

import pytest

from linebeads.instrument_recognition import (
    issue_recognition, build_recognition, CredentialLedger, reset_credentials,
    get_credential, list_credentials, ensure_disjoint_sections, split_by_section,
    fit_conversion, predict_conversion, parse_pairs,
    SectionLeakageError, FEATURE_VERSION, pair_flat_readings,
)


def reading(retro=220, wet=20, **over):
    base = {'retro_cd': retro, 'wet_pct': wet, 'age_days': 120, 'traffic_k': 20,
            'beads_g': 300, 'surface_c': 20}
    base.update(over)
    return base


def dual(key, section, cls, old_retro, new_retro, role, *, wet_side=None):
    old_wet = 82 if wet_side == 'old' else 18
    new_wet = 82 if wet_side == 'new' else 22
    return {'key': key, 'section': section, 'surface_class': cls, 'role': role,
            'old': reading(old_retro, old_wet), 'new': reading(new_retro, new_wet)}


def linear_pairs(classes=('asphalt',), wet_side=None):
    pairs = []
    serial = 0
    fit_sections = ['F1', 'F2', 'F3']
    cal_sections = ['C1', 'C2']
    for cls_index, cls in enumerate(classes):
        for sec in fit_sections:
            for nr in (180, 220, 260, 300):
                serial += 1
                pairs.append(dual(f'F-{serial}', f'{cls}-{sec}', cls, 1.1 * nr - 10, nr, 'fit'))
        for sec in cal_sections:
            for nr in (190, 240, 290):
                serial += 1
                noise = 2 if nr == 240 else -2
                pairs.append(dual(f'C-{serial}', f'{cls}-{sec}', cls,
                                  1.1 * nr - 10 + noise, nr, 'calibration',
                                  wet_side=wet_side if sec == 'C1' and nr == 190 else None))
    return pairs


def order(key, score, error=0.0, *, cost=1, cls='asphalt', cohort=None, **kw):
    return {'key': key, 'score': score, 'error': error, 'cost': cost,
            'surface_class': cls, 'cohort': cohort or key[0], **kw}


@pytest.fixture(autouse=True)
def _isolated_global_ledger():
    reset_credentials()
    yield
    reset_credentials()


def issue(pairs, orders, capacity=6, ledger=None, **kw):
    book = ledger if ledger is not None else CredentialLedger()
    return issue_recognition({'pairs': pairs, 'orders': orders, 'capacity': capacity, **kw},
                             ledger=book)


def test_conversion_recovers_exact_affine_line_and_is_deterministic():
    pairs = linear_pairs()
    material = build_recognition({'pairs': pairs})
    conv = material['conversion']
    assert conv['slope'] == pytest.approx(1.1, abs=1e-9)
    assert conv['intercept'] == pytest.approx(-10.0, abs=1e-9)
    assert conv['feature_version'] == FEATURE_VERSION
    # 同批归一化后凭证号稳定。
    again = build_recognition({'pairs': pairs})
    assert again['stamp'] == material['stamp']


def test_training_and_inference_feature_version_must_match():
    from linebeads.instrument_recognition.reading import as_reading

    model = fit_conversion(parse_pairs(linear_pairs())[:12])
    value = predict_conversion(model, [as_reading(reading(240))], model.feature_stamp)
    assert value[0] == pytest.approx(model.intercept + model.slope * 240)
    with pytest.raises(ValueError, match='版本'):
        predict_conversion(model, [as_reading(reading(240))], 'obsolete-feature-version')


def test_fit_and_calibration_sections_must_not_overlap():
    from dataclasses import replace

    parsed = parse_pairs(linear_pairs())
    fit = [p for p in parsed if p.role == 'fit']
    cal = [p for p in parsed if p.role == 'calibration']
    # 正常构造不重叠。
    ensure_disjoint_sections(fit, cal)
    # 把一个校准样本挪到拟合路段即触发泄漏拒绝。
    leaked = (replace(cal[0], section=fit[0].section),)
    with pytest.raises(SectionLeakageError, match='泄漏'):
        ensure_disjoint_sections(fit, leaked)
    with pytest.raises(ValueError, match='路段'):
        issue_recognition({'fit_pairs': [dual('x', 'S1', 'a', 100, 100, 'fit')] * 2,
                           'calibration_pairs': [dual('y', 'S1', 'a', 100, 100, 'calibration')]})


def test_auto_split_keeps_whole_sections_on_one_side():
    from linebeads.instrument_recognition import parse_pairs
    unlabeled = []
    for si, sec in enumerate(['S1', 'S2', 'S3', 'S4']):
        for nr in (200, 250):
            unlabeled.append(dual(f'{sec}-{nr}', sec, 'asphalt', 1.1 * nr, nr, None))
    fit, cal = split_by_section(parse_pairs(unlabeled))
    fit_sections = {p.section for p in fit}
    cal_sections = {p.section for p in cal}
    assert fit_sections and cal_sections
    assert fit_sections.isdisjoint(cal_sections)


def test_missing_pavement_class_calibration_is_not_recognized():
    pairs = linear_pairs(classes=('asphalt',))
    orders = [order('OK-1', 40), order('NO-EVIDENCE', 44, cls='stone-mastic')]
    cred = issue(pairs, orders, capacity=4)
    scope = cred.scope
    assert scope['recognized_classes'] == ['asphalt']
    assert 'stone-mastic' in scope['unrecognized_classes']
    rows = {r['key']: r for r in cred.dispatch['rows']}
    assert rows['NO-EVIDENCE']['state'] == '人工判读'
    assert rows['NO-EVIDENCE']['reason'] == 'NO_PAVEMENT_CALIBRATION'
    # 有证据的一类正常派出。
    assert 'OK-1' in cred.dispatch['admitted']


def test_conversion_error_border_order_goes_manual_and_rest_repacks():
    pairs = linear_pairs()
    # 单个工位：B 的误差上界会反超 A，B 自身能否出车发生翻转 -> B 人工；
    # 撤出 B 后重排，A 派出。
    orders = [order('A', 30, 0), order('B', 28, 5)]
    cred = issue(pairs, orders, capacity=1)
    disp = cred.dispatch
    assert disp['affected'] == ['B']
    rows = {r['key']: r for r in disp['rows']}
    assert rows['B']['state'] == '人工判读' and rows['B']['reason'] == 'CONVERSION_SENSITIVE'
    assert disp['admitted'] == ['A']
    assert disp['balance'] + disp['used'] == 1


def test_incumbent_border_order_removed_frees_seat_for_next_order():
    pairs = linear_pairs()
    orders = [order('A', 30, 8), order('B', 27, 0)]
    cred = issue(pairs, orders, capacity=1)
    disp = cred.dispatch
    assert disp['affected'] == ['A']
    assert 'A' in disp['manual']
    assert disp['admitted'] == ['B']
    assert disp['repacked'] is True


def test_repack_skips_oversized_order_and_fills_remaining_seats():
    pairs = linear_pairs()
    orders = [order('P', 40, cost=1), order('Q-BIG', 39, cost=2), order('R', 38, cost=1)]
    cred = issue(pairs, orders, capacity=2)
    # P 占 1，Q-BIG 需 2 装不进剩余 1，跳过；R 用剩余 1 派满。
    assert cred.dispatch['admitted'] == ['P', 'R']
    assert cred.dispatch['used'] == 2 and cred.dispatch['balance'] == 0


@pytest.mark.parametrize('wet_side', ['old', 'new'])
def test_either_dual_instrument_wet_reading_halts_all_dispatch(wet_side):
    pairs = linear_pairs()
    # 低反光 + 高潮湿才构成 WET_LOW_LIGHT，单独追加一份触发侧的双仪实测。
    pairs.append(dual('WET-1', 'WET-SECTION', 'asphalt', 120, 120, 'calibration',
                      wet_side=wet_side))
    orders = [order('A', 40), order('B', 35)]
    cred = issue(pairs, orders, capacity=4)
    disp = cred.dispatch
    assert disp['halted'] is True and disp['reason'] == 'WET_LOW_LIGHT'
    assert disp['admitted'] == [] and disp['used'] == 0 and disp['balance'] == 4
    assert disp['wet_sources'] and disp['wet_sources'][0]['side'] == wet_side
    assert all(r['state'] != '已分派' for r in disp['rows'])


def test_same_batch_rerun_does_not_create_new_credential():
    reset_credentials()
    from linebeads.instrument_recognition import issue_recognition as issue_global

    payload = {'pairs': linear_pairs(), 'orders': [order('A', 30)], 'capacity': 2}
    first = issue_global(payload)
    second = issue_global(payload)
    assert first.stamp == second.stamp
    assert first.created is True and second.created is False
    assert len(list_credentials()) == 1
    fetched = get_credential(first.stamp)
    assert fetched is not None and fetched.stamp == first.stamp


def test_credential_reports_scope_and_actual_dispatch():
    ledger = CredentialLedger()
    cred = issue(linear_pairs(classes=('asphalt', 'concrete')),
                 [order('A', 40, cls='asphalt'), order('B', 38, cls='concrete')],
                 capacity=2, ledger=ledger)
    body = cred.to_dict()
    assert body['互认范围']['recognized_classes'] == ['asphalt', 'concrete']
    assert body['实际派工结果']['admitted'] == ['A', 'B']
    fetched = ledger.get(cred.stamp)
    assert fetched.to_dict()['scope']['pavement_classes'] == ['asphalt', 'concrete']


def test_flat_instrument_records_pair_by_section_and_period():
    rows = []
    for instrument, retro in (('old', 210), ('new', 220)):
        rows.append({'section': 'K15', 'day': 12, 'surface_class': 'asphalt',
                     'instrument': instrument, 'retro_cd': retro, 'wet_pct': 20,
                     'age_days': 100, 'traffic_k': 20, 'beads_g': 300, 'surface_c': 20})
    paired = pair_flat_readings(rows)
    assert len(paired) == 1
    assert paired[0].section == 'K15' and paired[0].old.retro_cd == 210
    assert paired[0].new.retro_cd == 220


def test_same_batch_stamp_and_result_are_input_order_independent():
    import random

    pairs = linear_pairs()
    orders = [order('A', 30, 0), order('B', 28, 5), order('C', 26, 1)]
    first = build_recognition({'pairs': pairs, 'orders': orders, 'capacity': 2})
    shuffled_pairs = pairs[:]
    random.Random(7).shuffle(shuffled_pairs)
    shuffled_orders = orders[:]
    random.Random(9).shuffle(shuffled_orders)
    second = build_recognition({'pairs': shuffled_pairs, 'orders': shuffled_orders, 'capacity': 2})
    assert first['stamp'] == second['stamp']
    assert first['dispatch']['rows'] == second['dispatch']['rows']
    assert first['dispatch']['admitted'] == second['dispatch']['admitted']


def test_http_credential_lifecycle_and_query():
    from linebeads.entry import app

    client = app.test_client()
    client.post('/api/linebeads/credentials/reset')
    payload = {'pairs': linear_pairs(), 'orders': [order('A', 30), order('B', 28, 5)],
               'capacity': 1}
    first = client.post('/api/linebeads/credentials', json=payload)
    assert first.status_code == 200
    doc = first.get_json()
    stamp = doc['credential_id']
    assert doc['created'] is True and doc['scope']['section_separated'] is True
    replay = client.post('/api/linebeads/credentials', json=payload).get_json()
    assert replay['created'] is False and replay['credential_id'] == stamp
    found = client.get(f'/api/linebeads/credentials/{stamp}')
    assert found.status_code == 200
    assert found.get_json()['dispatch']['affected'] == ['B']
    assert client.get('/api/linebeads/credentials/unknown-id').status_code == 404
    listing = client.get('/api/linebeads/credentials').get_json()
    assert listing['count'] == 1
    client.post('/api/linebeads/credentials/reset')


def test_run_endpoint_accepts_dual_readings_and_returns_credential():
    from linebeads.entry import app
    from linebeads.pipeline import open_fixture

    client = app.test_client()
    fixture = open_fixture()
    response = client.post('/api/linebeads/run', json={
        'records': fixture['records'], 'as_of': fixture['as_of'], 'capacity': 8,
        'recognition': {'pairs': linear_pairs(),
                        'orders': [order('A', 40)], 'capacity': 8}})
    assert response.status_code == 200
    doc = response.get_json()
    assert doc['credential']['credential_id']
    assert doc['recognition']['scope']['recognized_classes'] == ['asphalt']
