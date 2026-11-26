"""Office XLSX integrity checks using real isolated execution and synthetic files."""
from __future__ import annotations

import unittest
import zipfile
from tests import test_plugin_office as fixtures

import openpyxl
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.styles import Font, PatternFill
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.formatting.rule import FormulaRule, ColorScaleRule
from openpyxl.worksheet.table import Table, TableColumn, TableFormula
from openpyxl.worksheet.formula import ArrayFormula
from openpyxl.worksheet.hyperlink import Hyperlink


@unittest.skipUnless(fixtures.plugin_office.available(None), 'vendor/office 未安装')
class OfficeXlsxIntegrityTests(unittest.TestCase):
    setUp = fixtures.OfficeToolTests.setUp
    native = fixtures.OfficeToolTests.native
    call = fixtures.OfficeToolTests.call

    def save(self, book, filename='book.xlsx'):
        path = self.project / filename
        book.save(path)
        return path

    def edit(self, operations, **kwargs):
        return self.call('office_edit', {'path': 'book.xlsx', 'operations': operations, **kwargs})

    def test_rename_updates_real_refs_not_literals_external_links_or_similar_names(self):
        book = openpyxl.Workbook();book.active.title = 'Data';book.active['A1'] = 42
        book.create_sheet('Data2')['A1'] = 99
        summary = book.create_sheet('Summary')
        formulas = ['=Data!A1', "='Data'!A1", '=dAtA!$A$1', '=Data2!A1',
                    '="Data!A1"', "='[other.xlsx]Data'!A1", '=IF(Data!A1>0,"Data",Data2!A1)']
        for index, formula in enumerate(formulas, 1):summary.cell(index, 1).value = formula
        self.save(book)
        receipt = self.edit([{'op': 'rename_sheet', 'sheet': 'Data', 'name': 'New Data'}])
        after = openpyxl.load_workbook(self.project / 'book.xlsx')
        self.assertEqual(after.sheetnames, ['New Data', 'Data2', 'Summary'])
        actual = [after['Summary'].cell(i, 1).value for i in range(1, 8)]
        self.assertEqual(actual, ["='New Data'!A1", "='New Data'!A1", "='New Data'!$A$1", '=Data2!A1',
                                 '="Data!A1"', "='[other.xlsx]Data'!A1", '=IF(\'New Data\'!A1>0,"Data",Data2!A1)'])
        self.assertEqual(receipt['operations'][0]['reference_updates'], 4)

    def test_rename_escaped_apostrophe_3d_endpoints_and_case_only_title(self):
        book = openpyxl.Workbook();book.active.title = "O'Brien"
        book.create_sheet('Middle');book.create_sheet('Last')
        summary = book.create_sheet('Summary')
        summary['A1'] = "='O''Brien'!A1"
        summary['A2'] = "=SUM('O''Brien:Last'!A1)"
        summary['A3'] = "=SUM('Middle:O''Brien'!A1)"
        self.save(book)
        self.edit([{'op': 'rename_sheet', 'sheet': "O'Brien", 'name': "New O'Brien"}])
        after = openpyxl.load_workbook(self.project / 'book.xlsx')
        self.assertEqual(after['Summary']['A1'].value, "='New O''Brien'!A1")
        self.assertEqual(after['Summary']['A2'].value, "=SUM('New O''Brien:Last'!A1)")
        self.assertEqual(after['Summary']['A3'].value, "=SUM('Middle:New O''Brien'!A1)")
        self.edit([{'op': 'rename_sheet', 'sheet': "New O'Brien", 'name': "new o'brien"}])
        renamed = openpyxl.load_workbook(self.project / 'book.xlsx')
        self.assertIn("new o'brien", renamed.sheetnames)
        self.assertNotIn("new o'brien1", renamed.sheetnames)
        self.assertEqual(renamed['Summary']['A1'].value, "='new o''brien'!A1")

    def test_unquoted_3d_range_and_defined_names_follow_rename(self):
        book = openpyxl.Workbook();book.active.title = 'Data';book.create_sheet('Last')
        summary = book.create_sheet('Summary');summary['A1'] = '=SUM(Data:Last!A1)'
        book.defined_names.add(DefinedName('GlobalValue', attr_text="'Data'!$A$1"))
        summary.defined_names.add(DefinedName('LocalValue', attr_text='Data!$A$2'))
        book['Data'].print_area = 'A1:B2';book['Data'].print_title_rows = '1:1'
        self.save(book)
        self.edit([{'op': 'rename_sheet', 'sheet': 'Data', 'name': 'Renamed'}])
        after = openpyxl.load_workbook(self.project / 'book.xlsx')
        self.assertEqual(after['Summary']['A1'].value, "=SUM('Renamed:Last'!A1)")
        self.assertEqual(after.defined_names['GlobalValue'].attr_text, "'Renamed'!$A$1")
        self.assertEqual(after['Summary'].defined_names['LocalValue'].attr_text, "'Renamed'!$A$2")
        self.assertIn('Renamed', after['Renamed'].print_area)
        self.assertEqual(after['Renamed'].print_title_rows, '$1:$1')

    def test_rename_updates_validation_conditional_table_and_internal_hyperlink_refs(self):
        book = openpyxl.Workbook();book.active.title = 'Data';book.active['A1'] = 42
        sheet = book.create_sheet('Summary');sheet.append(['Value']);sheet.append([1])
        validation = DataValidation(type='list', formula1="'Data'!$A$1:$A$2")
        validation.add(sheet['A2']);sheet.add_data_validation(validation)
        sheet.conditional_formatting.add('A2', FormulaRule(formula=['Data!A1>0']))
        sheet.conditional_formatting.add('A2', ColorScaleRule(start_type='formula', start_value='Data!A1',
                                                           start_color='FF0000', end_type='max', end_color='00FF00'))
        table = Table(displayName='ReportTable', ref='A1:A2')
        table.tableColumns = [TableColumn(id=1, name='Value', calculatedColumnFormula=TableFormula(attr_text='Data!A1'))]
        sheet.add_table(table)
        sheet['C1'] = 'Go';sheet['C1'].hyperlink = "#'Data'!A1"
        sheet['D1'] = 'Go inside';sheet['D1'].hyperlink = Hyperlink(ref='D1', location="'Data'!A1")
        self.save(book)
        self.edit([{'op': 'rename_sheet', 'sheet': 'Data', 'name': 'Renamed'}])
        after = openpyxl.load_workbook(self.project / 'book.xlsx');sheet = after['Summary']
        self.assertEqual(sheet.data_validations.dataValidation[0].formula1, "'Renamed'!$A$1:$A$2")
        rules = [rule for rows in sheet.conditional_formatting._cf_rules.values() for rule in rows]
        self.assertEqual(rules[0].formula, ["'Renamed'!A1>0"])
        self.assertEqual(rules[1].colorScale.cfvo[0].val, "'Renamed'!A1")
        self.assertEqual(sheet.tables['ReportTable'].tableColumns[0].calculatedColumnFormula.attr_text, "'Renamed'!A1")
        self.assertEqual(sheet['C1'].hyperlink.target, "#'Renamed'!A1")
        self.assertEqual(sheet['D1'].hyperlink.location, "'Renamed'!A1")

    def test_dynamic_or_unparseable_formula_refuses_entire_batch(self):
        for formula in ['=INDIRECT("Data!A1")', '=ADDRESS(1,1,1,TRUE,"Data")', '=HYPERLINK("#Data!A1","Go")',
                        '=Data!A1#', '=Data!A1:Data!B2']:
            with self.subTest(formula=formula):
                book = openpyxl.Workbook();book.active.title = 'Data';book.active['A1'] = 'unchanged'
                book.create_sheet('Summary')['A1'] = formula;path = self.save(book);before = path.read_bytes()
                with self.assertRaisesRegex(fixtures.ToolError, '未改名'):
                    self.edit([{'op': 'set_cells', 'sheet': 'Data', 'cells': {'A1': 'must not commit'}},
                               {'op': 'rename_sheet', 'sheet': 'Data', 'name': 'Renamed'}])
                self.assertEqual(path.read_bytes(), before)

    def test_implicit_intersection_dynamic_functions_refuse_entire_batch(self):
        functions = {'INDIRECT': '("Data!A1")', 'ADDRESS': '(1,1,1,TRUE,"Data")',
                     'HYPERLINK': '("#Data!A1","Go")'}
        for prefix in ('@', '@_xlfn.'):
            for function, arguments in functions.items():
                formula = '=' + prefix + function + arguments
                with self.subTest(formula=formula):
                    book = openpyxl.Workbook();book.active.title = 'Data';book.active['A1'] = 'unchanged'
                    book.create_sheet('Summary')['A1'] = formula;path = self.save(book);before = path.read_bytes()
                    with self.assertRaisesRegex(fixtures.ToolError, '动态引用函数 ' + function):
                        self.edit([{'op': 'set_cells', 'sheet': 'Data', 'cells': {'A1': 'must not commit'}},
                                   {'op': 'rename_sheet', 'sheet': 'Data', 'name': 'Renamed'}])
                    self.assertEqual(path.read_bytes(), before)

    def test_array_formula_and_duplicate_name_refuse_without_writing(self):
        book = openpyxl.Workbook();book.active.title = 'Data';summary = book.create_sheet('Summary')
        summary['A1'] = ArrayFormula(ref='A1:A2', text='=Data!A1:A2')
        path = self.save(book);before = path.read_bytes()
        with self.assertRaisesRegex(fixtures.ToolError, '数组'):
            self.edit([{'op': 'rename_sheet', 'sheet': 'Data', 'name': 'Renamed'}])
        self.assertEqual(path.read_bytes(), before)
        with self.assertRaisesRegex(fixtures.ToolError, '不重复'):
            self.edit([{'op': 'rename_sheet', 'sheet': 'Data', 'name': 'SUMMARY'}])
        self.assertEqual(path.read_bytes(), before)

    def test_write_range_explicit_null_clears_value_but_preserves_style(self):
        book = openpyxl.Workbook();sheet = book.active;sheet.append(['OLD', 'CLEAR', 'KEEP'])
        sheet['B1'].font = Font(bold=True, color='FFFF0000');path = self.save(book)
        self.edit([{'op': 'write_range', 'start': 'A1', 'rows': [['NEW', None]]}])
        after = openpyxl.load_workbook(path).active
        self.assertEqual([after.cell(1, i).value for i in range(1, 4)], ['NEW', None, 'KEEP'])
        self.assertTrue(after['B1'].font.bold);self.assertEqual(after['B1'].font.color.rgb, 'FFFF0000')

    def test_other_cell_edit_preserves_untouched_rich_text_format(self):
        book = openpyxl.Workbook();sheet = book.active
        sheet['A1'] = CellRichText(['Normal ', TextBlock(InlineFont(b=True, color='FFFF0000'), 'IMPORTANT')])
        sheet['B1'] = 'old';path = self.save(book)
        result = self.edit([{'op': 'set_cells', 'cells': {'B1': 'new'}}])
        value = openpyxl.load_workbook(path, rich_text=True).active['A1'].value
        self.assertIsInstance(value, CellRichText);self.assertEqual(str(value), 'Normal IMPORTANT')
        self.assertTrue(value[1].font.b);self.assertEqual(value[1].font.color.rgb, 'FFFF0000')
        self.assertEqual(result['dropped_parts'], [])

    def chart_book(self):
        from openpyxl.chart import BarChart, Reference
        book = openpyxl.Workbook();sheet = book.active;sheet.title = 'Data'
        sheet.append(['x', 1]);sheet.append(['y', 2]);chart = BarChart()
        chart.add_data(Reference(sheet, min_col=2, min_row=1, max_row=2));sheet.add_chart(chart, 'D1')
        return book

    def test_retained_chart_is_risk_not_reported_as_dropped(self):
        path = self.save(self.chart_book());before = path.read_bytes()
        with self.assertRaisesRegex(fixtures.ToolError, 'allow_lossy'):
            self.edit([{'op': 'set_cells', 'cells': {'A1': 'new'}}])
        self.assertEqual(path.read_bytes(), before)
        result = self.edit([{'op': 'set_cells', 'cells': {'A1': 'new'}}], allow_lossy=True)
        self.assertIn('xl/charts', result['preservation_risks']);self.assertEqual(result['dropped_parts'], [])
        self.assertEqual(len(openpyxl.load_workbook(path).active._charts), 1)

    def test_complex_dependencies_cannot_bypass_rename_guard_with_allow_lossy(self):
        path = self.save(self.chart_book());before = path.read_bytes()
        with self.assertRaisesRegex(fixtures.ToolError, '引用保护'):
            self.edit([{'op': 'rename_sheet', 'sheet': 'Data', 'name': 'Renamed'}], allow_lossy=True)
        self.assertEqual(path.read_bytes(), before)

    def test_actual_missing_archive_part_is_reported(self):
        book = openpyxl.Workbook();book.active['A1'] = 'old';path = self.save(book)
        missing = 'xl/slicers/review-synthetic.xml'
        with zipfile.ZipFile(path, 'a') as archive:archive.writestr(missing, '<synthetic/>')
        result = self.edit([{'op': 'set_cells', 'cells': {'A1': 'new'}}], allow_lossy=True)
        self.assertEqual(result['preservation_risks'], ['xl/slicers'])
        self.assertEqual(result['dropped_parts'], [missing])
        self.assertEqual(result['dropped_part_count'], 1)
        self.assertFalse(result['dropped_parts_truncated'])
        with zipfile.ZipFile(path) as archive:self.assertNotIn(missing, archive.namelist())

    def test_extension_dependency_blocks_rename_before_committing(self):
        book = openpyxl.Workbook();book.active.title = 'Data';book.active['A1'] = 42
        path = self.save(book)
        with zipfile.ZipFile(path) as archive:parts = {name: archive.read(name) for name in archive.namelist()}
        parts['xl/worksheets/sheet1.xml'] = parts['xl/worksheets/sheet1.xml'].replace(
            b'</worksheet>', b'<extLst><ext uri="synthetic-unhandled"/></extLst></worksheet>')
        with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name, raw in parts.items():archive.writestr(name, raw)
        before = path.read_bytes()
        with self.assertRaisesRegex(fixtures.ToolError, '扩展依赖'):
            self.edit([{'op': 'rename_sheet', 'sheet': 'Data', 'name': 'Renamed'}])
        self.assertEqual(path.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
