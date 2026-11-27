"""T1: tool-surface snapshot. Any change to the tool definitions sent to models fails here.

Tool definitions sit in the cached request prefix, so an unnoticed edit (wording,
key order, a tool added mid-roadmap) silently costs a full prefix recompute on every
provider. This test renders the exact wire ``tools`` array for every mode x chat
binding x protocol and compares per-tool hashes with tests/tool_surface_snapshot.json.

Intentional change: review the reported diff, then regenerate with
    python -B tests/test_tool_surface_snapshot.py --update
Synthetic data only; temporary folders live in the system temp directory.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import providers  # noqa: E402
import transport  # noqa: E402
import work_plugins  # noqa: E402
import worker  # noqa: E402
from native_tools import NativeTools  # noqa: E402
from store import Store  # noqa: E402

SNAPSHOT = Path(__file__).with_name('tool_surface_snapshot.json')
PROTOCOLS = sorted(providers.PROTOCOLS)
MODES = ('chat', 'read', 'full')


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode('utf-8')).hexdigest()[:16]


def _wire_tools(protocol, schemas):
    """The ``tools`` array exactly as AgentSession puts it into the request body."""
    item = providers.normalize({'id': 'snapshot', 'protocol': protocol, 'base_url': 'https://example.invalid',
                                'model': 'exact', 'auth': {'mode': 'none'}})
    with patch.object(providers, 'get_provider', return_value=item):
        session = transport.AgentSession('snapshot', 'exact', [{'role': 'user', 'content': 'x'}], tools=schemas)
    _, payload = session._payload(session.history)
    return payload.get('tools', [])


def _wire_name(row):
    return row.get('name') or row.get('function', {}).get('name')


def _surface(protocol, schemas):
    tools = _wire_tools(protocol, schemas)
    rendered = json.dumps(tools, ensure_ascii=False)
    return {'tools': [[_wire_name(row), _digest(row), len(json.dumps(row, ensure_ascii=False))] for row in tools],
            'count': len(tools), 'chars': len(rendered), 'sha256': _digest(tools)}


def build_surfaces():
    """Deterministic surfaces: every plugin enabled, Git present, DeepSeek service unconfigured."""
    surfaces = {}
    with tempfile.TemporaryDirectory(prefix='mw-tool-surface-') as temp, \
            patch.object(work_plugins.shutil, 'which', return_value='git'):
        root = Path(temp)
        data, project = root / 'data', root / 'project'
        project.mkdir()
        store = Store(data)
        registered = store.add_project('Synthetic tool surface', project)
        chat_id = store.create_chat(registered['id'], 'fixture', 'model')['id']
        for mode in MODES:
            for bound in (False, True):
                native = NativeTools({'mode': mode, 'workspace': str(project), 'data_dir': str(data),
                                      'run_id': 'tool-surface', 'project_id': registered['id'],
                                      'provider': 'fixture', 'model': 'model', 'messages': [],
                                      'chat_id': chat_id if bound else ''})
                try:
                    # Interactive runs append ask_user/report_progress after the native list (worker._run).
                    schemas = list(native.schemas) + [worker.ASK_SCHEMA, worker.PROGRESS_SCHEMA]
                    if mode == 'full' and bound:
                        from delegation import SCHEMAS as DELEGATION_SCHEMAS
                        schemas += DELEGATION_SCHEMAS
                finally:
                    native.close()
                for protocol in PROTOCOLS:
                    key = mode + ('+chat' if bound else '') + '/' + protocol
                    surfaces[key] = _surface(protocol, schemas)
    # Plugin definitions that the fixture cannot enable (service-gated) are still pinned here.
    plugins = {}
    for definition in work_plugins.CATALOG:
        module = __import__(definition['module'])
        for spec in module.SPECS[definition['id']]:
            plugins[definition['id'] + '/' + spec['name']] = _digest(spec)
    return {'version': 1, 'surfaces': surfaces, 'plugin_specs': plugins}


def describe_diff(old, new):
    lines = []
    for key in sorted(set(old.get('surfaces', {})) | set(new['surfaces'])):
        before, after = old.get('surfaces', {}).get(key), new['surfaces'].get(key)
        if before == after:
            continue
        if before is None or after is None:
            lines.append(key + ': ' + ('新增' if before is None else '消失'))
            continue
        old_tools = {name: digest for name, digest, _ in before['tools']}
        new_tools = {name: digest for name, digest, _ in after['tools']}
        added = sorted(set(new_tools) - set(old_tools))
        removed = sorted(set(old_tools) - set(new_tools))
        changed = sorted(n for n in set(old_tools) & set(new_tools) if old_tools[n] != new_tools[n])
        reordered = not (added or removed) and [r[0] for r in before['tools']] != [r[0] for r in after['tools']]
        lines.append(key + ': 新增 ' + str(added) + ' 删除 ' + str(removed) + ' 改动 ' + str(changed)
                     + (' 顺序变化' if reordered else '') + ' 字符 ' + str(before['chars']) + '→' + str(after['chars']))
    for key in sorted(set(old.get('plugin_specs', {})) | set(new['plugin_specs'])):
        if old.get('plugin_specs', {}).get(key) != new['plugin_specs'].get(key):
            lines.append('插件定义 ' + key + ' 变化')
    return lines


class ToolSurfaceSnapshotTests(unittest.TestCase):
    def test_surface_is_deterministic(self):
        self.assertEqual(build_surfaces(), build_surfaces())

    def test_surface_matches_snapshot(self):
        self.assertTrue(SNAPSHOT.is_file(), '缺少快照，运行 python -B tests/test_tool_surface_snapshot.py --update')
        old = json.loads(SNAPSHOT.read_text(encoding='utf-8'))
        new = build_surfaces()
        diff = describe_diff(old, new)
        self.assertEqual(diff, [], '工具定义变化会使所有供应方的前缀缓存失效。确认是有意改动后运行 '
                         'python -B tests/test_tool_surface_snapshot.py --update 并在 STATUS 记一笔：\n' + '\n'.join(diff))

    def test_wire_names_unique_per_surface(self):
        for key, surface in build_surfaces()['surfaces'].items():
            names = [row[0] for row in surface['tools']]
            self.assertEqual(len(names), len(set(names)), key)


if __name__ == '__main__':
    if sys.argv[1:] == ['--update']:
        current = build_surfaces()
        previous = json.loads(SNAPSHOT.read_text(encoding='utf-8')) if SNAPSHOT.is_file() else {}
        for line in describe_diff(previous, current) or ['无变化']:
            print(line)
        SNAPSHOT.write_text(json.dumps(current, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
        print('已写入', SNAPSHOT)
    else:
        unittest.main()
