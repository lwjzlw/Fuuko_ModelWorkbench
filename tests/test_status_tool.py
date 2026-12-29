"""status_tool.py: single status card, verbatim folding, entries, log archive and work-item index. Offline."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import status_archive
import status_tool

SAMPLE = ('# 示例\n\n<!-- b2:start -->\n## 当前状态：第二批\n更新：2026-11-01T22:00+08:00。\n\n新卡正文\n'
          '<!-- b2:end -->\n\n<!-- b1:start -->\n更新：2026-11-01T20:00+08:00。\n\n## 当前状态：第一批\n\n旧卡正文\n'
          '<!-- b1:end -->\n\n## 2026-11-01 条目甲\n\n甲\n\n## 当前状态\n\n更新：2026-10-30T17:00+08:00；更旧\n\n'
          '## 2026-10-29 条目乙\n\n乙\n')


class StatusToolTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='mw-status-tool-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = self.root / 'p'; self.project.mkdir()
        (self.project / 'STATUS.md').write_text(SAMPLE, encoding='utf-8')
        self.backup = self.root / 'backup'

    def status(self):
        return (self.project / 'STATUS.md').read_text(encoding='utf-8')

    def run_tool(self, *args):
        return status_tool.main([*args])

    def test_check_reports_extra_cards_and_markers(self):
        report = status_tool.check(self.project)
        self.assertEqual(len(report['cards']), 3)
        self.assertFalse(report['ok'])

    def test_normalize_folds_cards_verbatim_and_unblocks_archive(self):
        self.run_tool('normalize', str(self.project), '--apply', '--backup-dir', str(self.backup))
        text = self.status()
        self.assertEqual((self.backup / 'STATUS.md').read_text(encoding='utf-8'), SAMPLE)
        self.assertNotIn('<!--', text)
        self.assertEqual(status_tool.check(self.project)['cards'], ['当前状态：第二批'])
        self.assertIn('## 2026-11-01 状态快照：第一批\n\n更新：2026-11-01T20:00+08:00。', text)
        self.assertIn('## 2026-10-30 状态快照：（无标题）', text)
        for line in ('新卡正文', '旧卡正文', '甲', '乙', '更新：2026-10-30T17:00+08:00；更旧'):
            self.assertEqual(text.count('\n' + line + '\n'), 1, line)
        result = status_archive.plan(self.project, 1)
        self.assertIsNone(result['summary']['stopped_at_undated'])
        self.assertEqual(result['lost'], [])

    def test_card_replace_and_entry_insert(self):
        self.run_tool('normalize', str(self.project), '--apply', '--backup-dir', str(self.backup))
        card = self.root / 'card.md'; card.write_text('阶段：测试\n下一步：无\n', encoding='utf-8')
        self.run_tool('card', str(self.project), '--file', str(card), '--title', '新版', '--apply', '--backup-dir', str(self.backup))
        entry = self.root / 'entry.md'; entry.write_text('## 2026-11-02 新条目\n\n内容\n', encoding='utf-8')
        self.run_tool('entry', str(self.project), '--file', str(entry), '--work-item', 'MW-WI-007',
                      '--apply', '--backup-dir', str(self.backup))
        sections = status_archive.split_sections(self.status())[1]
        self.assertEqual(status_archive.heading(sections[0]), '当前状态：新版')
        self.assertIn('阶段：测试', sections[0])
        self.assertEqual(status_archive.heading(sections[1]), '2026-11-02 新条目')
        self.assertIn('工作项：MW-WI-007', sections[1])
        self.assertNotIn('新卡正文', self.status())
        with self.assertRaises(SystemExit):
            bad = self.root / 'bad.md'; bad.write_text('## 无日期\n', encoding='utf-8')
            self.run_tool('entry', str(self.project), '--file', str(bad))

    def test_card_refuses_when_cards_are_ambiguous(self):
        card = self.root / 'card.md'; card.write_text('x\n', encoding='utf-8')
        with self.assertRaises(SystemExit):
            self.run_tool('card', str(self.project), '--file', str(card))
        self.assertEqual(self.status(), SAMPLE)

    def test_card_fold_old_keeps_replaced_card_as_snapshot(self):
        self.run_tool('normalize', str(self.project), '--apply', '--backup-dir', str(self.backup))
        card = self.root / 'card.md'; card.write_text('## 当前状态\n\n更新：2026-11-02。\n\n新内容\n', encoding='utf-8')
        self.run_tool('card', str(self.project), '--file', str(card), '--fold-old', '--apply', '--backup-dir', str(self.backup))
        sections = status_archive.split_sections(self.status())[1]
        self.assertEqual(status_archive.heading(sections[0]), '当前状态')
        self.assertEqual(status_archive.heading(sections[1]), '2026-11-01 状态快照：第二批')
        self.assertIn('新卡正文', sections[1])
        self.assertTrue(status_tool.check(self.project)['ok'] or status_tool.check(self.project)['cards'] == ['当前状态'])

    def test_dry_run_writes_nothing(self):
        self.run_tool('normalize', str(self.project))
        self.assertEqual(self.status(), SAMPLE)
        self.assertFalse(self.backup.exists())

    def test_archive_log_keeps_newest_bottom_entries(self):
        records = self.project / 'agent_records'; records.mkdir()
        log = records / '工作日志_X.md'
        log.write_text('# X 日志\n\n## 2026-10-01 一\n\n1\n\n## 2026-10-15 二\n\n2\n\n## 2026-11-01 三\n\n3\n', encoding='utf-8')
        self.run_tool('archive-log', str(log), '--keep', '2', '--apply', '--backup-dir', str(self.backup))
        text = log.read_text(encoding='utf-8')
        self.assertNotIn('## 2026-10-01 一', text)
        self.assertIn('## 2026-10-15 二', text)
        self.assertIn('archive/工作日志_X-YYYY-MM.md', text)
        archived = (records / 'archive' / '工作日志_X-2026-10.md').read_text(encoding='utf-8')
        self.assertIn('## 2026-10-01 一\n\n1\n', archived)
        # Re-running merges without duplicating.
        self.run_tool('archive-log', str(log), '--keep', '2', '--apply', '--backup-dir', str(self.backup))
        self.assertEqual((records / 'archive' / '工作日志_X-2026-10.md').read_text(encoding='utf-8').count('## 2026-10-01 一'), 1)

    def test_dated_h3_logs_are_indexed_but_not_rewritten(self):
        records = self.project / 'agent_records'
        records.mkdir()
        log = records / '工作日志_X.md'
        content = '# 日志\n## 2026-11-01 初稿\n[证据](../docs/report.md)\n### 小节\n### 2026-11-02 修改\n'
        log.write_text(content, encoding='utf8')
        index, _ = status_tool.build_index(self.project)
        self.assertIn('2026-11-02 修改 · [agent_records/', index)
        self.assertNotIn('小节 ·', index)
        result = status_tool.archive_log(log, 0)
        self.assertEqual(result['lost'], [])
        self.assertIn('[证据](../../docs/report.md)', next(iter(result['archives'].values())))
        self.assertEqual(log.read_text(encoding='utf8'), content)

    def test_legacy_note_and_fenced_dated_examples(self):
        records = self.project / 'agent_records'
        records.mkdir()
        log = records / '工作日志_X.md'
        log.write_text('> 较早条目按月原文归档在 archive/工作日志_X-YYYY-MM.md（status_tool.py archive-log 生成）。\n\n'
                       '## 2026-11-01 初稿\n~~~\n### 2026-11-02 示例\n工作项：MW-WI-999\n~~~\n', encoding='utf8')
        index, _ = status_tool.build_index(self.project)
        self.assertNotIn('示例 ·', index)
        self.assertNotIn('MW-WI-999', index)
        self.assertEqual(status_tool.archive_log(log, 0)['new'].count('archive/工作日志_X-YYYY-MM.md'), 1)

    def test_index_uses_classification_and_tags(self):
        self.run_tool('normalize', str(self.project), '--apply', '--backup-dir', str(self.backup))
        entry = self.root / 'entry.md'; entry.write_text('## 2026-11-02 带标签\n\n工作项：MW-WI-002\n', encoding='utf-8')
        self.run_tool('entry', str(self.project), '--file', str(entry), '--apply', '--backup-dir', str(self.backup))
        (self.project / 'status').mkdir()
        (self.project / 'status' / 'work_items.json').write_text(json.dumps({
            'work_items': [{'id': 'MW-WI-001', 'title': '甲项', 'progress': '进展一句'}, {'id': 'MW-WI-002', 'title': '乙项'}],
            'entries': [{'source': 'status', 'heading': '2026-11-01 条目甲', 'work_items': ['MW-WI-001']}]},
            ensure_ascii=False), encoding='utf-8')
        self.run_tool('index', str(self.project), '--apply')
        index = (self.project / 'status' / 'INDEX.md').read_text(encoding='utf-8')
        self.assertIn('## MW-WI-001 甲项\n\n进展一句', index)
        self.assertIn('★ 2026-11-01 条目甲 · [STATUS.md](../STATUS.md)', index)
        self.assertIn('★ 2026-11-02 带标签', index)
        self.assertIn('## 未归类', index)
        self.assertIn('2026-10-29 条目乙', index)


if __name__ == '__main__':
    unittest.main()
