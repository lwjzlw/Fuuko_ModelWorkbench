"""T2 tool usage report: synthetic database only; content never copied into the report."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import tool_usage_report  # noqa: E402

CANARY = 'PRIVATE_RESULT_CANARY'


class ToolUsageReportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-tool-usage-')
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / 'synthetic.sqlite3'
        # closing(): sqlite3's own context manager commits but does not close (WinError 32 on cleanup).
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('CREATE TABLE messages (id TEXT PRIMARY KEY, sequence INTEGER, provider TEXT, created_at TEXT)')
            db.execute('CREATE TABLE message_tools (message_id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
            rows = [
                ('a', 1, 'p1', '2026-10-01T00:00:00Z', [
                    {'name': 'read_file', 'arguments': {'path': CANARY}, 'status': 'complete',
                     'result': {'ok': True, 'result': {'content': CANARY * 10}}}]),
                ('b', 2, 'p2', '2026-10-25T00:00:00Z', [
                    {'name': 'read_file', 'arguments': {}, 'status': 'complete', 'result': {'ok': True, 'result': {}}},
                    {'name': 'edit_file', 'arguments': {}, 'status': 'error',
                     'result': {'ok': False, 'error': {'code': 'conflict', 'message': CANARY}}},
                    {'name': 'edit_file', 'arguments': {}, 'status': 'complete',
                     'result': {'ok': False, 'error': {'code': 'Free text ' + CANARY}}}]),
                ('c', 3, 'p2', '2026-10-26T00:00:00Z', 'not json'),
            ]
            for mid, seq, provider, created, payload in rows:
                db.execute('INSERT INTO messages VALUES (?,?,?,?)', (mid, seq, provider, created))
                db.execute('INSERT INTO message_tools VALUES (?,?)',
                           (mid, payload if isinstance(payload, str) else json.dumps(payload)))

    def test_counts_failures_codes_and_no_content(self):
        report = tool_usage_report.collect(self.db)
        tools = {row['tool']: row for row in report['tools']}
        self.assertEqual(report['summary']['calls'], 4)
        self.assertEqual(report['summary']['turns_with_tools'], 2)  # malformed row skipped
        self.assertEqual(tools['read_file']['calls'], 2)
        self.assertEqual(tools['edit_file']['failed'], 2)
        self.assertEqual(tools['edit_file']['error_codes'], {'conflict': 1, 'unknown': 1})
        self.assertEqual(report['tools'][0]['tool'], 'read_file')  # largest result share first
        self.assertNotIn(CANARY, json.dumps(report, ensure_ascii=False))

    def test_absent_pack_never_supplies_names_from_history(self):
        import work_plugins
        catalog = [{'module': 'optional_example', 'id': 'optional'}]
        with patch.object(work_plugins, 'CATALOG', catalog):
            for module in (None, SimpleNamespace(SPECS={}),
                           SimpleNamespace(SPECS={'optional': [{'name':'known_example'}]})):
                with self.subTest(installed=bool(module)), patch.dict(sys.modules, optional_example=module):
                    registry = tool_usage_report._tool_registry()
                    self.assertEqual('known_example' in registry, bool(module and module.SPECS))
                    self.assertEqual(tool_usage_report._identity({'name':CANARY}, registry)[0], 'unknown_tool')
                    self.assertIn('read_file', registry)

    def test_filters(self):
        self.assertEqual(tool_usage_report.collect(self.db, '2026-10-20')['summary']['calls'], 3)
        self.assertEqual(tool_usage_report.collect(self.db, provider='p1')['summary']['calls'], 1)

    def test_database_opened_read_only(self):
        before = self.db.read_bytes()
        tool_usage_report.collect(self.db)
        self.assertEqual(self.db.read_bytes(), before)

    def add_entries(self, entries):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('INSERT INTO messages VALUES (?,?,?,?)', ('wrapped', 4, 'p3', '2026-10-27T00:00:00Z'))
            db.execute('INSERT INTO message_tools VALUES (?,?)', ('wrapped', json.dumps(entries)))

    def test_wrapper_groups_by_logical_tool_and_retains_wire_counts(self):
        self.add_entries([
            {'name': 'toolbox_call', 'arguments': {'tool': 'document_read', 'arguments': {'path': CANARY}},
             'status': 'complete', 'result': {'ok': True, 'result': {
                 'tool': 'document_read', 'pack': 'document', 'result': {'content': CANARY}}}},
            {'name': 'document_read', 'arguments': {'path': CANARY}, 'status': 'complete',
             'result': {'ok': True, 'result': {'content': CANARY}}},
            {'name': 'toolbox_call', 'arguments': {'tool': 'git_status', 'arguments': {}},
             'status': 'error', 'result': {'ok': False, 'error': {'code': 'git_not_repository', 'message': CANARY}}},
        ])
        report = tool_usage_report.collect(self.db, provider='p3')
        tools = {row['tool']: row for row in report['tools']}
        self.assertEqual(report['schema_version'], 2)
        self.assertEqual(report['summary']['distinct_tools'], 2)
        self.assertEqual(tools['document_read']['calls'], 2)
        self.assertEqual(tools['document_read']['failed'], 0)
        self.assertEqual(tools['document_read']['pack'], 'document')
        self.assertEqual(tools['document_read']['wire_tools'], {'toolbox_call': 1, 'document_read': 1})
        self.assertEqual(tools['git_status']['failed'], 1)
        self.assertEqual(tools['git_status']['pack'], 'git')
        self.assertNotIn(CANARY, json.dumps(report))

    def test_legacy_wrapper_mcp_errors_are_counted_without_rewriting_history(self):
        self.add_entries([
            {'name': 'toolbox_call', 'arguments': {'tool': 'plugin_call', 'arguments': {}}, 'status': 'complete',
             'result': {'ok': True, 'result': {'tool': 'plugin_call', 'pack': 'extensions',
                 'result': {'isError': True, 'content': CANARY}}}},
            {'name': 'plugin_call', 'arguments': {}, 'status': 'complete',
             'result': {'ok': True, 'result': {'isError': True, 'content': CANARY}}},
        ])
        before = self.db.read_bytes()
        report = tool_usage_report.collect(self.db, provider='p3')
        row = report['tools'][0]
        self.assertEqual((row['tool'], row['failed'], row['pack']), ('plugin_call', 2, 'extensions'))
        self.assertEqual(row['error_codes'], {'mcp_error': 2})
        self.assertEqual(self.db.read_bytes(), before)
        self.assertNotIn(CANARY, json.dumps(report))

    def test_malformed_names_and_envelopes_never_echo_free_text(self):
        self.add_entries([
            {'name': CANARY, 'status': 'error', 'result': {'ok': False}},
            {'name': CANARY.lower(), 'status': 'error', 'result': {'ok': False}},
            {'name': 'toolbox_call', 'arguments': {'tool': CANARY, 'arguments': {}}, 'result': {'ok': False}},
            {'name': 'toolbox_call', 'arguments': {'tool': ['document_read'], 'arguments': {}}, 'result': {'ok': False}},
            {'name': 'toolbox_call', 'arguments': {'tool': 'document_read', 'arguments': {}, 'extra': True},
             'result': {'ok': False}},
            {'name': 'toolbox_call', 'arguments': {'tool': 'run_command', 'arguments': {}}, 'result': {'ok': False}},
        ])
        report = tool_usage_report.collect(self.db, provider='p3')
        tools = {row['tool']: row for row in report['tools']}
        self.assertEqual(set(tools), {'unknown_tool', 'toolbox_call'})
        self.assertEqual(tools['unknown_tool']['calls'], 2)
        self.assertEqual(tools['toolbox_call']['calls'], 4)
        self.assertNotIn(CANARY.lower(), json.dumps(report).lower())

    def test_arbitrary_nested_source_status_is_not_a_business_failure(self):
        self.add_entries([
            {'name': 'toolbox_call', 'arguments': {'tool': 'document_read', 'arguments': {}}, 'status': 'complete',
             'result': {'ok': True, 'result': {'tool': 'document_read', 'pack': 'document',
                 'result': {'content': {'isError': True, 'exit_code': 9}}}}},
            {'name': 'toolbox_call', 'arguments': {'tool': 'document_read', 'arguments': {}}, 'status': 'complete',
             'result': {'ok': True, 'result': {'tool': 'plugin_call', 'pack': 'extensions',
                 'result': {'isError': True}}}},
        ])
        report = tool_usage_report.collect(self.db, provider='p3')
        self.assertEqual(report['summary']['failed'], 0)


if __name__ == '__main__':
    unittest.main()
