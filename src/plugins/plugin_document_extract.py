"""Compatibility executable for the shared isolated document parser."""
if __name__ == '__main__':  # run by path: the other module folders (see mw_paths.py) become importable
    import sys as _sys, pathlib as _pathlib; _sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
    import mw_paths  # noqa: E402,F401
from pathlib import Path
import io
import json
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import mw_paths  # noqa: E402,F401
from ai_platform_bridge import load_platform
load_platform()
from ai_platform.tools import document_extract as _impl
if __name__ == '__main__':
    from ai_platform.tools import documents as _documents
    raw = sys.stdin.buffer.read(16385)
    if len(raw) > 16384:raise ValueError('解析参数过大。')
    request = json.loads(raw.decode('utf-8'))
    request['dependency_sources'] = _documents._dependency_sources()
    sys.stdin = io.TextIOWrapper(io.BytesIO(json.dumps(request,ensure_ascii=False).encode('utf-8')),encoding='utf-8')
    vendor = Path(_impl.__file__).resolve().parents[3]/'vendor'/'documents'
    sys.argv = [str(Path(_impl.__file__)), str(vendor)]
    exec(compile(_documents._parser_source(),_impl.__file__,'exec'),{'__name__':'__main__'})
else:
    sys.modules[__name__] = _impl
