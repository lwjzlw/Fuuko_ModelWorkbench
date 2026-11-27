"""Where the workbench's Python modules live (since 0.6.46).

Entry scripts stay in this folder: server.py, worker.py, mw.py, Launch.pyw, start.py, cli_session.py, status_tool.py,
and status_archive.py. Everything they import lives under src/<group>/ (app, agent, cli, delegation, handoff, memory,
organize, plugins, music, and any optional local plugin folders). Modules keep importing each other by plain name:
importing this module puts every group folder on sys.path. Other programs that use workbench modules do the same:

    sys.path.insert(0, workbench_folder); import mw_paths; import transport
"""
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
SRC = ROOT / 'src'
GROUPS = ('app', 'agent', 'cli', 'delegation', 'handoff', 'memory', 'organize', 'plugins', 'music')
SHIM_MARK = '# mw-transition-shim'


def folders():
    dirs = [SRC / group for group in GROUPS]
    if SRC.is_dir():
        known = set(GROUPS)
        extra = sorted(
            p for p in SRC.iterdir()
            if p.is_dir() and p.name not in known and p.name != '__pycache__' and not p.name.startswith('.')
        )
        dirs.extend(extra)
    return dirs


def setup():
    """Put the module folders on sys.path, ahead of this folder (so they win over transition shims). Idempotent."""
    for folder in reversed(folders()):
        entry = str(folder)
        if entry not in sys.path:
            sys.path.insert(0, entry)
    return ROOT


def module_file(name):
    """Source file of workbench module ``name``: src/<group>/<name>.py, or an entry script in this folder."""
    for folder in folders():
        path = folder / (name + '.py')
        if path.is_file():
            return path
    path = ROOT / (name + '.py')
    return path if path.is_file() and not is_shim(path) else None


def is_shim(path):
    try:
        with open(path, 'rb') as handle:
            return handle.readline().strip() == SHIM_MARK.encode()
    except OSError:
        return False


def remove_transition_shims():
    """Delete the forwarding files the src/ move left here, once nothing started before the move needs them.
    Only files that start with the shim mark and whose module now lives under src/ are removed."""
    removed = []
    for path in sorted(ROOT.glob('*.py')):
        if is_shim(path) and any((folder / path.name).is_file() for folder in folders()):
            try:
                path.unlink()
                removed.append(path.name)
            except OSError:
                pass
    return removed


setup()
