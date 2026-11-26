"""DOCX preservation and bounded inspection through the real Office worker."""
from pathlib import Path
import hashlib
import json
import unittest
import zipfile

from tests import test_plugin_office as fixture

try:
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches
    from docx.enum.section import WD_SECTION_START
    _HAS_DOCX = True
except ImportError:
    _HAS_DOCX = False


def add_table_text(table, value):
    """Populate synthetic cells without repeated whole-table python-docx scans."""
    for index, cell in enumerate(table._tbl.iter(qn('w:tc'))):
        paragraph = next(cell.iter(qn('w:p')))
        run, text = OxmlElement('w:r'), OxmlElement('w:t')
        text.text = value(index)
        run.append(text)
        paragraph.append(run)


@unittest.skipUnless(_HAS_DOCX and fixture.plugin_office.available(None), 'vendor/office 未安装')
class OfficeDocxRegressionTests(unittest.TestCase):
    setUp = fixture.OfficeToolTests.setUp
    native = fixture.OfficeToolTests.native
    call = fixture.OfficeToolTests.call

    def test_replace_retains_inline_picture_and_field_nodes(self):
        target = self.project/'inline.docx'
        document = Document()
        run = document.add_paragraph().add_run('OLD caption ')
        run.bold = True
        run.add_picture(str(self.project/'dot.png'), width=Inches(.3))
        for kind in ('begin', 'separate', 'end'):
            marker = OxmlElement('w:fldChar');marker.set(qn('w:fldCharType'), kind)
            run._r.append(marker)
            if kind == 'begin':
                instruction = OxmlElement('w:instrText');instruction.text = ' PAGE '
                instruction.set(qn('xml:space'), 'preserve');run._r.append(instruction)
            elif kind == 'separate':
                text = OxmlElement('w:t');text.text = '3';run._r.append(text)
        document.save(target)
        before = target.read_bytes()
        result = self.call('office_edit', {'path':'inline.docx','operations':[
            {'op':'replace_text','find':'OLD','replace':'NEW'}]})
        after = Document(target)
        self.assertEqual(result['operations'][0]['replaced'], 1)
        self.assertEqual(after.paragraphs[0].text, 'NEW caption 3')
        self.assertEqual(len(after.inline_shapes), 1)
        self.assertTrue(after.paragraphs[0].runs[0].bold)
        self.assertEqual([e.get(qn('w:fldCharType')) for e in after.paragraphs[0]._p.iter(qn('w:fldChar'))],
                         ['begin','separate','end'])
        self.assertEqual([e.text for e in after.paragraphs[0]._p.iter(qn('w:instrText'))], [' PAGE '])
        self.assertEqual(Path(result['backup']).read_bytes(), before)
        with zipfile.ZipFile(target) as archive:
            image = archive.read('word/media/image1.png')
        self.assertEqual(hashlib.sha256(image).hexdigest(), hashlib.sha256(fixture.PNG).hexdigest())

    def test_cross_run_replacement_preserves_unmatched_content_and_formats(self):
        target=self.project/'cross.docx';document=Document();paragraph=document.add_paragraph()
        first=paragraph.add_run('prefix Ab');first.bold=True
        first.add_picture(str(self.project/'dot.png'),width=Inches(.2))
        middle=paragraph.add_run('Cd')
        middle.add_picture(str(self.project/'dot.png'),width=Inches(.2))
        last=paragraph.add_run('Ef suffix');last.italic=True
        document.save(target)
        result=self.call('office_edit',{'path':'cross.docx','operations':[
            {'op':'replace_text','find':'AbCdEf','replace':' REPLACED '}]})
        after=Document(target);paragraph=after.paragraphs[0]
        self.assertEqual(paragraph.text,'prefix  REPLACED  suffix')
        self.assertEqual(len(after.inline_shapes),2)
        self.assertTrue(paragraph.runs[0].bold)
        self.assertTrue(paragraph.runs[-1].italic)
        self.assertEqual(result['operations'][0]['replaced'],1)

    def test_set_paragraph_preserves_pictures_and_first_text_style(self):
        target=self.project/'set.docx';document=Document();paragraph=document.add_paragraph()
        run=paragraph.add_run('OLD ');run.bold=True
        run.add_picture(str(self.project/'dot.png'),width=Inches(.3))
        paragraph.add_run('second run');document.save(target)
        self.call('office_edit',{'path':'set.docx','operations':[{'op':'set_paragraph','index':0,'text':'NEW'}]})
        after=Document(target)
        self.assertEqual(after.paragraphs[0].text,'NEW')
        self.assertEqual(len(after.inline_shapes),1)
        self.assertTrue(after.paragraphs[0].runs[0].bold)

    def test_set_paragraph_rejects_field_without_changing_original(self):
        target=self.project/'field.docx';document=Document();run=document.add_paragraph().add_run('OLD')
        marker=OxmlElement('w:fldChar');marker.set(qn('w:fldCharType'),'begin');run._r.append(marker)
        instruction=OxmlElement('w:instrText');instruction.text=' PAGE ';run._r.append(instruction)
        marker=OxmlElement('w:fldChar');marker.set(qn('w:fldCharType'),'end');run._r.append(marker)
        document.save(target);before=target.read_bytes()
        with self.assertRaisesRegex(fixture.ToolError,'不能安全整段改写'):
            self.call('office_edit',{'path':'field.docx','operations':[{'op':'set_paragraph','index':0,'text':'NEW'}]})
        self.assertEqual(target.read_bytes(),before)

    def test_text_controls_remain_correct_during_replacement(self):
        target=self.project/'controls.docx';document=Document()
        document.add_paragraph().add_run('before\tOLD\ttext\nafter')
        document.save(target)
        self.call('office_edit',{'path':'controls.docx','operations':[
            {'op':'replace_text','find':'OLD\ttext','replace':'NEW\nline'}]})
        self.assertEqual(Document(target).paragraphs[0].text,'before\tNEW\nline\nafter')

    def test_crlf_replacement_advances_by_visible_length(self):
        for suffix,replacement,count,expected,replaced in (
                ('all','\r\n',None,'\n\n',2),
                ('limited','\r\n',1,'\naa',1),
                ('mixed','\r\nX\r',None,'\nX\n\nX\n',2)):
            with self.subTest(suffix=suffix):
                target=self.project/f'crlf-{suffix}.docx';document=Document()
                paragraph=document.add_paragraph();paragraph.add_run('a');paragraph.add_run('aaa')
                document.save(target)
                operation={'op':'replace_text','find':'aa','replace':replacement}
                if count is not None:operation['count']=count
                result=self.call('office_edit',{'path':target.name,'operations':[operation]})
                self.assertEqual(result['operations'][0]['replaced'],replaced)
                self.assertEqual(Document(target).paragraphs[0].text,expected)

    def test_hyperlink_text_is_replaced_without_removing_link(self):
        from docx.opc.constants import RELATIONSHIP_TYPE
        target=self.project/'link.docx';document=Document();paragraph=document.add_paragraph('before ')
        hyperlink=OxmlElement('w:hyperlink')
        rid=paragraph.part.relate_to('https://example.invalid/',RELATIONSHIP_TYPE.HYPERLINK,is_external=True)
        hyperlink.set(qn('r:id'),rid)
        run,text=OxmlElement('w:r'),OxmlElement('w:t');text.text='OLD';run.append(text);hyperlink.append(run)
        paragraph._p.append(hyperlink);paragraph.add_run(' after');document.save(target)
        self.call('office_edit',{'path':'link.docx','operations':[{'op':'replace_text','find':'OLD','replace':'NEW'}]})
        after=Document(target).paragraphs[0]
        self.assertEqual(after.text,'before NEW after')
        self.assertEqual(len(after.hyperlinks),1)
        self.assertEqual(after.hyperlinks[0].url,'https://example.invalid/')

    def test_merged_and_nested_cells_are_replaced_once(self):
        target=self.project/'merged.docx';document=Document()
        table=document.add_table(rows=2,cols=2)
        merged=table.cell(0,0).merge(table.cell(1,1));merged.text='TOTAL'
        inner=merged.add_table(rows=1,cols=2);inner.cell(0,0).merge(inner.cell(0,1)).text='TOTAL'
        document.save(target)
        result=self.call('office_edit',{'path':'merged.docx','operations':[
            {'op':'replace_text','find':'TOTAL','replace':'TOTAL-2026'}]})
        after=Document(target).tables[0].cell(0,0)
        self.assertEqual(result['operations'][0]['replaced'],2)
        self.assertEqual(after.paragraphs[0].text,'TOTAL-2026')
        self.assertEqual(after.tables[0].cell(0,0).text,'TOTAL-2026')

    def test_first_even_default_headers_and_footers_and_shared_parts(self):
        target=self.project/'headers.docx';document=Document();document.add_paragraph('body')
        section=document.sections[0];section.different_first_page_header_footer=True
        document.settings.odd_and_even_pages_header_footer=True
        for part in (section.header,section.footer,section.first_page_header,section.first_page_footer,
                     section.even_page_header,section.even_page_footer):
            part.paragraphs[0].text='OLD'
        document.add_section(WD_SECTION_START.NEW_PAGE)
        document.save(target)
        result=self.call('office_edit',{'path':'headers.docx','operations':[
            {'op':'replace_text','find':'OLD','replace':'OLD-new'}]})
        self.assertEqual(result['operations'][0]['replaced'],6)
        for section in Document(target).sections:
            for part in (section.header,section.footer,section.first_page_header,section.first_page_footer,
                         section.even_page_header,section.even_page_footer):
                self.assertEqual(part.paragraphs[0].text,'OLD-new')

    def test_global_replacement_count_is_respected_with_shared_cells(self):
        target=self.project/'count.docx';document=Document();document.add_paragraph('OLD OLD')
        table=document.add_table(rows=1,cols=2);table.cell(0,0).merge(table.cell(0,1)).text='OLD'
        document.save(target)
        result=self.call('office_edit',{'path':'count.docx','operations':[
            {'op':'replace_text','find':'OLD','replace':'NEW','count':2}]})
        after=Document(target)
        self.assertEqual(after.paragraphs[0].text,'NEW NEW')
        self.assertEqual(after.tables[0].cell(0,0).text,'OLD')
        self.assertEqual(result['operations'][0]['replaced'],2)

    def test_wide_table_default_inspection_succeeds_through_toolbox(self):
        target=self.project/'wide.docx';document=Document()
        add_table_text(document.add_table(rows=20,cols=63),lambda _: '测'*60)
        document.save(target)
        wrapped=self.native('read').call('toolbox_call',{'tool':'office_inspect',
            'arguments':{'path':'wide.docx','limit':1}})
        self.assertLess(len(json.dumps(wrapped,ensure_ascii=False)),60000)
        result=wrapped['result']
        self.assertEqual(len(result['tables'][0]['rows']),10)
        self.assertEqual(len(result['tables'][0]['rows'][0]),10)
        self.assertEqual(result['table_next_row'],10)
        self.assertEqual(result['table_next_column'],10)

    def test_maximum_inspection_is_bounded_and_continuation_has_no_gaps(self):
        target=self.project/'maximum.docx';document=Document()
        for _ in range(300):document.add_paragraph('测'*200)
        add_table_text(document.add_table(rows=20,cols=63),lambda _: '😀'*60)
        document.save(target)
        wrapped=self.native('read').call('toolbox_call',{'tool':'office_inspect','arguments':{
            'path':'maximum.docx','limit':300,'table_row_limit':100,'table_column_limit':63}})
        self.assertLess(len(json.dumps(wrapped,ensure_ascii=False)),60000)
        self.assertLess(len(json.dumps(wrapped,ensure_ascii=False).encode('utf-8')),400000)
        result=wrapped['result']
        self.assertTrue(result['output_limited'])
        self.assertEqual(result['next_start'],len(result['paragraphs']))
        self.assertGreater(len(result['tables'][0]['rows']),0)
        self.assertEqual(result['next_table_page']['table_row_start'],len(result['tables'][0]['rows']))
        paragraph_next=self.call('office_inspect',{'path':'maximum.docx','start':result['next_start'],'limit':300})
        self.assertEqual(paragraph_next['paragraphs'][0]['index'],result['next_start'])

    def test_table_continuations_cover_every_cell_and_table_once(self):
        target=self.project/'pages.docx';document=Document()
        for table_no in range(2):
            add_table_text(document.add_table(rows=8,cols=13),lambda n,t=table_no:f'{t}:{n//13}:{n%13}')
        document.save(target)
        options={'path':'pages.docx','table_row_limit':3,'table_column_limit':5}
        seen=set()
        for _ in range(30):
            result=self.call('office_inspect',options)
            table=result['tables'][0]
            for row_offset,row in enumerate(table['rows']):
                for column_offset,text in enumerate(row):
                    key=(table['index'],table['row_start']+row_offset,table['column_start']+column_offset)
                    self.assertNotIn(key,seen)
                    self.assertEqual(text,':'.join(map(str,key)))
                    seen.add(key)
            next_page=result['next_table_page']
            if next_page is None:break
            options={'path':'pages.docx',**next_page}
        else:self.fail('Pagination did not terminate')
        self.assertEqual(len(seen),2*8*13)

    def test_table_row_bands_are_stable_across_unequal_and_escaped_columns(self):
        for suffix,long_text in (('long','测'*60),('escaped','"\\\t\n'*15)):
            with self.subTest(suffix=suffix):
                target=self.project/f'unequal-{suffix}.docx';document=Document()
                for _ in range(150):document.add_paragraph('测'*200)
                add_table_text(document.add_table(rows=100,cols=20),
                               lambda n:'x' if n%20<10 else long_text)
                document.save(target)
                options={'path':target.name,'limit':300,'table_row_limit':100,'table_column_limit':10}
                seen=set();band_heights={}
                for page_no in range(40):
                    # Vary paragraph pages in the escaped case: table row bands
                    # must not depend on how much paragraph budget is used.
                    if suffix=='escaped':options['start']=150 if page_no%2 else 0
                    wrapped=self.native('read').call('toolbox_call',{'tool':'office_inspect','arguments':options})
                    encoded=json.dumps(wrapped,ensure_ascii=False)
                    self.assertLess(len(encoded),60000)
                    self.assertLess(len(encoded.encode('utf-8')),400000)
                    result=wrapped['result'];table=result['tables'][0]
                    row_start=table['row_start'];height=len(table['rows'])
                    self.assertGreater(height,0)
                    self.assertEqual(band_heights.setdefault(row_start,height),height)
                    for row_offset,row in enumerate(table['rows']):
                        for column_offset,text in enumerate(row):
                            key=(row_start+row_offset,table['column_start']+column_offset)
                            self.assertNotIn(key,seen)
                            self.assertEqual(text,'x' if key[1]<10 else long_text)
                            seen.add(key)
                    if result['next_table_page'] is None:break
                    options={'path':target.name,'limit':300,**result['next_table_page']}
                else:self.fail('Unequal-column pagination did not terminate')
                self.assertEqual(len(seen),100*20)

    def test_invalid_table_page_does_not_change_document(self):
        target=self.project/'range.docx';document=Document();document.add_table(rows=1,cols=1);document.save(target)
        before=target.read_bytes()
        with self.assertRaises(fixture.ToolError):
            self.call('office_inspect',{'path':'range.docx','table_row_limit':101})
        with self.assertRaises(fixture.ToolError):
            self.call('office_inspect',{'path':'range.docx','table_index':1})
        self.assertEqual(target.read_bytes(),before)


if __name__=='__main__':unittest.main()
