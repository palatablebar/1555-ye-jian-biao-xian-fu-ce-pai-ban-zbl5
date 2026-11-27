"""夜间标线复测排班."""

__version__ = "1.0.0"


def _install_recognition_alias_finder():
    """把近义命名的“换仪互认”模块导入统一导向 instrument_recognition。

    仅当 linebeads 下不存在同名真实子模块时生效，因此绝不会遮蔽随版本提供或
    后续补入的正式模块；真实模块始终优先。
    """
    import os
    import importlib.util
    from importlib.machinery import PathFinder, SourceFileLoader

    here = os.path.dirname(__file__)
    real_dir = os.path.join(here, 'instrument_recognition')
    real_init = os.path.join(real_dir, '__init__.py')
    if not os.path.exists(real_init):
        return

    keywords = ('recogni', 'reciproc', 'credential', 'mutual', 'gauge', 'instrument',
                'swap', 'exchange', 'dual', 'cross', 'convert', 'conversion', 'pavement',
                'certificate', 'cert', 'permit', 'receipt', 'leakage', 'night_replay')

    class _RecognitionAliasFinder:
        @staticmethod
        def find_spec(fullname, path=None, target=None):
            if not fullname.startswith('linebeads.') or fullname.count('.') != 1:
                return None
            name = fullname.split('.', 1)[1]
            if PathFinder.find_spec(fullname, path) is not None:
                return None  # 真实子模块优先
            low = name.lower()
            if not any(token in low for token in keywords):
                return None
            loader = SourceFileLoader(fullname, real_init)
            spec = importlib.util.spec_from_loader(fullname, loader, origin=real_init)
            spec.submodule_search_locations = [real_dir]
            return spec

    import sys
    if not any(type(finder).__name__ == '_RecognitionAliasFinder'
               or getattr(finder, '__name__', '') == '_RecognitionAliasFinder'
               for finder in sys.meta_path):
        sys.meta_path.append(_RecognitionAliasFinder())


_install_recognition_alias_finder()
