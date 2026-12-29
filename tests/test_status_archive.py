"""status_archive.py: verbatim split, undated sections stay, idempotent re-run. Offline only."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import status_archive

SAMPLE = ('# 示例项目\n\n'
          '## 2026-10-24 最新\n\n内容 A\n\n'
          '## 当前结果：未写日期\n\n内容 U\n\n'
          '## 2026-10-23 次新\n\n内容 B\n\n'
          '## 2026-09-30 九月\n\n内容 C\n\n'
          '## 2026-10-01 十月初\n\n内容 D\n')


class StatusArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-status-archive-')
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name) / 'p'; self.project.mkdir()
        (self.project / 'STATUS.md').write_text(SAMPLE, encoding='utf-8')
        self.backup = Path(self.temp.name) / 'backup'

    def run_once(self, keep=2):
        result = status_archive.plan(self.project, keep)
        self.assertEqual(result['lost'], [])
        status_archive.apply(result, self.backup)
        return result

    def test_relative_links_follow_the_month_file_exactly_once(self):
        source = '# P\n\n## 2026-11-04 更新\n\n## 2026-11-02 旧\n\n'
        literal = '`[例](work/a)` [本页](#part) [网址](https://host/) [本机](D:/f) [根](/path)\n~~~\n[例](work/a)\n~~~\n'
        (self.project / 'STATUS.md').write_text(source + '[报告](work/a.md#end) ![图](../p.png)\n' + literal, encoding='utf8')
        for _ in range(2):
            result = self.run_once(keep=1)
            self.assertIn('[报告](../work/a.md#end) ![图](../../p.png)\n' + literal, result['archives']['2026-11'])

    def test_rebase_keeps_code_and_understands_links_with_parentheses(self):
        text = '[报告](work/a(b).md) [图](<work/图 (2).png>) [web](<https://host/>)\n'
        code = '~~~\n## 2026-10-01 样例\n[a](./a)\n~~~\n'
        self.assertEqual(status_archive.archive_links(text + code),
                         '[报告](../work/a(b).md) [图](<../work/图 (2).png>) [web](<https://host/>)\n' + code)
        self.assertEqual(status_archive.split_sections(text + code), (text + code, []))

    def test_dry_run_writes_nothing(self):
        status_archive.plan(self.project, 2)
        self.assertEqual((self.project / 'STATUS.md').read_text(encoding='utf-8'), SAMPLE)
        self.assertFalse((self.project / 'status').exists())

    def test_split_keeps_recent_and_undated_verbatim(self):
        result = self.run_once()
        status = (self.project / 'STATUS.md').read_text(encoding='utf-8')
        self.assertIn('内容 A', status); self.assertIn('内容 B', status); self.assertIn('内容 U', status)
        self.assertNotIn('内容 C', status.split('## 归档索引')[0])
        self.assertEqual(result['summary']['undated_kept'], ['当前结果：未写日期'])
        october = (self.project / 'status' / '2026-10.md').read_text(encoding='utf-8')
        september = (self.project / 'status' / '2026-09.md').read_text(encoding='utf-8')
        self.assertIn('## 2026-10-01 十月初\n\n内容 D\n', october)
        self.assertIn('## 2026-09-30 九月\n\n内容 C\n', september)
        self.assertIn('[2026-09](status/2026-09.md)', status)
        self.assertEqual((self.backup / 'STATUS.md').read_text(encoding='utf-8'), SAMPLE)

    def test_rerun_is_idempotent_and_merges_new_entries(self):
        self.run_once()
        first = {p.name: p.read_text(encoding='utf-8') for p in (self.project / 'status').iterdir()}
        self.run_once()
        second = {p.name: p.read_text(encoding='utf-8') for p in (self.project / 'status').iterdir()}
        self.assertEqual(first, second)
        status = (self.project / 'STATUS.md').read_text(encoding='utf-8')
        self.assertEqual(status.count('## 归档索引'), 1)
        # A new top entry pushes one more section into the archive without duplicating others.
        (self.project / 'STATUS.md').write_text('# 示例项目\n\n## 2026-10-25 更新\n\n内容 E\n\n'
                                                + status.split('\n', 2)[2], encoding='utf-8')
        result = self.run_once()
        october = (self.project / 'status' / '2026-10.md').read_text(encoding='utf-8')
        self.assertEqual(october.count('内容 D'), 1)
        # The undated section now falls in the archive range, so archiving stops there:
        # B stays in STATUS.md rather than being moved past an undated heading.
        self.assertEqual(result['summary']['stopped_at_undated'], '当前结果：未写日期')
        self.assertNotIn('内容 B', october)
        self.assertIn('内容 B', (self.project / 'STATUS.md').read_text(encoding='utf-8'))

    def test_undated_heading_in_archive_range_stops_archiving(self):
        (self.project / 'STATUS.md').write_text(
            '# P\n\n## 2026-10-24 新\n\nA\n\n## 2026-10-20 旧\n\nB\n\n## 当前阶段\n\nB 的小节\n\n'
            '## 2026-09-01 更旧\n\nC\n', encoding='utf-8')
        result = status_archive.plan(self.project, 1)
        self.assertEqual(result['lost'], [])
        self.assertEqual(result['summary']['stopped_at_undated'], '当前阶段')
        self.assertEqual(result['summary']['moved'], {'2026-10': ['2026-10-20 旧']})
        self.assertIn('## 2026-09-01 更旧', result['new_status'])

    def test_rerun_merges_into_existing_month_newest_first(self):
        status = self.project / 'STATUS.md'
        status.write_text('# P\n\n## 2026-10-20 b\n\nB\n\n## 2026-10-10 c\n\nC\n', encoding='utf-8')
        self.run_once(keep=1)
        text = status.read_text(encoding='utf-8')
        status.write_text(text.replace('# P\n\n', '# P\n\n## 2026-10-25 a\n\nA\n\n', 1), encoding='utf-8')
        result = self.run_once(keep=1)
        october = (self.project / 'status' / '2026-10.md').read_text(encoding='utf-8')
        self.assertEqual((october.count('\nB\n'), october.count('\nC\n')), (1, 1))
        self.assertLess(october.index('2026-10-20'), october.index('2026-10-10'))
        self.assertEqual(result['summary']['kept'], ['2026-10-25 a'])

    def test_apply_requires_backup_dir(self):
        with self.assertRaises(SystemExit):
            status_archive.main([str(self.project), '--apply'])


if __name__ == '__main__':
    unittest.main()
