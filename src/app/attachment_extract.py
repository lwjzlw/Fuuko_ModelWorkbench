"""Isolated PDF/DOCX text parser. stdout contains only a bounded JSON result."""
import json
import os
from pathlib import Path
import sys
import zipfile
import xml.etree.ElementTree as ET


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
    # Keep this job handle alive for the parser's entire process lifetime.


def parse(path):
    warning = '仅提取文字；不包含页面图片、版式或批注'
    parts, total = [], 0
    def add(text):
        nonlocal total
        if text:
            separator = 1 if parts else 0
            parts.append(text[:max(0, 20001 - total - separator)])
            total += len(parts[-1]) + separator
        return total > 20000
    if path.suffix.lower() == '.docx':
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > 5000 or sum(i.file_size for i in entries) > 40 * 1024 * 1024:
                raise ValueError('DOCX 解压后过大，请缩小文档。')
            info = archive.getinfo('word/document.xml')
            if info.file_size > 8 * 1024 * 1024:
                raise ValueError('DOCX 正文过大，请拆分文档。')
            raw = archive.read(info)
            if b'<!DOCTYPE' in raw or b'<!ENTITY' in raw:
                raise ValueError('文档含不支持的 XML 声明。')
            tree = ET.fromstring(raw)
            ns = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
            for paragraph in tree.iter(ns + 'p'):
                if add(''.join(n.text or '' for n in paragraph.iter(ns + 't'))): break
    elif path.suffix.lower() == '.pdf':
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'vendor'))
        from pypdf import PdfReader
        reader = PdfReader(path)
        if reader.is_encrypted:
            raise ValueError('PDF 已加密，请先解密后添加。')
        if len(reader.pages) > 200:
            raise ValueError('PDF 超过 200 页，请拆分后添加。')
        for index, page in enumerate(reader.pages, 1):
            content = page.get_contents()
            if content and len(content.get_data()) > 10 * 1024 * 1024:
                raise ValueError('PDF 单页内容过于复杂，请转为文本或页面图片。')
            text = page.extract_text() or ''
            if text.strip() and add(f'[第 {index} 页]\n{text}'): break
    else:
        raise ValueError('不支持的文档类型。')
    text = '\n'.join(parts)
    if total > 20000:
        # Keep an explicit non-whitespace overflow marker even when the final
        # separator falls exactly on the limit. Parent applies one common label.
        text += '\n[后续内容未包含]'
    return {'text': text, 'warning': warning}


if __name__ == '__main__':
    try:
        limit_memory()
        result = parse(Path(sys.argv[1]))
    except ValueError as error:
        result = {'error': str(error)[:300]}
    except Exception:
        result = {'error': '文档无法解析，可能已加密、损坏或过于复杂。请转为文本或页面图片。'}
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode('utf-8'))
