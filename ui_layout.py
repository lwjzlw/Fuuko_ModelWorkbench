"""User-adjusted layout (sidebar and right dock widths), kept in the data directory.

Like ui_theme: the page origin includes the backend's random port, so browser
localStorage is lost on every restart. The server also serves them as /layout.css
(CSS variables), so the first paint already has the right widths.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

FILE_NAME = 'ui_layout.json'
LIMITS = {'sidebar_width': (200, 520), 'dock_width': (320, 1200)}
DEFAULT = {'sidebar_width': 264, 'dock_width': 420, 'sidebar_collapsed': False, 'sidebar_view': 'projects'}
VIEWS = ('projects', 'recent')


def _normalise(value, previous=None) -> dict:
    if not isinstance(value, dict) or set(value) - set(DEFAULT):
        raise ValueError('布局设置格式无效。')
    result = dict(previous or DEFAULT)
    for key, (low, high) in LIMITS.items():
        if key in value:
            number = value[key]
            if type(number) is not int:
                raise ValueError(key + ' 须为整数像素。')
            result[key] = max(low, min(high, number))
    if 'sidebar_view' in value:
        if value['sidebar_view'] not in VIEWS:
            raise ValueError('sidebar_view 须为 projects 或 recent。')
        result['sidebar_view'] = value['sidebar_view']
    if 'sidebar_collapsed' in value:
        if type(value['sidebar_collapsed']) is not bool:
            raise ValueError('sidebar_collapsed 须为 true 或 false。')
        result['sidebar_collapsed'] = value['sidebar_collapsed']
    return result


def load(data_dir: Path) -> dict:
    """Saved layout; a missing or damaged file falls back to the defaults."""
    try:
        return _normalise(json.loads((Path(data_dir) / FILE_NAME).read_text(encoding='utf-8')))
    except (OSError, ValueError):
        return dict(DEFAULT)


def save(data_dir: Path, value) -> dict:
    """Merge a partial update (e.g. only dock_width) into the saved layout."""
    layout = _normalise(value, load(data_dir))
    target = Path(data_dir) / FILE_NAME
    temporary = target.with_suffix('.tmp')
    temporary.write_text(json.dumps(layout, ensure_ascii=False), encoding='utf-8')
    os.replace(temporary, target)
    return layout


def stylesheet(data_dir: Path) -> str:
    """Served as /layout.css after the other stylesheets (CSP forbids inline <style>)."""
    layout = load(data_dir)
    return ':root{--sidebar-width:%dpx;--dock-width:%dpx;--sidebar-view:%s}\n' % (layout['sidebar_width'], layout['dock_width'], layout['sidebar_view'])
