"""Isolated PDF/DOCX text parser. stdout contains the extracted text as JSON."""
import json
from pathlib import Path
import sys
import zipfile
import xml.etree.ElementTree as ET


def parse(path):
    warning = '仅提取文字，页面图片、版式和批注可打开原文件查看'
    parts = []
    def add(text):
        if text:
            parts.append(text)
    if path.suffix.lower() == '.docx':
        with zipfile.ZipFile(path) as archive:
            info = archive.getinfo('word/document.xml')
            raw = archive.read(info)
            tree = ET.fromstring(raw)
            ns = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
            for paragraph in tree.iter(ns + 'p'):
                add(''.join(n.text or '' for n in paragraph.iter(ns + 't')))
    elif path.suffix.lower() == '.pdf':
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'vendor'))
        from pypdf import PdfReader
        reader = PdfReader(path)
        if reader.is_encrypted:
            raise ValueError('PDF 已加密，请先解密后添加。')
        for index, page in enumerate(reader.pages, 1):
            text = page.extract_text() or ''
            if text.strip():
                add(f'[第 {index} 页]\n{text}')
    else:
        raise ValueError('不支持的文档类型。')
    text = '\n'.join(parts)
    return {'text': text, 'warning': warning}


if __name__ == '__main__':
    try:
        result = parse(Path(sys.argv[1]))
    except ValueError as error:
        result = {'error': str(error)[:300]}
    except Exception:
        result = {'error': '文档无法解析，可能已加密、损坏或过于复杂。请转为文本或页面图片。'}
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode('utf-8'))
