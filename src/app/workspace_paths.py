"""Workspace locations and a narrow exception for registered legacy projects.

These checks protect file-tool paths, not arbitrary shell code or filesystem
races. Commands still execute with the current Windows user's permissions.
"""
from __future__ import annotations

import os
from pathlib import Path
import stat

_REPARSE = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)


def _absolute(path):
    return Path(os.path.abspath(path))


def _within(path, root):
    return path == root or root in path.parents


def _ordinary_chain(root, target, *, allow_missing=False):
    """Do not resolve links before inspecting their lexical path components."""
    if not _within(target, root):
        return False
    parts = [root]
    current = root
    for part in target.relative_to(root).parts:
        current = current / part
        parts.append(current)
    for index, path in enumerate(parts):
        try:
            info = path.lstat()
        except FileNotFoundError:
            return allow_missing and index > 0
        except OSError:
            return False
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & _REPARSE:
            return False
        if index < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
            return False
        if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
            return False                     # no hard-link aliases into private data
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            return False
    return True


def default_workspace_path(data_dir):
    """Return the new-project location without creating or moving anything."""
    data = _absolute(data_dir).resolve()
    return data.parent / (data.name + '-workspaces') / '日常对话'


def registered_data_workspace(data_dir, workspace, project):
    """Recognize only the current registered data/projects/<one child> root."""
    if not isinstance(project, dict) or not isinstance(project.get('path'), str):
        return None
    data, selected, registered = map(_absolute, (data_dir, workspace, project['path']))
    if selected != registered or selected.parent != data / 'projects':
        return None
    try:
        if selected.resolve() != selected or not selected.is_dir():
            return None
        if not _ordinary_chain(data, selected):
            return None
    except (OSError, RuntimeError):
        return None
    return selected


def managed_workspace_allows(data_dir, workspace, candidate):
    """Recheck the approved root and every existing child on each file access."""
    if workspace is None:
        return False
    if '..' in Path(candidate).parts:
        return False
    data, root, target = map(_absolute, (data_dir, workspace, candidate))
    if root.parent != data / 'projects' or not _within(target, root):
        return False
    try:
        if not _ordinary_chain(data, root) or not root.is_dir():
            return False
        if not _ordinary_chain(root, target, allow_missing=True):
            return False
        return root.resolve() == root and target.resolve() == target
    except (OSError, RuntimeError):
        return False
