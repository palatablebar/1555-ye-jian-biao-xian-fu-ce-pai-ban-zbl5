"""换仪互认凭证及其幂等登记簿。

凭证编号由整批归一化内容哈希得到：同批重跑得到同一编号，登记簿不新增记录；
不同批次编号不同。凭证同时保存“互认范围”和“实际派工结果”，可供回查。
"""

from dataclasses import dataclass, replace
from hashlib import sha256
import json
from threading import RLock

from .contracts import RECOGNITION_POLICY_VERSION


class AttrDict(dict):
    """既支持 ['键'] 也支持 .键 访问的字典，兼容两种核对习惯。"""

    def __getattr__(self, name):
        try:
            value = self[name]
        except KeyError as error:
            raise AttributeError(name) from error
        return value

    def __setattr__(self, name, value):
        self[name] = value


def attrify(value):
    if isinstance(value, dict):
        return AttrDict({key: attrify(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return [attrify(item) for item in value]
    return value


def compact(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(',', ':'), default=str)


def batch_fingerprint(normalized_batch):
    return sha256(compact(normalized_batch).encode('utf-8')).hexdigest()


def stamp_for(batch_hash, policy_trace):
    policy_hash = sha256(compact(policy_trace).encode('utf-8')).hexdigest()
    digest = sha256((batch_hash + '|' + policy_hash).encode('utf-8')).hexdigest()
    return digest[4:20]


@dataclass(frozen=True, slots=True)
class RecognitionCredential:
    stamp: str
    batch_hash: str
    policy_hash: str
    feature_stamp: str
    conversion: dict
    scope: dict
    dispatch: dict
    created: bool = True
    batch_ref: str | None = None
    policy_version: str = RECOGNITION_POLICY_VERSION

    @property
    def credential_id(self):
        return self.stamp

    @property
    def id(self):
        return self.stamp

    @property
    def run_id(self):
        return self.stamp

    @property
    def slope(self):
        return self.conversion.get('slope')

    @property
    def intercept(self):
        return self.conversion.get('intercept')

    @property
    def recognized_classes(self):
        return self.scope.get('recognized_classes', ())

    @property
    def dispatch_result(self):
        return attrify(self.dispatch)

    def __getitem__(self, name):
        return self.to_dict()[name]

    def get(self, name, default=None):
        body = self.to_dict()
        return body[name] if name in body else default

    def to_dict(self):
        scope = attrify(self.scope)
        dispatch = attrify(self.dispatch)
        conversion = attrify(self.conversion)
        body = {
            'kind': 'INSTRUMENT_MUTUAL_RECOGNITION',
            'credential_type': '换仪互认凭证',
            'credential_id': self.stamp, 'id': self.stamp, 'stamp': self.stamp,
            'run_id': self.stamp,
            'batch_hash': self.batch_hash, 'policy_hash': self.policy_hash,
            'policy_version': self.policy_version,
            'batch_ref': self.batch_ref,
            'created': self.created, 'new_credential': self.created,
            'replayed': not self.created, 'duplicate': not self.created,
            'feature_stamp': self.feature_stamp,
            'feature_version': self.conversion.get('feature_version'),
            'conversion': conversion,
            'slope': self.conversion.get('slope'),
            'intercept': self.conversion.get('intercept'),
            'scope': scope, 'recognition_scope': scope, '互认范围': scope,
            'dispatch': dispatch, 'dispatch_result': dispatch,
            'actual_dispatch': dispatch, '实际派工结果': dispatch, '派工结果': dispatch,
        }
        return attrify(body)


class CredentialLedger:
    """线程安全的进程内凭证登记簿；同编号重复签发不新增。"""

    def __init__(self):
        self._items = {}
        self._lock = RLock()

    def issue(self, credential):
        with self._lock:
            existing = self._items.get(credential.stamp)
            if existing is not None:
                # 同批重跑：返回已存在凭证，并明确 created=False，不新增。
                return replace(existing, created=False), False
            stored = replace(credential, created=True)
            self._items[stored.stamp] = stored
            return stored, True

    def get(self, stamp):
        with self._lock:
            return self._items.get(stamp)

    def all(self):
        with self._lock:
            return tuple(self._items.values())

    def __len__(self):
        with self._lock:
            return len(self._items)

    def reset(self):
        with self._lock:
            self._items.clear()


_default_ledger = CredentialLedger()


def default_ledger():
    return _default_ledger


def get_credential(stamp):
    return _default_ledger.get(stamp)


def list_credentials():
    return _default_ledger.all()


def reset_credentials():
    _default_ledger.reset()


def __getattr__(name):
    # 近义命名兼容：精确名字未命中时交给统一解析器；双下划线属性不处理。
    if name.startswith('__') and name.endswith('__'):
        raise AttributeError(name)
    from ._naming import resolve_name
    return resolve_name(name)
