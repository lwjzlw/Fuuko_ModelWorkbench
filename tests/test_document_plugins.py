"""Offline fixtures for the read-only document/table plugin and real parser."""
import base64
import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP)); sys.path.insert(0,str(APP/'vendor'))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import attachments
import native_tools
import plugin_documents as plugin
from store import Store
from openpyxl import Workbook
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

def document(paragraphs):
    from xml.sax.saxutils import escape
    raw = io.BytesIO()
    with zipfile.ZipFile(raw,'w',zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('word/document.xml','<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'+''.join('<w:p><w:r><w:t>'+escape(p)+'</w:t></w:r></w:p>' for p in paragraphs)+'</w:body></w:document>')
    return raw.getvalue()

def pdf(pages):
    writer = PdfWriter()
    font = writer._add_object(DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica')}))
    for text in pages:
        page = writer.add_blank_page(width=300,height=300)
        if text:
            page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):font})})
            content = DecodedStreamObject(); content.set_data(('BT /F1 12 Tf 10 200 Td ('+text+') Tj ET').encode())
            page[NameObject('/Contents')] = writer._add_object(content)
    raw = io.BytesIO(); writer.write(raw); return raw.getvalue()

class DocumentPluginTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='document-plugin-',dir=Path(__file__).parent)
        self.root = Path(self.temporary.name)
        self.project = self.root/'project'; self.project.mkdir()
        self.data = self.root/'data'; self.store = Store(self.data)
        self.project_record = self.store.add_project('Fixture',self.project)
        self.native = native_tools.NativeTools({'mode':'read','workspace':str(self.project),'data_dir':str(self.data),
            'project_id':self.project_record['id'],'provider':'fixture','model':'model-a','run_id':'doc-test','messages':[{'role':'user','content':'Read synthetic files.'}]})

    def tearDown(self): self.temporary.cleanup()

    def file(self,name,raw):
        path = self.project/name; path.write_bytes(raw); return path

    def call(self,name,path,**options): return plugin.call(self.native,name,{'path':str(path),**options})

    def test_docx_offset_reads_after_attachment_excerpt_and_preserves_original(self):
        text = 'A'*22000+'AFTER_INITIAL_EXCERPT'+'Z'*100
        path = self.file('long.docx',document([text,'Second paragraph']))
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        result = self.call('document_read',path,offset=21995,max_chars=40)
        self.assertIn('AFTER_INITIAL_EXCERPT',result['text'])
        self.assertEqual(result['offset'],21995); self.assertEqual(result['next_offset'],22035)
        self.assertTrue(result['has_more']); self.assertEqual(result['total_chars'],len(text)+1+len('Second paragraph'))
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),before)
        final = self.call('document_read',path,offset=result['total_chars']-5,max_chars=50)
        self.assertFalse(final['has_more']); self.assertIsNone(final['next_offset'])

    def test_text_tail_pagination_encoding_and_original_preservation(self):
        text='  标题\r\n'+'中'*23000+'AFTER_TEXT_EXCERPT\t尾行\r\n'
        path=self.file('long.txt',text.encode('utf-8-sig'))
        original=path.read_bytes()
        first=self.call('document_read',path,max_chars=20000)
        self.assertEqual(first['text'],text[:20000])
        self.assertEqual(first['encoding'],'utf-8-sig'); self.assertTrue(first['has_more'])
        tail=self.call('document_read',path,offset=first['next_offset'],max_chars=20000)
        self.assertIn('AFTER_TEXT_EXCERPT',tail['text'])
        self.assertEqual(first['text']+tail['text'],text)
        self.assertFalse(tail['has_more']); self.assertIsNone(tail['next_offset'])
        self.assertEqual(path.read_bytes(),original)
        for name,encoding in (('unicode.md','utf-16'),('legacy.log','gb18030')):
            with self.subTest(encoding=encoding):
                path=self.file(name,'中文正文\r\n尾段。'.encode(encoding))
                result=self.call('document_read',path,offset=2,max_chars=100)
                self.assertEqual(result['text'],'正文\r\n尾段。')
                self.assertEqual(result['encoding'],encoding)

    def test_text_attachments_read_full_private_copy_without_truncating_at_upload_excerpt(self):
        text='X'*21000+'ATTACHMENT_TEXT_TAIL'
        record=attachments.create(self.store,self.project_record['id'],'notes.txt',text.encode())
        result=plugin.call(self.native,'document_read',{'attachment_id':record['id'],'offset':21000})
        self.assertEqual(result['text'],'ATTACHMENT_TEXT_TAIL')
        self.assertNotIn('path',result['source'])
        self.assertEqual(result['total_chars'],len(text))

    def test_text_whitelist_binary_rejection_and_no_execution(self):
        marker=self.project/'MUST_NOT_EXIST'
        script=self.file('fixture.py',('from pathlib import Path\nPath('+repr(str(marker))+').touch()\n').encode())
        self.assertIn('.touch()',self.call('document_read',script)['text'])
        self.assertFalse(marker.exists())
        for name,raw in (('unknown.bin',b'ordinary text'),('binary.txt',b'\x00\x01PNG'),('broken.txt',b'\xff')):
            with self.subTest(name=name):
                with self.assertRaises(ValueError): self.call('document_read',self.file(name,raw))
        for options in ({'page_start':1},{'page_count':1},{'offset':20000}):
            with self.subTest(options=options):
                with self.assertRaises(ValueError): self.call('document_read',script,**options)
        outside=self.root/'outside.txt'; outside.write_text('outside',encoding='utf-8')
        with self.assertRaises(native_tools.ToolError): self.call('document_read',outside)

    def test_escaped_text_output_budget_returns_progressing_offset(self):
        text='"\\\t'*15000
        path=self.file('escaped.txt',text.encode())
        first=self.call('document_read',path,max_chars=36000)
        self.assertLessEqual(len(json.dumps(first,ensure_ascii=False)),40000)
        self.assertTrue(first['output_limited']); self.assertTrue(first['has_more'])
        self.assertGreater(first['next_offset'],0)
        self.assertEqual(first['text'],text[:first['next_offset']])
        second=self.call('document_read',path,offset=first['next_offset'],max_chars=100)
        self.assertEqual(second['text'],text[first['next_offset']:first['next_offset']+100])

    def test_pdf_page_range_offset_and_scan_notice(self):
        path = self.file('pages.pdf',pdf(['PAGE_ONE','PAGE_TWO','']))
        result = self.call('document_read',path,page_start=2,page_count=1)
        self.assertIn('PAGE_TWO',result['text']); self.assertNotIn('PAGE_ONE',result['text'])
        self.assertEqual((result['total_pages'],result['page_start'],result['page_end'],result['next_page']),(3,2,2,3))
        snippet = self.call('document_read',path,page_start=2,page_count=1,offset=3,max_chars=4)
        self.assertEqual(snippet['text'],result['text'][3:7])
        empty = self.call('document_read',path,page_start=3,page_count=1)
        self.assertEqual(empty['empty_text_pages'],[3]); self.assertIn('OCR',empty['warning'])
        with self.assertRaises(ValueError): self.call('document_read',path,page_start=4)

    def test_csv_tsv_info_row_column_pagination_and_formula_text(self):
        csv_path = self.file('data.csv','name,value,note\nA,1,"quoted\nline"\nB,=1+1,尾行\n'.encode())
        info = self.call('table_info',csv_path)
        self.assertEqual(info['sheets'],[{'name':'CSV','rows':3,'columns':3}])
        row = self.call('table_read',csv_path,start_row=2,max_rows=1,start_column=2,max_columns=2)
        self.assertEqual(row['rows'],[{'row':2,'values':['1','quoted\nline']}])
        self.assertEqual(row['next_row'],3)
        last = self.call('table_read',csv_path,start_row=3,max_rows=2)
        self.assertEqual(last['rows'][0]['values'][1],'=1+1'); self.assertFalse(last['has_more_rows'])
        tsv = self.file('data.tsv','名称\t数值\n测试\t12\n'.encode('utf-16'))
        self.assertEqual(self.call('table_read',tsv,start_row=2)['rows'][0]['values'],['测试','12'])

    def workbook(self):
        path = self.project/'book.xlsx'
        book = Workbook(); sheet=book.active; sheet.title='Data'
        sheet.append(['Name','Amount','Formula','Date'])
        sheet.append(['Alpha',2,'=B2*2',datetime.date(2026,1,2)])
        sheet.append(['Beta',3,'=SUM(B2:B3)',None])
        book.create_sheet('Other').append(['OTHER_SHEET'])
        book.save(path); book.close()
        # Excel-style saved formula cache. No formula engine is invoked.
        original = path.read_bytes(); replacement=io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(original)) as source,zipfile.ZipFile(replacement,'w',zipfile.ZIP_DEFLATED) as target:
            for name in source.namelist():
                value=source.read(name)
                if name=='xl/worksheets/sheet1.xml':
                    value=value.replace(b'<f>B2*2</f><v></v>',b'<f>B2*2</f><v>4</v>').replace(b'<f>B2*2</f><v />',b'<f>B2*2</f><v>4</v>')
                target.writestr(name,value)
        path.write_bytes(replacement.getvalue()); return path

    def test_xlsx_sheets_formula_and_cached_value_are_separate(self):
        path = self.workbook(); before=path.read_bytes()
        info = self.call('table_info',path)
        self.assertEqual([sheet['name'] for sheet in info['sheets']],['Data','Other'])
        self.assertEqual(info['dimensions_source'],'workbook_metadata')
        result = self.call('table_read',path,sheet='Data',start_row=2,max_rows=2,max_columns=4)
        first,second = result['rows']
        self.assertEqual(first['values'][0:2],['Alpha',2])
        self.assertEqual(first['values'][2],{'formula':'=B2*2','cached_value':4,'cache_available':True,'not_evaluated':True})
        self.assertEqual(second['values'][2]['formula'],'=SUM(B2:B3)')
        self.assertIsNone(second['values'][2]['cached_value']); self.assertFalse(second['values'][2]['cache_available'])
        self.assertIn('2026-01-02',first['values'][3]); self.assertEqual(path.read_bytes(),before)
        self.assertEqual(self.call('table_read',path,sheet='Other')['rows'][0]['values'][0],'OTHER_SHEET')
        with self.assertRaises(ValueError): self.call('table_read',path,sheet='missing')

    def test_wrong_xlsx_declared_dimension_does_not_hide_requested_rows(self):
        path = self.workbook(); raw=io.BytesIO()
        with zipfile.ZipFile(path) as source,zipfile.ZipFile(raw,'w',zipfile.ZIP_DEFLATED) as target:
            for name in source.namelist():
                value=source.read(name)
                if name=='xl/worksheets/sheet1.xml': value=value.replace(b'ref="A1:D3"',b'ref="A1:A1"')
                target.writestr(name,value)
        path.write_bytes(raw.getvalue())
        self.assertEqual(self.call('table_read',path,start_row=3,max_rows=1,max_columns=3)['rows'][0]['values'][0],'Beta')

    def test_blank_xlsx_window_advances_instead_of_repeating_same_rows(self):
        path=self.project/'sparse.xlsx'
        book=Workbook(); book.active['A1']='first'; book.active['A100']='last'; book.save(path); book.close()
        result=self.call('table_read',path,start_row=2,max_rows=10,max_columns=1)
        self.assertEqual(result['rows'],[])
        self.assertTrue(result['has_more_rows']); self.assertEqual(result['next_row'],12)
        self.assertEqual(result['scanned_through_row'],11)

    def test_attachment_id_project_scope_and_private_path(self):
        metadata = attachments.create(self.store,self.project_record['id'],'attached.docx',document(['ATTACHED_BODY']))
        result = plugin.call(self.native,'document_read',{'attachment_id':metadata['id']})
        self.assertIn('ATTACHED_BODY',result['text']); self.assertNotIn('path',result['source'])
        other = self.root/'other'; other.mkdir(); other_project=self.store.add_project('Other',other)
        foreign=attachments.create(self.store,other_project['id'],'foreign.pdf',pdf(['FOREIGN']))
        with self.assertRaises(ValueError): plugin.call(self.native,'document_read',{'attachment_id':foreign['id']})
        with self.assertRaises(native_tools.ToolError): self.call('document_read',Path(self.store.get_attachment(metadata['id'])['path']))

    def test_modes_path_types_sizes_and_arguments_are_bounded(self):
        path=self.file('one.docx',document(['Body']))
        with patch.object(self.native,'mode','chat'):
            with self.assertRaises(ValueError): self.call('document_read',path)
        outside=self.root/'outside.docx'; outside.write_bytes(path.read_bytes())
        with self.assertRaises(native_tools.ToolError): self.call('document_read',outside)
        for options in ({'page_count':21},{'max_chars':36001},{'offset':-1},{'max_chars':True},{'page_start':1}):
            with self.subTest(options=options):
                with self.assertRaises(ValueError): self.call('document_read',path,**options)
        with patch.object(plugin,'MAX_FILE_BYTES',1):
            with self.assertRaises(ValueError): self.call('document_read',path)
        with self.assertRaises(ValueError): self.call('table_info',path)
        with self.assertRaises(ValueError): plugin.call(self.native,'document_read',{'path':str(path),'attachment_id':'a'*32})

    def test_output_budget_marks_truncation_and_pagination(self):
        path=self.file('large.csv',('\n'.join(','.join('x'*2000 for _ in range(20)) for _ in range(4))).encode())
        result=self.call('table_read',path,max_rows=4,max_columns=20)
        self.assertLessEqual(len(json.dumps(result,ensure_ascii=False)),40000)
        self.assertTrue(result['has_more_rows']); self.assertTrue(result['output_limited'])
        self.assertTrue(result['rows'][0]['truncated_columns'])
        self.assertEqual(result['next_row'],2)

    def test_timeout_diagnostics_and_child_options_hide_raw_error(self):
        path=self.file('one.pdf',pdf(['Body']))
        with patch.object(plugin.subprocess,'run',side_effect=subprocess.TimeoutExpired('synthetic',25,output=b'PRIVATE_ERROR')):
            with self.assertRaisesRegex(ValueError,str(plugin.PARSER_TIMEOUT)+' 秒'): self.call('document_read',path)
        with patch.object(plugin.subprocess,'run',return_value=subprocess.CompletedProcess([],1,b'PRIVATE_ERROR',b'PRIVATE_ERROR')) as run:
            with self.assertRaises(ValueError) as caught: self.call('document_read',path)
            self.assertNotIn('PRIVATE_ERROR',str(caught.exception))
            args=run.call_args.args[0]
            self.assertIn('-I',args); self.assertIn('-B',args)
            self.assertEqual(run.call_args.kwargs['timeout'],plugin.PARSER_TIMEOUT)
            self.assertEqual(run.call_args.kwargs['stderr'],subprocess.DEVNULL)

    def test_docx_entities_and_corrupt_documents_are_rejected(self):
        path=self.file('bad.docx',b'PKnot_a_document')
        with self.assertRaises(ValueError): self.call('document_read',path)
        raw=io.BytesIO()
        with zipfile.ZipFile(raw,'w') as archive:
            archive.writestr('word/document.xml','<!DOCTYPE x [<!ENTITY y SYSTEM "file:///C:/secret">]><x>&y;</x>')
        path=self.file('entity.docx',raw.getvalue())
        with self.assertRaises(ValueError): self.call('document_read',path)

if __name__=='__main__': unittest.main()
