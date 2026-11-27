"""Office 读写工具包：真实生成/编辑 DOCX、XLSX、PPTX 并回读核对（全部在临时目录）。"""
from __future__ import annotations

import base64
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
sys.path[1:1] = [str(ROOT / 'vendor' / 'office'), str(ROOT / 'vendor')]
import local_settings  # noqa: E402
import plugin_office  # noqa: E402
from native_tools import NativeTools, ToolError  # noqa: E402
from store import Store  # noqa: E402
from unittest.mock import patch  # noqa: E402

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==')


@unittest.skipUnless(plugin_office.available(None), 'vendor/office 未安装')
class OfficeToolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-office-')
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.data, self.project = root / 'data', root / 'project'
        self.project.mkdir()
        services = patch.object(local_settings, 'tool_services_dir', return_value=root / 'services')
        services.start()
        self.addCleanup(services.stop)
        store = Store(self.data)
        self.registered = store.add_project('Synthetic office', self.project)
        (self.project / 'dot.png').write_bytes(PNG)

    def native(self, mode='full'):
        native = NativeTools({'mode': mode, 'workspace': str(self.project), 'data_dir': str(self.data),
                              'run_id': 'office-test', 'project_id': self.registered['id'],
                              'provider': 'fixture', 'model': 'model', 'messages': []})
        self.addCleanup(native.close)
        return native

    def call(self, name, arguments, mode='full'):
        return plugin_office.call(self.native(mode), name, arguments)

    # ------------------------------------------------------------ DOCX
    def test_docx_create_inspect_edit_roundtrip(self):
        created = self.call('office_create', {'path': 'out/report.docx', 'title': '周报', 'blocks': [
            {'type': 'heading', 'text': '周报', 'level': 1},
            {'type': 'paragraph', 'text': '本周 **完成** 了 *三项* 工作。'},
            {'type': 'bullets', 'items': ['甲', '乙']},
            {'type': 'table', 'rows': [['项', '状态'], ['A', '进行中']]},
            {'type': 'image', 'path': 'dot.png', 'width_cm': 2},
        ]})
        target = self.project / 'out' / 'report.docx'
        self.assertTrue(target.is_file())
        self.assertEqual(created['sha256'], hashlib.sha256(target.read_bytes()).hexdigest())
        self.assertIsNone(created['backup'])
        view = self.call('office_inspect', {'path': 'out/report.docx'}, mode='read')
        texts = [row['text'] for row in view['paragraphs']]
        self.assertIn('本周 完成 了 三项 工作。', texts)
        self.assertEqual(view['tables'][0]['rows'][1], ['A', '进行中'])
        edited = self.call('office_edit', {'path': 'out/report.docx', 'expected_sha256': view['file_sha256'],
                                           'operations': [
                                               {'op': 'replace_text', 'find': '进行中', 'replace': '已完成'},
                                               {'op': 'replace_text', 'find': '完成 了', 'replace': '做完了'},
                                               {'op': 'append', 'blocks': [{'type': 'paragraph', 'text': '下周计划'}]}]})
        self.assertTrue(Path(edited['backup']).is_file())
        self.assertEqual(edited['previous_sha256'], view['file_sha256'])
        after = self.call('office_inspect', {'path': 'out/report.docx'})
        texts = [row['text'] for row in after['paragraphs']]
        self.assertIn('下周计划', texts)
        self.assertTrue(any('做完了' in text for text in texts), texts)  # 跨粗体 run 的替换
        self.assertEqual(after['tables'][0]['rows'][1], ['A', '已完成'])

    def test_stale_sha_and_existing_target_are_refused_without_writing(self):
        self.call('office_create', {'path': 'a.docx', 'blocks': [{'type': 'paragraph', 'text': 'x'}]})
        original = (self.project / 'a.docx').read_bytes()
        with self.assertRaises(ToolError):
            self.call('office_edit', {'path': 'a.docx', 'expected_sha256': '0' * 64,
                                      'operations': [{'op': 'append', 'blocks': [{'type': 'paragraph', 'text': 'y'}]}]})
        with self.assertRaises(ToolError):
            self.call('office_create', {'path': 'a.docx', 'blocks': [{'type': 'paragraph', 'text': 'z'}]})
        with self.assertRaises(ToolError):  # 一步失败则整批不写
            self.call('office_edit', {'path': 'a.docx', 'operations': [
                {'op': 'append', 'blocks': [{'type': 'paragraph', 'text': 'y'}]},
                {'op': 'set_paragraph', 'index': 999, 'text': 'bad'}]})
        self.assertEqual((self.project / 'a.docx').read_bytes(), original)
        self.assertEqual([p.name for p in self.project.iterdir() if '.workbench-' in p.name], [])

    def test_docx_insert_delete_and_save_as(self):
        self.call('office_create', {'path': 'b.docx', 'blocks': [
            {'type': 'paragraph', 'text': '一'}, {'type': 'paragraph', 'text': '二'}, {'type': 'paragraph', 'text': '三'}]})
        before = (self.project / 'b.docx').read_bytes()
        result = self.call('office_edit', {'path': 'b.docx', 'save_as': 'c.docx', 'operations': [
            {'op': 'insert_after', 'index': 0, 'blocks': [{'type': 'paragraph', 'text': '一点五'}]},
            {'op': 'insert_after', 'index': -1, 'blocks': [{'type': 'heading', 'text': '开头'}]},
            {'op': 'delete_paragraphs', 'start': 4},
            {'op': 'set_paragraph', 'index': 3, 'text': '贰'}]})
        self.assertIsNone(result['backup'])
        self.assertEqual((self.project / 'b.docx').read_bytes(), before)
        texts = [row['text'] for row in self.call('office_inspect', {'path': 'c.docx'})['paragraphs']]
        self.assertEqual(texts, ['开头', '一', '一点五', '贰'])

    # ------------------------------------------------------------ XLSX
    def test_xlsx_create_and_edit_keeps_formulas(self):
        self.call('office_create', {'path': 'sales.xlsx', 'sheets': [
            {'name': '销售', 'rows': [['月份', '金额'], ['1月', 100], ['2月', 250], ['合计', '=SUM(B2:B3)']],
             'freeze': 'A2', 'number_formats': {'B': '#,##0'}}]})
        view = self.call('office_inspect', {'path': 'sales.xlsx'})
        self.assertEqual(view['sheets'][0]['name'], '销售')
        self.assertEqual(view['rows'][1], ['1月', 100])
        self.assertEqual(view['rows'][3][1]['formula'], '=SUM(B2:B3)')
        self.call('office_edit', {'path': 'sales.xlsx', 'expected_sha256': view['file_sha256'], 'operations': [
            {'op': 'set_cells', 'cells': {'B3': 300}},
            {'op': 'append_rows', 'rows': [['备注', '已核']]},
            {'op': 'add_sheet', 'name': '说明', 'rows': [['字段', '含义'], ['金额', '元']]}]})
        import openpyxl
        workbook = openpyxl.load_workbook(self.project / 'sales.xlsx')
        self.assertEqual(workbook.sheetnames, ['销售', '说明'])
        sheet = workbook['销售']
        self.assertEqual(sheet['B3'].value, 300)
        self.assertEqual(sheet['B4'].value, '=SUM(B2:B3)')
        self.assertEqual(sheet['A5'].value, '备注')
        self.assertEqual(sheet.freeze_panes, 'A2')

    def test_xlsx_with_chart_refuses_lossy_save_unless_allowed(self):
        import openpyxl
        from openpyxl.chart import BarChart, Reference
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        for row in [['a', 1], ['b', 2]]:
            sheet.append(row)
        chart = BarChart()
        chart.add_data(Reference(sheet, min_col=2, min_row=1, max_row=2))
        sheet.add_chart(chart, 'D2')
        workbook.save(self.project / 'chart.xlsx')
        original = (self.project / 'chart.xlsx').read_bytes()
        self.assertIn('xl/charts', self.call('office_inspect', {'path': 'chart.xlsx'})['unsupported_parts'])
        with self.assertRaisesRegex(ToolError, 'allow_lossy'):
            self.call('office_edit', {'path': 'chart.xlsx', 'operations': [{'op': 'set_cells', 'cells': {'A1': 'x'}}]})
        self.assertEqual((self.project / 'chart.xlsx').read_bytes(), original)
        result = self.call('office_edit', {'path': 'chart.xlsx', 'allow_lossy': True,
                                           'operations': [{'op': 'set_cells', 'cells': {'A1': 'x'}}]})
        self.assertIn('xl/charts', result['preservation_risks'])
        self.assertFalse(any(name.startswith('xl/charts/') for name in result['dropped_parts']))
        self.assertEqual(len(openpyxl.load_workbook(self.project / 'chart.xlsx').active._charts), 1)
        self.assertTrue(Path(result['backup']).read_bytes() == original)

    # ------------------------------------------------------------ PPTX
    def test_pptx_create_inspect_edit(self):
        created = self.call('office_create', {'path': 'deck.pptx', 'slides': [
            {'layout': 'title', 'title': '季度汇报', 'subtitle': '2026 Q4'},
            {'title': '要点', 'bullets': ['增长 **20%**', {'text': '细节', 'level': 1}], 'image': 'dot.png',
             'notes': '讲稿'},
            {'title': '数据', 'table': [['项', '值'], ['A', '1']]},
            {'layout': 'blank', 'text': '谢谢'}]})
        self.assertEqual(created['verify']['slides'], 4)
        view = self.call('office_inspect', {'path': 'deck.pptx'})
        self.assertEqual(view['slide_count'], 4)
        texts = [shape['text'] for shape in view['slides'][1]['shapes'] if shape['text']]
        self.assertIn('要点', texts)
        self.assertEqual(view['slides'][1]['notes'], '讲稿')
        title_shape = next(s['index'] for s in view['slides'][0]['shapes'] if s['text'] == '季度汇报')
        self.call('office_edit', {'path': 'deck.pptx', 'expected_sha256': view['file_sha256'], 'operations': [
            {'op': 'replace_text', 'find': '2026 Q4', 'replace': '2026 第四季度'},
            {'op': 'set_text', 'slide': 0, 'shape': title_shape, 'text': '年度汇报'},
            {'op': 'move_slide', 'index': 3, 'to': 1},
            {'op': 'delete_slide', 'index': 3},
            {'op': 'add_slide', 'position': 0, 'slide': {'layout': 'section', 'title': '封面前'}}]})
        from pptx import Presentation
        deck = Presentation(self.project / 'deck.pptx')
        slides = [' | '.join(s.text_frame.text for s in slide.shapes if s.has_text_frame) for slide in deck.slides]
        self.assertEqual(len(slides), 4)
        self.assertIn('封面前', slides[0])
        self.assertIn('年度汇报', slides[1])
        self.assertIn('2026 第四季度', slides[1])
        self.assertIn('谢谢', slides[2])
        self.assertIn('要点', slides[3])

    # ------------------------------------------------------------ 权限与路径
    def test_read_mode_cannot_write_and_paths_are_checked(self):
        self.call('office_create', {'path': 'r.docx', 'blocks': [{'type': 'paragraph', 'text': 'x'}]})
        with self.assertRaises(ToolError):
            self.call('office_edit', {'path': 'r.docx', 'operations': [{'op': 'set_properties', 'title': 't'}]}, mode='read')
        with self.assertRaises(ToolError):
            self.call('office_create', {'path': 'n.docx', 'blocks': [{'type': 'paragraph', 'text': 'x'}]}, mode='read')
        with self.assertRaises(ToolError):
            self.call('office_create', {'path': 'x.doc', 'blocks': [{'type': 'paragraph', 'text': 'x'}]})
        with self.assertRaises(ToolError):
            self.call('office_create', {'path': 'x.docx', 'slides': [{}]})
        with self.assertRaises(ToolError):
            self.call('office_create', {'path': 'i.docx', 'blocks': [{'type': 'image', 'path': 'missing.png'}]})
        with self.assertRaises(ToolError):
            self.call('office_inspect', {'path': 'nope.docx'})

    def test_toolbox_lists_office_packs_by_mode(self):
        full = self.native('full')
        names = set(full.plugins.bindings)
        self.assertTrue({'office_inspect', 'office_create', 'office_edit'} <= names)
        read = set(self.native('read').plugins.bindings)
        self.assertIn('office_inspect', read)
        self.assertFalse({'office_create', 'office_edit'} & read)
        hits = [row['tool'] for row in full.call('toolbox', {'action': 'search', 'query': '新建 word 报告'})['matches']]
        self.assertIn('office_create', hits)


if __name__ == '__main__':
    unittest.main()
