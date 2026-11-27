"""命名兼容包：实现统一来自 linebeads.instrument_recognition。"""
from linebeads.instrument_recognition import *  # noqa: F401,F403
from linebeads.instrument_recognition import _naming as _compat_naming


def __getattr__(name):
    return _compat_naming.resolve_name(name)
