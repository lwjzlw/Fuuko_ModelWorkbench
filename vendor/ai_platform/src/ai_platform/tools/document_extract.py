"""Disposable 512 MiB parser. JSON stdin/stdout; no network or file writes."""
from __future__ import annotations
import csv
import datetime
import hashlib
import importlib.abc
import importlib.machinery
import importlib.util
import io
import json
import math
import os
from pathlib import Path
import socket
import sys
import zipfile

TEXT_EXT = {'.txt', '.md', '.markdown', '.csv', '.tsv', '.json', '.jsonl', '.log',
            '.yaml', '.yml', '.toml', '.xml', '.html', '.css', '.js', '.ts', '.tsx',
            '.jsx', '.py', '.ps1', '.sh', '.sql', '.c', '.h', '.cpp', '.hpp', '.rs',
            '.go', '.java', '.ini', '.cfg', '.tex', '.r', '.ipynb'}

def install_dependencies(vendor, sources):
    """Import only approved source bytes, never vendor caches or extra modules."""
    if (not isinstance(sources,dict) or not sources or len(sources)>1024
            or any(not isinstance(name,str) or not name.endswith('.py')
                   or not isinstance(digest,str) or len(digest)!=64
                   or any(c not in '0123456789abcdef' for c in digest)
                   for name,digest in sources.items())):
        raise ValueError('文档解析依赖清单无效。')
    vendor=vendor.resolve()
    for name in sources:
        relative=Path(name)
        if relative.is_absolute() or '..' in relative.parts or not (vendor/relative).resolve().is_relative_to(vendor):
            raise ValueError('文档解析依赖路径无效。')
    packages={name.split('/',1)[0].removesuffix('.py') for name in sources}

    class VerifiedSource(importlib.machinery.SourceFileLoader):
        def get_code(self,fullname):
            path=Path(self.path)
            if not path.resolve().is_relative_to(vendor):
                raise ImportError('dependency path changed')
            raw=path.read_bytes()
            relative=path.relative_to(vendor).as_posix()
            if len(raw)>8*1024*1024 or hashlib.sha256(raw).hexdigest()!=sources[relative]:
                raise ImportError('dependency source changed')
            return compile(raw,self.path,'exec',dont_inherit=True)

    class VerifiedDependencies(importlib.abc.MetaPathFinder):
        def find_spec(self,fullname,path=None,target=None):
            if fullname.split('.',1)[0] not in packages:return None
            stem=fullname.replace('.','/')
            relative=next((name for name in (stem+'/__init__.py',stem+'.py') if name in sources),None)
            if relative is None:raise ImportError('unapproved dependency module')
            selected=vendor/relative
            loader=VerifiedSource(fullname,str(selected))
            options={'submodule_search_locations':[str(selected.parent)]} if relative.endswith('/__init__.py') else {}
            return importlib.util.spec_from_file_location(fullname,selected,loader=loader,**options)

    sys.meta_path.insert(0,VerifiedDependencies())

def limit_memory():
    if os.name != 'nt':
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
        return
    import ctypes
    from ctypes import wintypes
    class Basic(ctypes.Structure):
        _fields_ = [('process_time', ctypes.c_int64), ('job_time', ctypes.c_int64),
                    ('flags', wintypes.DWORD), ('min_ws', ctypes.c_size_t), ('max_ws', ctypes.c_size_t),
                    ('active', wintypes.DWORD), ('affinity', ctypes.c_size_t),
                    ('priority', wintypes.DWORD), ('scheduling', wintypes.DWORD)]
    class Counters(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in ('ro','wo','oo','rb','wb','ob')]
    class Limits(ctypes.Structure):
        _fields_ = [('basic', Basic), ('io', Counters), ('memory', ctypes.c_size_t),
                    ('job_memory', ctypes.c_size_t), ('peak', ctypes.c_size_t), ('job_peak', ctypes.c_size_t)]
    api = ctypes.WinDLL('kernel32', use_last_error=True)
    api.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    api.CreateJobObjectW.restype = wintypes.HANDLE
    api.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    api.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    api.GetCurrentProcess.restype = wintypes.HANDLE
    job = api.CreateJobObjectW(None, None)
    limits = Limits()
    limits.basic.flags = 0x100  # JOB_OBJECT_LIMIT_PROCESS_MEMORY
    limits.memory = 512 * 1024 * 1024
    if not job or not api.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)) or not api.AssignProcessToJobObject(job, api.GetCurrentProcess()):
        raise ValueError('文档解析器无法设置本机资源限制，请改发文本。')

def denied_network(*args,**kwargs):
    raise ValueError('本地文档解析器不允许网络连接。')

def zip_check(path):
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries)>10000 or sum(item.file_size for item in entries)>128*1024*1024:
            raise ValueError('文档解压后过大或文件项过多，请拆分后读取。')
        if any(item.flag_bits&1 for item in entries):
            raise ValueError('不支持加密的压缩文档，请先解密。')

def read_document(path,options):
    note = '仅提取正文文字；不包含页面图片、排版、批注或 OCR。'
    result = {'format':path.suffix[1:].lower(),'warning':note}
    extension = path.suffix.lower()
    if extension in TEXT_EXT:
        raw = path.read_bytes()
        encoding = 'utf-16' if raw.startswith((b'\xff\xfe',b'\xfe\xff')) else 'utf-8-sig'
        try:
            try: text = raw.decode(encoding)
            except UnicodeDecodeError:
                if encoding=='utf-16': raise
                encoding='gb18030'; text=raw.decode(encoding)
        except UnicodeError:
            raise ValueError('文档文本编码无法识别，请保存为 UTF-8 后读取。') from None
        if any(ord(char)<32 and char not in '\t\r\n\f' for char in text):
            raise ValueError('文档包含二进制控制字符，不能作为文本读取。')
        result.update(encoding=encoding,total_chars_scope='text_file',
                      warning='按原文读取；不执行代码、脚本、HTML 或公式。编码为自动识别，字符偏移按解码后的全文计算。')
    elif extension=='.docx':
        from defusedxml import ElementTree as ET
        zip_check(path)
        with zipfile.ZipFile(path) as archive:
            info = archive.getinfo('word/document.xml')
            if info.file_size>32*1024*1024: raise ValueError('DOCX 正文 XML 过大，请拆分。')
            tree = ET.fromstring(archive.read(info),forbid_dtd=True)
        ns = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
        parts = []
        for paragraph in tree.iter(ns+'p'):
            pieces = []
            for node in paragraph.iter():
                if node.tag==ns+'t': pieces.append(node.text or '')
                elif node.tag==ns+'tab': pieces.append('\t')
                elif node.tag in (ns+'br',ns+'cr'): pieces.append('\n')
            parts.append(''.join(pieces))
        text = '\n'.join(parts)
        result['total_chars_scope'] = 'document_body'
    elif extension=='.pdf':
        from pypdf import PdfReader
        reader = PdfReader(path)
        if reader.is_encrypted: raise ValueError('PDF 已加密，请先解密。')
        total = len(reader.pages)
        start = options['page_start']
        if start>total: raise ValueError('PDF 起始页超出总页数。')
        end = min(total,start+options['page_count']-1)
        parts,empty_pages = [],[]
        for number in range(start,end+1):
            page = reader.pages[number-1]
            content = page.get_contents()
            if content and len(content.get_data())>10*1024*1024:
                raise ValueError('PDF 单页内容过于复杂，请拆分或转换为文本。')
            body = page.extract_text() or ''
            if not body.strip(): empty_pages.append(number)
            parts.append(f'[第 {number} 页]\n'+body)
        text = '\n\n'.join(parts)
        result.update(total_pages=total,page_start=start,page_end=end,next_page=end+1 if end<total else None,
                      empty_text_pages=empty_pages,total_chars_scope='selected_pages')
        if empty_pages: result['warning'] += ' 部分页没有可提取文字；扫描页需 OCR 或作为图片提供。'
    else:
        raise ValueError('文档类型不支持，只接受已知文本后缀、PDF 和 DOCX。')
    offset,maximum = options['offset'],options['max_chars']
    if offset>len(text): raise ValueError('字符偏移超出可提取文字范围。')
    extracted = text[offset:offset+maximum]
    def page(length):
        end = offset+length
        return {**result,'text':extracted[:length],'offset':offset,'total_chars':len(text),'returned_chars':length,
                'has_more':end<len(text),'next_offset':end if end<len(text) else None}
    result = page(len(extracted))
    if len(json.dumps(result,ensure_ascii=False))>35000:
        # JSON escaping can double ordinary quotes/backslashes. Keep a usable
        # next offset instead of rejecting an otherwise valid long text file.
        lower,upper = 0,len(extracted)
        while lower<upper:
            middle=(lower+upper+1)//2
            if len(json.dumps(page(middle),ensure_ascii=False))<=35000: lower=middle
            else: upper=middle-1
        result=page(lower); result['output_limited']=True
    if not text.strip(): result['warning'] += ' 未发现可提取正文文字。'
    return result

def clean_value(value,cap):
    if isinstance(value,(datetime.datetime,datetime.date,datetime.time)): value = value.isoformat()
    if isinstance(value,float) and not math.isfinite(value): value = str(value)
    if not isinstance(value,(str,int,float,bool,type(None))): value = str(value)
    if isinstance(value,str) and len(value)>cap:
        return value[:cap]+' [单元格已截断]',True
    return value,False

def add_row(result,number,values,truncated_cells):
    row = {'row':number,'values':values}
    if truncated_cells: row['truncated_columns'] = truncated_cells
    candidate = {**result,'rows':result['rows']+[row]}
    if len(json.dumps(candidate,ensure_ascii=False))>35000:
        if not result['rows']: raise ValueError('单行内容过大，请减少读取列数。')
        result['output_limited'] = True
        return False
    result['rows'].append(row)
    return True

def read_table(path,name,options):
    is_csv = path.suffix.lower() in ('.csv','.tsv')
    if is_csv:
        raw = path.read_bytes()
        try:
            text = raw.decode('utf-16') if raw.startswith((b'\xff\xfe',b'\xfe\xff')) else raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            text = raw.decode('gb18030')
        if '\x00' in text: raise ValueError('表格文本包含二进制空字符。')
        csv.field_size_limit(1024*1024)
        title = 'TSV' if path.suffix.lower()=='.tsv' else 'CSV'
        if options.get('sheet') not in (None,title): raise ValueError('CSV/TSV 只有一个同名工作表。')
        reader = csv.reader(io.StringIO(text,newline=''),delimiter='\t' if title=='TSV' else ',')
        rows,total,columns = [],0,0
        start,count = options.get('start_row',1),options.get('max_rows',50)
        for total,row in enumerate(reader,1):
            columns = max(columns,len(row))
            if name=='table_read' and start<=total<start+count: rows.append((total,row))
        if name=='table_info':
            return {'format':title.lower(),'sheets':[{'name':title,'rows':total,'columns':columns}],
                    'dimensions_source':'parsed_csv','formula_policy':'所有字段按原始文字读取，不执行公式。'}
        if start>max(total,1): raise ValueError('起始行超出表格总行数。')
        first,width = options['start_column'],options['max_columns']
        cap = min(2000,max(80,25000//width))
        result = {'format':title.lower(),'sheet':title,'total_rows':total,'total_columns':columns,'start_row':start,
                  'start_column':first,'rows':[],'formula_policy':'CSV/TSV 原始文字；公式样式文本不会执行。'}
        for number,row in rows:
            values,cut = [],[]
            for column,value in enumerate(row[first-1:first-1+width],first):
                value,truncated = clean_value(value,cap); values.append(value)
                if truncated: cut.append(column)
            if not add_row(result,number,values,cut): break
        return finish_rows(result,options,total)
    from openpyxl import load_workbook
    zip_check(path)
    books = []
    try:
        formula_book = load_workbook(path,read_only=True,data_only=False,keep_links=False,keep_vba=False)
        books.append(formula_book)
        dimension_note = 'XLSX 尺寸来自文件声明，可能不准确；本工具不重新计算公式。'
        if name=='table_info':
            sheets = [{'name':ws.title,'rows':ws.max_row,'columns':ws.max_column} for ws in formula_book.worksheets[:128]]
            return {'format':'xlsx','sheets':sheets,'sheet_count':len(formula_book.sheetnames),
                    'sheets_truncated':len(formula_book.sheetnames)>128,'dimensions_source':'workbook_metadata',
                    'warning':dimension_note,'formula_policy':'原公式与文件中保存的缓存值分开显示；不执行公式、宏或外链。'}
        title = options.get('sheet') or formula_book.sheetnames[0]
        if title not in formula_book.sheetnames: raise ValueError('XLSX 工作表名称不存在，请先调用 table_info。')
        value_book = load_workbook(path,read_only=True,data_only=True,keep_links=False,keep_vba=False); books.append(value_book)
        fs,vs = formula_book[title],value_book[title]
        declared_rows,declared_columns = fs.max_row,fs.max_column
        fs.reset_dimensions(); vs.reset_dimensions()
        start,count,first,width = (options[key] for key in ('start_row','max_rows','start_column','max_columns'))
        cap = min(2000,max(80,12000//width))
        kwargs = {'min_row':start,'max_row':start+count,'min_col':first,'max_col':min(16384,first+width-1)}
        result = {'format':'xlsx','sheet':title,'total_rows':declared_rows,'total_columns':declared_columns,
                  'dimensions_source':'workbook_metadata','start_row':start,'start_column':first,'rows':[],
                  'warning':dimension_note,'formula_policy':'公式不执行；cached_value 是上次保存的缓存，可能陈旧。null 表示没有可用缓存。'}
        extra,scanned = False,start-1
        for number,(formula_row,value_row) in enumerate(zip(fs.iter_rows(**kwargs),vs.iter_rows(**kwargs)),start):
            if number>=start+count:
                extra = any(cell.value is not None for cell in formula_row); break
            scanned = number
            values,cut = [],[]
            for column,(formula_cell,value_cell) in enumerate(zip(formula_row,value_row),first):
                value,truncated = clean_value(value_cell.value,cap)
                if formula_cell.data_type=='f':
                    original = formula_cell.value
                    if not isinstance(original,str): original = getattr(original,'text',None) or '[Excel 特殊公式；本工具未计算]'
                    expression,short = clean_value(original,cap)
                    value = {'formula':expression,'cached_value':value,'cache_available':value_cell.value is not None,'not_evaluated':True}
                    truncated = truncated or short
                values.append(value)
                if truncated: cut.append(column)
            if not add_row(result,number,values,cut): break
        while result['rows'] and all(value is None for value in result['rows'][-1]['values']): result['rows'].pop()
        result = finish_rows(result,options,declared_rows or 0)
        result['has_more_rows'] = result['has_more_rows'] or extra
        result['scanned_through_row'] = scanned
        if result['has_more_rows'] and not result.get('output_limited'):
            result['next_row'] = max(start+count,scanned+1)
        return result
    finally:
        for book in books: book.close()

def finish_rows(result,options,total):
    end = result['rows'][-1]['row'] if result['rows'] else options['start_row']-1
    more = end<total or result.get('output_limited',False)
    result.update(returned_rows=len(result['rows']),end_row=end,has_more_rows=more,next_row=end+1 if more else None,
                  next_column=options['start_column']+options['max_columns'] if options['start_column']+options['max_columns']<= (result.get('total_columns') or 0) else None)
    return result

def main():
    if len(sys.argv) > 2:
        raise ValueError('文档解析依赖参数无效。')
    vendor=None
    if len(sys.argv) == 2:
        vendor = Path(sys.argv[1])
        if not vendor.is_absolute() or not vendor.is_dir():
            raise ValueError('文档解析依赖目录无效。')
    os.environ['OPENPYXL_LXML'] = 'False'
    os.environ['OPENPYXL_DEFUSEDXML'] = 'True'
    limit_memory()
    socket.socket.connect = denied_network
    socket.socket.connect_ex = denied_network
    socket.socket.sendto = denied_network
    socket.create_connection = denied_network
    raw = sys.stdin.buffer.read(262145)
    if len(raw)>262144: raise ValueError('解析参数过大。')
    request = json.loads(raw.decode('utf-8'))
    if vendor is not None:install_dependencies(vendor,request.get('dependency_sources'))
    path = Path(request['path'])
    if vendor is None and path.suffix.lower() in ('.pdf','.docx','.xlsx'):
        raise ValueError('文档解析需要已核验的依赖目录。')
    if not path.is_file() or not 0<path.stat().st_size<=200*1024*1024:
        raise ValueError('文件不存在、为空或超过 200 MiB。')
    if request['name']=='document_read': return read_document(path,request['options'])
    return read_table(path,request['name'],request['options'])

if __name__=='__main__':
    try:
        output = main()
        if len(json.dumps(output,ensure_ascii=False))>38000: raise ValueError('结果过大，请减小页码、字符或行列范围。')
    except ValueError as error:
        # Parser/library exceptions can contain filenames or document text.
        safe = str(error) if type(error) is ValueError and str(error).startswith(('本地','文档','DOCX','PDF','字符','表格','CSV','起始','单行','XLSX','文件','结果','不支持')) else '文件格式无法解析，请检查文件或缩小范围。'
        output = {'error':safe[:300]}
    except Exception:
        output = {'error':'文件格式无法解析或资源不足；未修改原件。'}
    sys.stdout.buffer.write(json.dumps(output,ensure_ascii=False,allow_nan=False).encode('utf-8'))
