from argparse import ArgumentParser
from functools import lru_cache
import json
from pathlib import Path
import re

from flask import Flask, jsonify, render_template, request
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge, UnsupportedMediaType

from .pipeline import DISPLAY, MODULES, execute, open_fixture, preview
from .instrument_recognition import (issue_recognition, get_credential, list_credentials,
                                     reset_credentials, RecognitionError)
from .instrument_recognition.service import _PAIR_KEYS, _FIT_KEYS, _CAL_KEYS, _ORDER_KEYS

app = Flask(__name__, static_folder='web/static', template_folder='web/templates')
app.config['MAX_CONTENT_LENGTH'] = 1_500_000
app.json.sort_keys = False

_RUN_EXTRA_KEYS = ({'dual_readings', 'recognition', 'recognition_orders', 'batch_ref',
                    'ledger_scope', 'instruments', 'instrument_pairs', 'gauge_pairs',
                    'credentials'}
                   | set(_PAIR_KEYS) | set(_FIT_KEYS) | set(_CAL_KEYS) | set(_ORDER_KEYS))


def validate_parameters(capacity, strategy):
    if type(capacity) is not int or not 1 <= capacity <= 60:
        raise ValueError('额度应是 1 到 60 的整数')
    if not isinstance(strategy, str) or strategy not in {'balanced', 'focus'}:
        raise ValueError('策略应是 balanced 或 focus')
    return capacity, strategy


@lru_cache(maxsize=8)
def sample(capacity=12, strategy='balanced'):
    return preview(capacity, strategy)


@app.get('/')
def home():
    return render_template('desk.html', modules=MODULES, display=DISPLAY)


@app.get('/health')
def health():
    return {'status': 'ok', 'service': 'linebeads'}


@app.get('/api/linebeads/overview')
def overview():
    return jsonify(sample())


@app.post('/api/linebeads/run')
def run_case():
    try:
        posted = request.get_json()
        if not isinstance(posted, dict) or posted.keys() - ({'capacity', 'strategy', 'records', 'as_of'} | _RUN_EXTRA_KEYS):
            raise ValueError('请求字段无效')
        mode = posted.get('strategy', 'balanced')
        capacity, strategy = validate_parameters(posted.get('capacity', 12), mode)
        recognition = _recognition_from_posted(posted, capacity, strategy)
        if 'records' not in posted:
            if 'as_of' in posted:
                raise ValueError('导入截止日需要同时提交 records')
            if recognition is not None:
                return jsonify(issue_recognition(recognition).to_dict())
            return jsonify(sample(capacity, strategy))
        as_of = posted.get('as_of', 96)
        if type(as_of) is not int or not 91 <= as_of <= 3650:
            raise ValueError('截止日须在第 91 日后')
        return jsonify(execute(posted['records'], capacity, strategy, as_of=as_of,
                               recognition=recognition))
    except (BadRequest, UnsupportedMediaType):
        return jsonify(code='INVALID_JSON', message='请提交 JSON 对象'), 400
    except ValueError as issue:
        return jsonify(code='INVALID_BATCH', message=str(issue)), 422


def _recognition_from_posted(posted, capacity, strategy):
    """从 /run 请求中抽取换仪互认参数；没有双仪数据时返回 None。"""
    if isinstance(posted.get('recognition'), dict):
        payload = dict(posted['recognition'])
    else:
        recognition_keys = ({'dual_readings', 'instruments', 'instrument_pairs', 'gauge_pairs'}
                            | set(_PAIR_KEYS) | set(_FIT_KEYS) | set(_CAL_KEYS))
        if not (posted.keys() & recognition_keys):
            return None
        # 整份请求都可作为识别载荷：build_recognition 自行抽取 pairs/orders。
        payload = {key: value for key, value in posted.items()
                   if key not in ('records', 'as_of')}
        if 'pairs' not in payload:
            for alias in ('dual_readings', 'instrument_pairs', 'gauge_pairs', 'dual'):
                if alias in payload:
                    payload['pairs'] = payload[alias]
                    break
    payload.setdefault('capacity', capacity)
    payload.setdefault('strategy', strategy)
    if posted.get('recognition_orders') is not None and 'orders' not in payload:
        payload['orders'] = posted['recognition_orders']
    return payload


@app.post('/api/linebeads/credentials')
@app.post('/api/linebeads/instrument-recognition')
@app.post('/api/linebeads/recognition')
@app.post('/api/linebeads/mutual-recognition')
def issue_credential_route():
    try:
        posted = request.get_json(silent=True)
        if posted is None:
            posted = {}
        if isinstance(posted, list):
            posted = {'pairs': posted}
        if not isinstance(posted, dict):
            raise RecognitionError('换仪互认请求应为 JSON 对象或双仪实测数组')
        credential = issue_recognition(posted)
        return jsonify(credential.to_dict())
    except (BadRequest, UnsupportedMediaType):
        return jsonify(code='INVALID_JSON', message='请提交 JSON 对象'), 400
    except ValueError as issue:
        return jsonify(code='INVALID_BATCH', error_code=type(issue).__name__,
                       message=str(issue)), 422


@app.get('/api/linebeads/credentials')
def list_credential_route():
    items = [credential.to_dict() for credential in list_credentials()]
    return jsonify(credentials=items, count=len(items))


@app.get('/api/linebeads/credentials/<stamp>')
@app.get('/api/linebeads/credential/<stamp>')
@app.get('/api/linebeads/recognition/<stamp>')
def get_credential_route(stamp):
    credential = get_credential(stamp)
    if credential is None:
        return jsonify(code='CREDENTIAL_NOT_FOUND', message='未找到该换仪互认凭证'), 404
    return jsonify(credential.to_dict())


@app.post('/api/linebeads/credentials/reset')
def reset_credential_route():
    reset_credentials()
    return jsonify(reset=True)


@app.get('/api/linebeads/recognition-sample')
def recognition_sample_route():
    from pathlib import Path
    sample_path = Path(__file__).resolve().parents[2] / 'sample_data' / 'instrument_recognition_sample.json'
    return app.response_class(sample_path.read_text(encoding='utf-8'),
                              mimetype='application/json')


@app.get('/api/linebeads/stages/<stage>')
def stage_detail(stage):
    mapping = {slug: index for index, (slug, _) in enumerate(MODULES)}
    if stage not in mapping:
        return jsonify(code='UNKNOWN_STAGE', message='未找到业务环节'), 404
    try:
        raw = request.args.get('capacity', '12')
        if not re.fullmatch(r'[0-9]{1,2}', raw):
            raise ValueError('额度应是 1 到 60 的整数')
        capacity, strategy = validate_parameters(int(raw), request.args.get('strategy', 'balanced'))
    except ValueError as issue:
        return jsonify(code='INVALID_BATCH', message=str(issue)), 422
    result = sample(capacity, strategy)
    return jsonify(run_id=result['run_id'], **result['sections'][mapping[stage]])


@app.errorhandler(RequestEntityTooLarge)
def rejected_size(_issue):
    return jsonify(code='PAYLOAD_TOO_LARGE', message='单据批次超过 1.5 MB'), 413


def main():
    parser = ArgumentParser(description=DISPLAY['title'])
    commands = parser.add_subparsers(dest='command', required=True)
    runner = commands.add_parser('evaluate', help='复算一个班次，并输出处置单与审计证据')
    runner.add_argument('--capacity', type=int, default=12)
    runner.add_argument('--strategy', choices=('balanced', 'focus'), default='balanced')
    runner.add_argument('--input', type=Path)
    runner.add_argument('--output', type=Path)
    server = commands.add_parser('serve', help='打开本地工作台')
    server.add_argument('--port', type=int, default=8000)
    args = parser.parse_args()
    if args.command == 'serve':
        from waitress import serve
        sample()
        serve(app, host='0.0.0.0', port=args.port, threads=4)
        return
    try:
        capacity, strategy = validate_parameters(args.capacity, args.strategy)
        if args.input:
            raw_document = json.loads(args.input.read_text(encoding='utf-8'))
            if not isinstance(raw_document, dict):
                raise ValueError('输入文件应为 JSON 对象')
            if not isinstance(raw_document.get('records'), list) and (
                    raw_document.get('pairs') is not None or raw_document.get('dual_readings') is not None
                    or raw_document.get('fit_pairs') is not None or raw_document.get('recognition') is not None):
                payload = raw_document.get('recognition') if isinstance(raw_document.get('recognition'), dict) else raw_document
                payload.setdefault('capacity', capacity)
                payload.setdefault('strategy', strategy)
                result = issue_recognition(payload).to_dict()
            else:
                custom = open_fixture(args.input)
                result = execute(custom['records'], capacity, strategy,
                                as_of=custom.get('as_of', 96),
                                recognition=_recognition_from_posted(custom, capacity, strategy))
        else:
            result = sample(capacity, strategy)
    except (ValueError, OSError) as issue:
        parser.error(str(issue))
    output = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    if args.output:
        args.output.write_text(output, encoding='utf-8')
    else:
        print(output, end='')


if __name__ == '__main__':
    main()
