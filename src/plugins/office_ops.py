"""Office 读写执行器：由 plugin_office 在独立子进程里运行。

调用：python -I -S -B src/plugins/office_ops.py <依赖目录>...；stdin 收一个 JSON 请求
{op, src, out, options, images}，stdout 回一个 JSON 结果。路径已由宿主校验，图片只能用
宿主解析过的 images 映射。只解析/生成 DOCX、XLSX、PPTX：不执行宏、不联网、不启动其他程序。
写出后重新打开一次核对。
"""
from __future__ import annotations

import json
import re
import sys
import zipfile

# 依赖目录（vendor\office、vendor）由宿主作为参数传入。
for _folder in reversed(sys.argv[1:]):
    sys.path.insert(0, _folder)

CLIP = 200
MAX_ITEMS = 2000
LOSSY_XLSX_PARTS = ('xl/charts/', 'xl/drawings/', 'xl/pivotTables/', 'xl/pivotCache/', 'xl/media/',
                    'xl/slicers/', 'xl/externalLinks/', 'xl/timelines/', 'xl/vbaProject.bin')


class OpError(ValueError):
    """Shown to the model as-is."""


def _clip(text, limit=CLIP):
    text = text or ''
    return text if len(text) <= limit else text[:limit] + '…'


def _int(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise OpError(f'{name} 须是 {low}–{high} 之间的整数。')
    return value


def _list(value, name, limit=MAX_ITEMS):
    if not isinstance(value, list) or not value or len(value) > limit:
        raise OpError(f'{name} 须是 1–{limit} 项的数组。')
    return value


def _ops(options):
    rows = _list(options.get('operations'), 'operations', 200)
    for number, op in enumerate(rows, 1):
        if not isinstance(op, dict) or not isinstance(op.get('op'), str):
            raise OpError(f'第 {number} 个操作缺少 op。')
    return rows


def _find_replace(op):
    find, repl = op.get('find'), op.get('replace', '')
    if not isinstance(find, str) or not find or not isinstance(repl, str):
        raise OpError('replace_text 需要非空 find 和字符串 replace。')
    count = op.get('count')
    if count is not None:
        _int(count, 'count', 1, 100000)
    return find, repl, count


def _image(value, images):
    if not isinstance(value, str) or value not in images:
        raise OpError('图片路径未通过宿主校验：' + _clip(str(value), 120))
    return images[value]


def _replace_runs(paragraph, find, repl, budget=None):
    """在段落的 run 序列里替换。跨 run 的匹配把替换文字放进首个 run，保留其格式。"""
    if paragraph._p.tag == '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p':
        return _docx_replace_text_nodes(paragraph, find, repl, budget)
    done, start = 0, 0
    while budget is None or done < budget:
        runs = list(paragraph.runs)
        texts = [run.text for run in runs]
        index = ''.join(texts).find(find, start)
        if index < 0:
            break
        end = index + len(find)
        cursor, first, last = 0, None, None
        for number, text in enumerate(texts):
            if first is None and index < cursor + len(text):
                first = (number, index - cursor)
            if first is not None and end <= cursor + len(text):
                last = (number, end - cursor)
                break
            cursor += len(text)
        if first is None or last is None:
            break
        (a, a_off), (b, b_off) = first, last
        if a == b:
            runs[a].text = texts[a][:a_off] + repl + texts[a][b_off:]
        else:
            runs[a].text = texts[a][:a_off] + repl
            for middle in range(a + 1, b):
                runs[middle].text = ''
            runs[b].text = texts[b][b_off:]
        done += 1
        start = index + len(repl)
    return done


def _docx_text_nodes(paragraph):
    """Return only visible run text; never treat drawing/field XML as replaceable text."""
    from docx.oxml.ns import qn
    text_tags = {qn('w:t'), qn('w:tab'), qn('w:ptab'), qn('w:br'), qn('w:cr'), qn('w:noBreakHyphen')}
    # Runs inside hyperlinks are visible paragraph text too. Descendant runs in
    # text boxes or field instructions must not be flattened into this paragraph.
    runs = paragraph._p.xpath('./w:r | ./w:hyperlink/w:r')
    return [(child, str(child)) for run in runs for child in run
            if child.tag in text_tags and str(child)]


def _docx_set_text_node(node, text):
    """Replace one textual leaf, retaining all other run children and its rPr."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    if node.tag == qn('w:t') and not any(char in text for char in '\t\r\n'):
        node.text = text
        node.set(qn('xml:space'), 'preserve')
        return
    parent = node.getparent()
    position = parent.index(node)
    parent.remove(node)
    for piece in re.split(r'(\t|\r\n|\r|\n)', text):
        if not piece:
            continue
        replacement = OxmlElement('w:tab' if piece == '\t' else 'w:br' if piece in ('\r', '\n', '\r\n') else 'w:t')
        if replacement.tag == qn('w:t'):
            replacement.text = piece
            replacement.set(qn('xml:space'), 'preserve')
        parent.insert(position, replacement)
        position += 1


def _docx_replace_text_nodes(paragraph, find, repl, budget):
    """Edit matched text nodes, leaving pictures, fields, bookmarks and run styles intact."""
    # Word text nodes expose each line break as LF. Keep the search cursor in
    # those same visible-text units after inserting CRLF or CR replacements.
    repl = repl.replace('\r\n', '\n').replace('\r', '\n')
    done, start = 0, 0
    while budget is None or done < budget:
        nodes = _docx_text_nodes(paragraph)
        index = ''.join(text for _, text in nodes).find(find, start)
        if index < 0:
            break
        end, cursor, first, last = index + len(find), 0, None, None
        for number, (_, text) in enumerate(nodes):
            if first is None and index < cursor + len(text):
                first = (number, index - cursor)
            if first is not None and end <= cursor + len(text):
                last = (number, end - cursor)
                break
            cursor += len(text)
        if first is None or last is None:
            break
        (a, a_offset), (b, b_offset) = first, last
        if a == b:
            _docx_set_text_node(nodes[a][0], nodes[a][1][:a_offset] + repl + nodes[a][1][b_offset:])
        else:
            _docx_set_text_node(nodes[a][0], nodes[a][1][:a_offset] + repl)
            for middle in range(a + 1, b):
                _docx_set_text_node(nodes[middle][0], '')
            _docx_set_text_node(nodes[b][0], nodes[b][1][b_offset:])
        done += 1
        start = index + len(repl)
    return done


def _inline(paragraph, text):
    """写入文字，支持 **粗体** 与 *斜体* 两种行内标记；兼容 python-docx 与 python-pptx 的段落。"""
    for piece in re.split(r'(\*\*[^*\n]+\*\*|\*[^*\n]+\*)', text or ''):
        if not piece:
            continue
        bold = len(piece) > 4 and piece.startswith('**') and piece.endswith('**')
        italic = not bold and len(piece) > 2 and piece.startswith('*') and piece.endswith('*')
        run = paragraph.add_run()  # pptx 的 add_run 不收文字参数
        run.text = piece[2:-2] if bold else piece[1:-1] if italic else piece
        target = run.font if hasattr(run, 'font') and not hasattr(run, 'bold') else run
        if bold:
            target.bold = True
        if italic:
            target.italic = True


# ======================================================================== DOCX
def _docx_all_paragraphs(document):
    seen_paragraphs, seen_cells = set(), set()

    def paragraphs(items):
        for paragraph in items:
            if paragraph._p not in seen_paragraphs:
                seen_paragraphs.add(paragraph._p)
                yield paragraph

    def cells(tables):
        for table in tables:
            for row in table.rows:
                for cell in row.cells:
                    if cell._tc in seen_cells:
                        continue
                    seen_cells.add(cell._tc)
                    yield from paragraphs(cell.paragraphs)
                    yield from cells(cell.tables)
    yield from paragraphs(document.paragraphs)
    yield from cells(document.tables)
    for section in document.sections:
        for part in (section.header, section.footer, section.first_page_header,
                     section.first_page_footer, section.even_page_header, section.even_page_footer):
            if not part.is_linked_to_previous:
                yield from paragraphs(part.paragraphs)
                yield from cells(part.tables)


def _docx_set_paragraph_text(paragraph, text):
    # Whole-paragraph replacement cannot safely retain field/track-change
    # semantics. Reject these before saving rather than stripping their XML.
    if paragraph._p.xpath('.//w:fldChar | .//w:instrText | .//w:fldSimple | .//w:sdt | .//w:ins | .//w:del'):
        raise OpError('该段落包含域、内容控件或修订，不能安全整段改写；请改用局部 replace_text 或在 Word 中编辑。')
    nodes = _docx_text_nodes(paragraph)
    if not nodes:
        paragraph.add_run(text)
        return
    _docx_set_text_node(nodes[0][0], text)
    for node, _ in nodes[1:]:
        _docx_set_text_node(node, '')


def _docx_blocks(document, blocks, images, anchor=None):
    """写入块；给 anchor（段落元素）时依次插在其后。返回写入块数。"""
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
    from docx.shared import Cm, Pt
    aligns = {'left': WD_ALIGN_PARAGRAPH.LEFT, 'center': WD_ALIGN_PARAGRAPH.CENTER,
              'right': WD_ALIGN_PARAGRAPH.RIGHT, 'justify': WD_ALIGN_PARAGRAPH.JUSTIFY}
    state = {'anchor': anchor}

    def place(element):
        if state['anchor'] is not None:
            state['anchor'].addnext(element)
            state['anchor'] = element

    def known_style(name):
        try:
            document.styles[name]
            return name
        except KeyError:
            return None

    def paragraph(text='', style=None):
        item = document.add_paragraph(style=known_style(style) if style else None)
        place(item._p)
        _inline(item, text)
        return item

    for number, block in enumerate(_list(blocks, 'blocks'), 1):
        if not isinstance(block, dict) or not isinstance(block.get('type'), str):
            raise OpError(f'第 {number} 个块缺少 type。')
        kind = block['type']
        if kind == 'heading':
            item = document.add_heading('', level=_int(block.get('level', 1), 'level', 0, 9))
            place(item._p)
            _inline(item, str(block.get('text', '')))
        elif kind == 'paragraph':
            item = paragraph(str(block.get('text', '')), block.get('style'))
            if block.get('align') in aligns:
                item.alignment = aligns[block['align']]
            size = block.get('size')
            for run in item.runs:
                if type(size) in (int, float) and 6 <= size <= 96:
                    run.font.size = Pt(size)
                if block.get('bold') is True:
                    run.bold = True
        elif kind in ('bullets', 'numbered'):
            style = 'List Bullet' if kind == 'bullets' else 'List Number'
            for text in _list(block.get('items'), f'第 {number} 个块的 items'):
                paragraph(str(text), style)
        elif kind == 'table':
            rows = _list(block.get('rows'), f'第 {number} 个块的 rows', 1000)
            if not all(isinstance(row, list) for row in rows):
                raise OpError('table.rows 须是二维数组。')
            width = max(len(row) for row in rows)
            if not 1 <= width <= 63:
                raise OpError('表格列数须在 1–63 之间。')
            table = document.add_table(rows=len(rows), cols=width)
            style = known_style(block.get('style') or 'Table Grid')
            if style:
                table.style = style
            for r, row in enumerate(rows):
                for c in range(width):
                    value = row[c] if c < len(row) else None
                    table.cell(r, c).text = '' if value is None else str(value)
            if block.get('header', True):
                for cell in table.rows[0].cells:
                    for run in cell.paragraphs[0].runs:
                        run.bold = True
            place(table._tbl)
        elif kind == 'page_break':
            paragraph().add_run().add_break(WD_BREAK.PAGE)
        elif kind == 'image':
            item = paragraph()
            width = block.get('width_cm')
            item.add_run().add_picture(_image(block.get('path'), images),
                                       width=Cm(width) if type(width) in (int, float) and 0.5 <= width <= 50 else None)
            item.alignment = aligns.get(block.get('align'), WD_ALIGN_PARAGRAPH.CENTER)
            if block.get('caption'):
                paragraph(str(block['caption']), 'Caption').alignment = item.alignment
        else:
            raise OpError(f'未知块类型 {kind!r}；可用 heading/paragraph/bullets/numbered/table/page_break/image。')
    return len(blocks)


def docx_inspect(src, options):
    import docx
    document = docx.Document(src)
    paragraphs = document.paragraphs
    start = _int(options.get('start', 0), 'start', 0, 10 ** 6)
    limit = _int(options.get('limit', 100), 'limit', 1, 300)
    table_index = _int(options.get('table_index', 0), 'table_index', 0, max(0, len(document.tables) - 1))
    row_start = _int(options.get('table_row_start', 0), 'table_row_start', 0, 10 ** 6)
    row_limit = _int(options.get('table_row_limit', 10), 'table_row_limit', 1, 100)
    column_start = _int(options.get('table_column_start', 0), 'table_column_start', 0, 10 ** 6)
    column_limit = _int(options.get('table_column_limit', 10), 'table_column_limit', 1, 63)
    core = document.core_properties
    result = {'kind': 'docx', 'paragraph_count': len(paragraphs), 'start': start,
              'next_start': None, 'paragraphs': [], 'table_count': len(document.tables), 'tables': [],
              'sections': len(document.sections), 'title': _clip(core.title, 500), 'author': _clip(core.author, 500),
              'table_next_row': None, 'table_next_column': None, 'table_next_index': None,
              'next_table_page': None, 'output_limited': False}
    # Stay below the host's 60K-character envelope, including its path/hash/notice.
    # Even four-byte Unicode text within this budget stays below the runner's
    # 400K-byte stdout cap. Reserve half for a table window when one is present.
    budget = 45000
    paragraph_budget = 20000 if document.tables else budget

    def size():
        return len(json.dumps(result, ensure_ascii=False))

    for index, paragraph in enumerate(paragraphs[start:start + limit], start):
        row = {'index': index, 'style': _clip(paragraph.style.name, 200) if paragraph.style is not None else '',
               'text': _clip(paragraph.text)}
        result['paragraphs'].append(row)
        if size() > paragraph_budget:
            result['paragraphs'].pop()
            result['output_limited'] = True
            break
    paragraph_end = start + len(result['paragraphs'])
    result['next_start'] = paragraph_end if paragraph_end < len(paragraphs) else None
    if document.tables:
        table = document.tables[table_index]
        total_rows, total_columns = len(table.rows), len(table.columns)
        if row_start > total_rows or column_start > total_columns:
            raise OpError('表格读取起点超过范围；请先从 table_row_start=0、table_column_start=0 查看总数。')
        column_end = min(total_columns, column_start + column_limit)
        shown = {'index': table_index, 'row_count': total_rows, 'columns': total_columns,
                 'row_start': row_start, 'column_start': column_start, 'rows': []}
        result['tables'].append(shown)
        # Reserve table space independently of the paragraph page. A row band
        # must have the same height on every column page, even when later
        # columns contain longer or more heavily JSON-escaped cell text.
        table_budget = budget - paragraph_budget - 1500
        table_size = 0
        window_width = min(column_limit, total_columns)
        for row in list(table.rows)[row_start:row_start + row_limit]:
            cells = row.cells
            omitted = row.grid_cols_before
            values = [_clip(cells[column - omitted].text, 60)
                      if omitted <= column < omitted + len(cells) else None
                      for column in range(total_columns)]
            lengths = [len(json.dumps(value, ensure_ascii=False)) for value in values]
            # A sliding maximum covers any valid column start, including the
            # shorter final page. Include list brackets and JSON separators.
            window_size = sum(lengths[:window_width])
            largest_window = window_size
            for column in range(window_width, total_columns):
                window_size += lengths[column] - lengths[column - window_width]
                largest_window = max(largest_window, window_size)
            row_size = largest_window + 2 * window_width + 2
            if table_size + row_size > table_budget:
                result['output_limited'] = True
                break
            table_size += row_size
            shown['rows'].append(values[column_start:column_end])
        row_end = row_start + len(shown['rows'])
        result['table_next_row'] = row_end if row_end < total_rows else None
        result['table_next_column'] = column_end if column_end < total_columns else None
        result['table_next_index'] = table_index + 1 if table_index + 1 < len(document.tables) else None
        next_page = None
        if result['table_next_column'] is not None and shown['rows']:
            next_page = {'table_index': table_index, 'table_row_start': row_start,
                         'table_row_limit': len(shown['rows']), 'table_column_start': column_end,
                         'table_column_limit': column_limit}
        elif result['table_next_row'] is not None:
            next_page = {'table_index': table_index, 'table_row_start': row_end,
                         'table_row_limit': row_limit, 'table_column_start': 0,
                         'table_column_limit': column_limit}
        elif result['table_next_index'] is not None:
            next_page = {'table_index': table_index + 1, 'table_row_start': 0,
                         'table_row_limit': row_limit, 'table_column_start': 0,
                         'table_column_limit': column_limit}
        result['next_table_page'] = next_page
    return result


def docx_create(out, options, images):
    import docx
    document = docx.Document()
    if options.get('title'):
        document.core_properties.title = str(options['title'])[:200]
    count = _docx_blocks(document, options.get('blocks'), images)
    document.save(out)
    return {'blocks_written': count}


def docx_edit(src, out, options, images):
    import docx
    document = docx.Document(src)
    report = []
    for op in _ops(options):
        name = op['op']
        paragraphs = document.paragraphs
        last = len(paragraphs) - 1
        if name == 'replace_text':
            find, repl, budget = _find_replace(op)
            total = 0
            for paragraph in _docx_all_paragraphs(document):
                if budget is not None and total >= budget:
                    break
                total += _replace_runs(paragraph, find, repl, None if budget is None else budget - total)
            report.append({'op': name, 'replaced': total})
        elif name == 'append':
            report.append({'op': name, 'blocks': _docx_blocks(document, op.get('blocks'), images)})
        elif name == 'insert_after':
            index = _int(op.get('index'), 'index', -1, last)
            if index >= 0:
                written = _docx_blocks(document, op.get('blocks'), images, paragraphs[index]._p)
            else:
                # -1：插到文档最前面。临时占位段落写完即删。
                holder = paragraphs[0].insert_paragraph_before('') if paragraphs else document.add_paragraph()
                written = _docx_blocks(document, op.get('blocks'), images, holder._p)
                holder._p.getparent().remove(holder._p)
            report.append({'op': name, 'index': index, 'blocks': written})
        elif name == 'set_paragraph':
            index = _int(op.get('index'), 'index', 0, last)
            item = paragraphs[index]
            if 'text' in op:
                _docx_set_paragraph_text(item, str(op['text']))
            if op.get('style'):
                try:
                    item.style = document.styles[op['style']]
                except KeyError:
                    raise OpError('文档里没有样式 ' + _clip(str(op['style']), 60)) from None
            report.append({'op': name, 'index': index})
        elif name == 'delete_paragraphs':
            first = _int(op.get('start'), 'start', 0, last)
            end = _int(op.get('end', first), 'end', first, last)
            for item in paragraphs[first:end + 1]:
                item._p.getparent().remove(item._p)
            report.append({'op': name, 'deleted': end - first + 1})
        elif name == 'set_cell':
            tables = document.tables
            if not tables:
                raise OpError('文档里没有表格。')
            table = tables[_int(op.get('table'), 'table', 0, len(tables) - 1)]
            cell = table.cell(_int(op.get('row'), 'row', 0, len(table.rows) - 1),
                              _int(op.get('column'), 'column', 0, len(table.columns) - 1))
            cell.text = str(op.get('text', ''))
            report.append({'op': name})
        elif name == 'set_properties':
            core = document.core_properties
            for field in ('title', 'author', 'subject', 'keywords'):
                if field in op:
                    setattr(core, field, str(op[field])[:500])
            report.append({'op': name})
        else:
            raise OpError(f'未知 DOCX 操作 {name!r}；可用 replace_text/append/insert_after/set_paragraph/'
                          'delete_paragraphs/set_cell/set_properties。')
    document.save(out)
    return {'operations': report}


def docx_verify(out):
    import docx
    document = docx.Document(out)
    return {'paragraphs': len(document.paragraphs), 'tables': len(document.tables)}


# ======================================================================== XLSX
def _lossy_parts(path):
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
    return sorted({prefix.rstrip('/') for prefix in LOSSY_XLSX_PARTS for name in names if name.startswith(prefix)})


def _cell_value(value):
    if value is None or type(value) in (int, float, bool):
        return value
    return str(value)


def _shown(value):
    return value.isoformat() if hasattr(value, 'isoformat') else _cell_value(value)


def _xlsx_fill(sheet, rows, start_row=1, start_column=1):
    for r, row in enumerate(_list(rows, 'rows', 100000)):
        if not isinstance(row, list) or len(row) > 16384:
            raise OpError('rows 须是二维数组，单行最多 16384 列。')
        for c, value in enumerate(row):
            # Worksheet.cell(value=None) means "do not assign", not "clear".
            sheet.cell(row=start_row + r, column=start_column + c).value = _cell_value(value)
    return len(rows)


def _xlsx_format(sheet, spec):
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    header = spec.get('header', True)
    if header and sheet.max_row >= 1:
        for cell in sheet[1]:
            cell.font = Font(bold=True)
            cell.fill = PatternFill('solid', fgColor='DDEBF7')
    widths = spec.get('column_widths')
    if isinstance(widths, list):
        for index, width in enumerate(widths[:16384], 1):
            if type(width) in (int, float) and 1 <= width <= 255:
                sheet.column_dimensions[get_column_letter(index)].width = width
    elif spec.get('auto_width', True):
        for column in sheet.iter_cols(min_row=1, max_row=min(sheet.max_row, 200)):
            longest = max((len(str(c.value)) for c in column
                           if c.value is not None and not str(c.value).startswith('=')), default=0)
            if longest:
                sheet.column_dimensions[column[0].column_letter].width = min(60, max(8, longest * 1.2 + 2))
    if isinstance(spec.get('freeze'), str):
        sheet.freeze_panes = spec['freeze']
    if spec.get('autofilter') is True and sheet.max_row > 1:
        sheet.auto_filter.ref = sheet.dimensions
    formats = spec.get('number_formats')
    if isinstance(formats, dict):
        for column, pattern in formats.items():
            if isinstance(column, str) and re.fullmatch(r'[A-Za-z]{1,3}', column) and isinstance(pattern, str):
                for cell in sheet[column.upper()][1 if header else 0:]:
                    cell.number_format = pattern


def _sheet(workbook, name):
    if name is None:
        return workbook.active
    if name not in workbook.sheetnames:
        raise OpError('没有工作表 ' + _clip(str(name), 60) + '；现有：' + ', '.join(workbook.sheetnames[:30]))
    return workbook[name]


def _xlsx_risk_members(path):
    with zipfile.ZipFile(path) as archive:
        return {name for name in archive.namelist()
                if any(name.startswith(prefix) for prefix in LOSSY_XLSX_PARTS)}


def _rename_sheet_operand(value, old, new):
    """Rewrite an actual RANGE token, never a string literal or external link."""
    from openpyxl.utils.cell import quote_sheetname
    if '!' not in value:
        return value
    if value.count('!') != 1:
        raise OpError('工作簿含暂不支持的多重工作表引用，未改名；请用 Excel 处理该公式。')
    qualifier, reference = value.split('!', 1)
    prefix = '@' if qualifier.startswith('@') else ''
    qualifier = qualifier[len(prefix):]
    if qualifier.startswith("'"):
        if not re.fullmatch(r"'(?:[^']|'')*'", qualifier):
            raise OpError('工作簿含暂不支持的工作表引用写法，未改名。')
        title = qualifier[1:-1].replace("''", "'")
    else:
        if not qualifier or "'" in qualifier or any(c.isspace() for c in qualifier):
            raise OpError('工作簿含暂不支持的工作表引用写法，未改名。')
        title = qualifier
    # Brackets belong to an external workbook qualifier, not the current file.
    if '[' in title or ']' in title:
        return value
    titles = title.split(':')  # A sheet name itself cannot contain a colon.
    if not reference or len(titles) > 2 or not all(titles):
        raise OpError('工作簿含暂不支持的工作表范围引用，未改名。')
    updated = [new if part.casefold() == old.casefold() else part for part in titles]
    if updated == titles:
        return value
    return prefix + quote_sheetname(':'.join(updated)) + '!' + reference


def _rename_sheet_formula(value, old, new):
    """Tokenize formula-bearing fields; reject dynamic or unknown syntax."""
    from openpyxl.formula import Tokenizer
    from openpyxl.formula.tokenizer import TokenizerError
    if value is None or value == '':
        return value
    if not isinstance(value, str):
        raise OpError('工作簿含暂不支持的数组/数据表公式，未改名；请用 Excel 处理。')
    equals = value.startswith('=')
    try:
        tokens = Tokenizer(value if equals else '=' + value)
    except (TokenizerError, IndexError, ValueError):
        raise OpError('工作簿含无法可靠解析的公式，未改名；请用 Excel 处理。') from None
    changed = False
    for token in tokens.items:
        if token.type == 'FUNC' and token.subtype == 'OPEN':
            # Tokenizer includes implicit-intersection @ in the function token.
            function = token.value[:-1].rsplit('.', 1)[-1].lstrip('@').upper()
            if function in ('INDIRECT', 'ADDRESS', 'HYPERLINK'):
                raise OpError('工作簿含动态引用函数 ' + function + '，无法安全更新文字形式的目标，未改名。')
        if token.type == 'OPERAND' and token.subtype == 'RANGE':
            updated = _rename_sheet_operand(token.value, old, new)
            changed = changed or updated != token.value
            token.value = updated
    if not changed:
        return value
    rendered = tokens.render()
    return rendered if equals else rendered[1:]


def _xlsx_rename_sheet(workbook, sheet, title, source, risks):
    """Plan every supported reference update before changing workbook state."""
    if (not isinstance(title, str) or not 1 <= len(title) <= 31
            or re.search(r'[\\/*?:\[\]\x00-\x1f]', title)
            or title.startswith("'") or title.endswith("'")):
        raise OpError('rename_sheet.name 须是1–31字的有效工作表名。')
    if any(other is not sheet and other.title.casefold() == title.casefold() for other in workbook.worksheets):
        raise OpError('rename_sheet 需要不重复的 name（工作表名不区分大小写）。')
    if sheet.title == title:
        return 0
    if risks:
        raise OpError('工作簿含图表、透视表或其他复杂依赖，暂不能保证改名后引用完整，未改名；'
                      'allow_lossy 不会跳过公式引用保护。')
    # Extension payloads can hold formula-bearing features not represented in
    # openpyxl's object model; do not claim a safe rename after dropping them.
    with zipfile.ZipFile(source) as archive:
        for name in archive.namelist():
            if name.startswith(('xl/worksheets/', 'xl/tables/')) or name == 'xl/workbook.xml':
                if name.endswith('.xml') and re.search(br'<(?:[\w.-]+:)?extLst(?:\s|>)', archive.read(name)):
                    raise OpError('工作簿含暂不支持的扩展依赖，未改名；请用 Excel 处理。')
    old = sheet.title
    changes = []

    def plan(owner, field, value):
        updated = _rename_sheet_formula(value, old, title)
        if updated != value:
            changes.append((owner, field, updated))

    for name in workbook.defined_names.values():
        plan(name, 'attr_text', name.attr_text)
    for current in workbook.worksheets:
        for name in current.defined_names.values():
            plan(name, 'attr_text', name.attr_text)
        # Only stored cells: avoid materializing a sparse sheet's whole bounds.
        for cell in list(current._cells.values()):
            if cell.data_type == 'f':
                plan(cell, 'value', cell.value)
            hyperlink = cell.hyperlink
            if hyperlink is not None:
                if hyperlink.location:
                    updated = _rename_sheet_operand(hyperlink.location, old, title)
                    if updated != hyperlink.location:
                        changes.append((hyperlink, 'location', updated))
                if hyperlink.target and hyperlink.target.startswith('#'):
                    updated = '#' + _rename_sheet_operand(hyperlink.target[1:], old, title)
                    if updated != hyperlink.target:
                        changes.append((hyperlink, 'target', updated))
        for validation in current.data_validations.dataValidation:
            for field in ('formula1', 'formula2'):
                plan(validation, field, getattr(validation, field))
        for rules in current.conditional_formatting._cf_rules.values():
            for rule in rules:
                formulas = [_rename_sheet_formula(value, old, title) for value in rule.formula]
                if formulas != list(rule.formula):
                    changes.append((rule, 'formula', formulas))
                for field in ('colorScale', 'dataBar', 'iconSet'):
                    config = getattr(rule, field)
                    if config is not None:
                        for point in config.cfvo:
                            if point.type == 'formula':
                                plan(point, 'val', point.val)
        for table in current.tables.values():
            for column in table.tableColumns:
                for field in ('calculatedColumnFormula', 'totalsRowFormula'):
                    formula = getattr(column, field)
                    if formula is not None:
                        if formula.array:
                            raise OpError('工作簿含暂不支持的表格数组公式，未改名。')
                        plan(formula, 'attr_text', formula.attr_text)
    if old.casefold() == title.casefold():
        # openpyxl sees this sheet's old spelling as a duplicate and otherwise
        # changes a case-only rename to e.g. "data1". The temporary name is
        # purely in-memory and is never saved or placed into any formula.
        occupied = {item.title.casefold() for item in workbook.worksheets}
        suffix = 1
        while ('_MW_RENAME_' + str(suffix)).casefold() in occupied:
            suffix += 1
        sheet.title = '_MW_RENAME_' + str(suffix)
    sheet.title = title
    if sheet.title != title:
        raise OpError('工作表名称发生意外变化，未写入；请重新检查名称。')
    for owner, field, value in changes:
        setattr(owner, field, value)
    return len(changes)


def xlsx_inspect(src, options):
    import openpyxl
    formulas = openpyxl.load_workbook(src, read_only=True, data_only=False)
    values = openpyxl.load_workbook(src, read_only=True, data_only=True)
    try:
        sheets = [{'name': s.title, 'max_row': s.max_row, 'max_column': s.max_column} for s in formulas.worksheets]
        name = options.get('sheet') or formulas.sheetnames[0]
        if name not in formulas.sheetnames:
            raise OpError('没有工作表 ' + _clip(str(name), 60))
        start = _int(options.get('start', 1), 'start', 1, 1048576)
        limit = _int(options.get('limit', 20), 'limit', 1, 200)
        width = _int(options.get('columns', 20), 'columns', 1, 100)
        rows = []
        window = dict(min_row=start, max_row=start + limit - 1, max_col=width)
        for raw, cached in zip(formulas[name].iter_rows(**window), values[name].iter_rows(**window)):
            line = []
            for f, v in zip(raw, cached):
                if isinstance(f.value, str) and f.value.startswith('='):
                    line.append({'formula': f.value, 'cached': _shown(v.value)})
                else:
                    line.append(_shown(f.value))
            while line and line[-1] is None:
                line.pop()
            rows.append(line)
    finally:
        formulas.close()
        values.close()
    return {'kind': 'xlsx', 'sheets': sheets, 'sheet': name, 'start_row': start, 'rows': rows,
            'unsupported_parts': _lossy_parts(src)}


def xlsx_create(out, options, images):
    import openpyxl
    workbook = openpyxl.Workbook()
    workbook.remove(workbook.active)
    for number, spec in enumerate(_list(options.get('sheets'), 'sheets', 100), 1):
        if not isinstance(spec, dict):
            raise OpError(f'第 {number} 个工作表须是对象。')
        sheet = workbook.create_sheet(str(spec.get('name') or f'Sheet{number}')[:31])
        if spec.get('rows'):
            _xlsx_fill(sheet, spec['rows'])
        _xlsx_format(sheet, spec)
    workbook.calculation.fullCalcOnLoad = True
    workbook.save(out)
    return {'sheets': workbook.sheetnames}


def xlsx_edit(src, out, options, images):
    import openpyxl
    from openpyxl.utils.cell import coordinate_from_string, column_index_from_string
    lossy = _lossy_parts(src)
    if lossy and options.get('allow_lossy') is not True:
        raise OpError('该工作簿含可能无法完整保留的部分（' + ', '.join(lossy) + '），未写入。'
                      '用户确认可接受保存风险后传 allow_lossy=true；风险标记不表示这些部分一定丢失。')
    before_members = _xlsx_risk_members(src)
    workbook = openpyxl.load_workbook(src, rich_text=True)
    report = []
    for op in _ops(options):
        name = op['op']
        if name == 'set_cells':
            sheet = _sheet(workbook, op.get('sheet'))
            cells = op.get('cells')
            if not isinstance(cells, dict) or not cells or len(cells) > 100000:
                raise OpError('set_cells.cells 须是 {"A1": 值} 对象。')
            for ref, value in cells.items():
                try:
                    sheet[ref] = _cell_value(value)
                except (ValueError, TypeError, AttributeError):
                    raise OpError('单元格地址无效：' + _clip(str(ref), 30)) from None
            report.append({'op': name, 'cells': len(cells)})
        elif name in ('write_range', 'append_rows'):
            sheet = _sheet(workbook, op.get('sheet'))
            if name == 'append_rows':
                empty = sheet.max_row == 1 and sheet.max_column == 1 and sheet['A1'].value is None
                row, column = (1 if empty else sheet.max_row + 1), 1
            else:
                try:
                    letters, row = coordinate_from_string(str(op.get('start', 'A1')))
                except ValueError:
                    raise OpError('start 须是单元格地址，如 B3。') from None
                column = column_index_from_string(letters)
            written = _xlsx_fill(sheet, op.get('rows'), row, column)
            report.append({'op': name, 'rows': written, 'first_row': row})
        elif name in ('insert_rows', 'delete_rows'):
            sheet = _sheet(workbook, op.get('sheet'))
            start = _int(op.get('start'), 'start', 1, 1048576)
            count = _int(op.get('count', 1), 'count', 1, 100000)
            (sheet.insert_rows if name == 'insert_rows' else sheet.delete_rows)(start, count)
            report.append({'op': name, 'note': '公式里的引用不会随行移动自动调整。'})
        elif name == 'add_sheet':
            title = str(op.get('name') or '')[:31]
            if not title or title in workbook.sheetnames:
                raise OpError('add_sheet 需要不重复的 name。')
            sheet = workbook.create_sheet(title)
            if op.get('rows'):
                _xlsx_fill(sheet, op['rows'])
                _xlsx_format(sheet, op)
            report.append({'op': name, 'sheet': title})
        elif name == 'rename_sheet':
            sheet = _sheet(workbook, op.get('sheet'))
            title = op.get('name')
            updated = _xlsx_rename_sheet(workbook, sheet, title, src, lossy)
            report.append({'op': name, 'sheet': title, 'reference_updates': updated})
        elif name == 'delete_sheet':
            if len(workbook.sheetnames) == 1:
                raise OpError('不能删除唯一的工作表。')
            workbook.remove(_sheet(workbook, op.get('sheet')))
            report.append({'op': name})
        elif name == 'format':
            _xlsx_format(_sheet(workbook, op.get('sheet')),
                         {**op, 'header': op.get('header', False), 'auto_width': op.get('auto_width', False)})
            report.append({'op': name})
        else:
            raise OpError(f'未知 XLSX 操作 {name!r}；可用 set_cells/write_range/append_rows/insert_rows/'
                          'delete_rows/add_sheet/rename_sheet/delete_sheet/format。')
    workbook.calculation.fullCalcOnLoad = True
    workbook.save(out)
    missing = sorted(before_members - _xlsx_risk_members(out))
    listed, chars = [], 0
    for member in missing:
        if len(listed) >= 100 or chars + len(member) > 12000:
            break
        listed.append(member)
        chars += len(member)
    return {'operations': report, 'preservation_risks': lossy,
            'dropped_parts': listed, 'dropped_part_count': len(missing),
            'dropped_parts_truncated': len(listed) != len(missing),
            'preservation_notice': 'dropped_parts 仅列保存后缺失的风险部件路径；部件仍存在不代表其中全部功能或格式已保留。'}


def xlsx_verify(out):
    import openpyxl
    workbook = openpyxl.load_workbook(out, read_only=True)
    try:
        return {'sheets': [{'name': s.title, 'max_row': s.max_row, 'max_column': s.max_column}
                           for s in workbook.worksheets]}
    finally:
        workbook.close()


# ======================================================================== PPTX
LAYOUTS = {'title': 0, 'title_content': 1, 'section': 2, 'title_only': 5, 'blank': 6}


def _placeholder_groups():
    from pptx.enum.shapes import PP_PLACEHOLDER as PH
    return ({PH.TITLE, PH.CENTER_TITLE, PH.VERTICAL_TITLE},
            {PH.BODY, PH.OBJECT, PH.VERTICAL_BODY, PH.VERTICAL_OBJECT}, {PH.SUBTITLE})


def _select_layout(prs, semantic):
    """Choose by placeholder capabilities, never by a default-template index."""
    from pptx.enum.shapes import PP_PLACEHOLDER as PH
    titles, bodies, subtitles = _placeholder_groups()
    layouts = list(prs.slide_layouts)
    if not layouts:
        raise OpError('演示文稿没有可用的幻灯片布局。')

    def score(layout):
        types = [p.placeholder_format.type for p in layout.placeholders if p.has_text_frame]
        title = sum(t in titles for t in types)
        body = sum(t in bodies for t in types)
        subtitle = sum(t in subtitles for t in types)
        content = title + body + subtitle
        if semantic == 'title':
            return (not title, not subtitle, PH.CENTER_TITLE not in types, abs(content - 2))
        if semantic == 'section':
            return (not title, not (body or subtitle), PH.BODY not in types, abs(content - 2))
        if semantic == 'title_content':
            return (not title, not body, bool(subtitle), abs(content - 2))
        if semantic == 'title_only':
            return (not title, body + subtitle, abs(title - 1), 0)
        return (content, 0, 0, 0)

    return min(layouts, key=score)


def _frame_lines(frame, text):
    frame.clear()
    frame.word_wrap = True
    for index, line in enumerate(str(text).split('\n')):
        _inline(frame.paragraphs[0] if index == 0 else frame.add_paragraph(), line)


def _shape_kind(shape):
    if shape.is_placeholder:
        return 'placeholder'
    if getattr(shape, 'has_table', False) and shape.has_table:
        return 'table'
    if shape.has_text_frame:
        return 'text'
    return str(shape.shape_type or 'shape').split('.')[-1].split(' ')[0].lower()


def _shape_frames(shape):
    if shape.has_text_frame:
        yield shape.text_frame
    if getattr(shape, 'has_table', False) and shape.has_table:
        for row in shape.table.rows:
            for cell in row.cells:
                yield cell.text_frame
    if shape.shape_type is not None and 'GROUP' in str(shape.shape_type):
        for child in shape.shapes:
            yield from _shape_frames(child)


def _pptx_frames(prs):
    for slide in prs.slides:
        for shape in slide.shapes:
            yield from _shape_frames(shape)
        if slide.has_notes_slide:
            yield slide.notes_slide.notes_text_frame


def _bullets(frame, items):
    frame.clear()
    for index, item in enumerate(_list(items, 'bullets', 100)):
        text, level = (item.get('text', ''), item.get('level', 0)) if isinstance(item, dict) else (item, 0)
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        _inline(paragraph, str(text))
        paragraph.level = _int(level, 'level', 0, 8)


def _add_slide(prs, spec, images):
    from pptx.util import Emu, Pt
    if not isinstance(spec, dict):
        raise OpError('每页幻灯片须是对象。')
    layout = spec.get('layout') or ('title_content' if spec.get('bullets') else
                                    'title_only' if spec.get('title') else 'blank')
    if layout not in LAYOUTS:
        raise OpError('layout 可用 ' + '/'.join(LAYOUTS) + '。')
    if spec.get('image') and spec.get('table'):
        raise OpError('同一页不能同时指定 image 和 table；请拆成两页，避免遗漏内容。')
    slide = prs.slides.add_slide(_select_layout(prs, layout))
    width, height = prs.slide_width, prs.slide_height
    margin = int(width * 0.06)
    titles, bodies, subtitles = _placeholder_groups()
    placeholders = [p for p in slide.placeholders if p.has_text_frame]
    title = next((p for p in placeholders if p.placeholder_format.type in titles), None)
    body = next((p for p in placeholders if p.placeholder_format.type in bodies), None)
    subtitle = next((p for p in placeholders if p.placeholder_format.type in subtitles), None)

    def text_box(left, top, box_width, box_height, font_size=24):
        box = slide.shapes.add_textbox(left, top, box_width, box_height)
        box.text_frame.word_wrap = True
        box.text_frame.paragraphs[0].font.size = Pt(font_size)
        return box

    primary = bool(spec.get('bullets') or spec.get('text'))
    side = bool(spec.get('image') or spec.get('table'))
    if spec.get('title'):
        if title is None:
            title = text_box(margin, int(height * .04), width - 2 * margin, int(height * .16), 32)
        elif primary or side:
            title.left, title.top = margin, int(height * .04)
            title.width, title.height = width - 2 * margin, int(height * .16)
        title.text = str(spec['title'])
    top = int(height * 0.24)
    if spec.get('subtitle'):
        if subtitle is None and layout in ('title', 'section') and not primary and not side:
            subtitle, body = body, None
        if subtitle is None:
            subtitle = text_box(margin, top, width - 2 * margin, int(height * .10), 20)
        elif primary or side:
            subtitle.left, subtitle.top = margin, top
            subtitle.width, subtitle.height = width - 2 * margin, int(height * .10)
        _frame_lines(subtitle.text_frame, spec['subtitle'])
        top += int(height * .13)
    left = int(width / 2 + margin / 2) if primary else margin
    area_w, area_h = int(width - left - margin), int(height - top - margin)
    text_width = int((width - 3 * margin) / 2) if side else width - 2 * margin
    text_groups = [('bullets', spec['bullets'])] if spec.get('bullets') else []
    if spec.get('text'):
        text_groups.append(('text', spec['text']))
    gap = int(height * .025)
    group_height = max(1, (area_h - gap * (len(text_groups) - 1)) // max(1, len(text_groups)))
    for number, (kind, content) in enumerate(text_groups):
        box = body if number == 0 and body is not None else text_box(
            margin, top + number * (group_height + gap), text_width, group_height)
        box.left, box.top = margin, top + number * (group_height + gap)
        box.width, box.height = text_width, group_height
        if kind == 'bullets':
            _bullets(box.text_frame, content)
        else:
            _frame_lines(box.text_frame, content)
    if spec.get('image'):
        from PIL import Image
        path = _image(spec['image'], images)
        with Image.open(path) as picture:
            ratio = picture.width / max(1, picture.height)
        w, h = area_w, int(area_w / ratio)
        if h > area_h:
            h, w = area_h, int(area_h * ratio)
        slide.shapes.add_picture(path, left + (area_w - w) // 2, top, Emu(w), Emu(h))
    elif spec.get('table'):
        rows = _list(spec['table'], 'table', 50)
        if not all(isinstance(r, list) for r in rows):
            raise OpError('table 须是二维数组。')
        columns = max(len(r) for r in rows)
        if not 1 <= columns <= 20:
            raise OpError('幻灯片表格列数须在 1–20 之间。')
        shape = slide.shapes.add_table(len(rows), columns, left, top, area_w, min(area_h, int(Pt(30)) * len(rows)))
        for r, row in enumerate(rows):
            for c in range(columns):
                shape.table.cell(r, c).text = '' if c >= len(row) or row[c] is None else str(row[c])
    if spec.get('notes'):
        slide.notes_slide.notes_text_frame.text = str(spec['notes'])
    return slide


def pptx_inspect(src, options):
    from pptx import Presentation
    prs = Presentation(src)
    start = _int(options.get('start', 0), 'start', 0, 10000)
    limit = _int(options.get('limit', 30), 'limit', 1, 100)
    slides = []
    for index, slide in enumerate(list(prs.slides)[start:start + limit], start):
        shapes = [{'index': n, 'name': s.name, 'kind': _shape_kind(s),
                   'text': _clip(s.text_frame.text) if s.has_text_frame else None}
                  for n, s in enumerate(slide.shapes)]
        slides.append({'index': index, 'layout': slide.slide_layout.name, 'shapes': shapes,
                       'notes': _clip(slide.notes_slide.notes_text_frame.text) if slide.has_notes_slide else ''})
    total = len(prs.slides)
    return {'kind': 'pptx', 'slide_count': total, 'start': start,
            'next_start': start + limit if start + limit < total else None,
            'slide_size_emu': [prs.slide_width, prs.slide_height], 'slides': slides,
            'layouts': [layout.name for layout in prs.slide_layouts]}


def pptx_create(out, options, images):
    from pptx import Presentation
    from pptx.util import Inches
    prs = Presentation()
    if options.get('aspect', '16:9') == '16:9':
        prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    for spec in _list(options.get('slides'), 'slides', 300):
        _add_slide(prs, spec, images)
    if options.get('title'):
        prs.core_properties.title = str(options['title'])[:200]
    prs.save(out)
    return {'slides_written': len(prs.slides)}


def _renumber_slides(prs):
    """Renumber only after all inbound references to deleted slides were handled."""
    from pptx.opc.packuri import PackURI
    from pptx.parts.slide import SlidePart
    slides = list(prs.slides)
    visible = {slide.part for slide in slides}
    parts = list(prs.part.package.iter_parts())
    if any(isinstance(part, SlidePart) and part not in visible for part in parts):
        raise OpError('文稿包含未列入幻灯片序列但仍被引用的页面，不能安全增删或移动；原文件未改动。')
    reserved = {str(part.partname) for part in parts if part not in visible}
    if any(f'/ppt/slides/slide{number}.xml' in reserved for number in range(1, len(slides) + 1)):
        raise OpError('幻灯片部件名称与其他内容冲突，未写入。')
    for number, slide in enumerate(slides, 1):
        slide.part.partname = PackURI(f'/ppt/slides/slide{number}.xml')


def _check_slide_structure(prs):
    """Fail before modifying slide membership/order whose extra indexes we cannot update."""
    from lxml import etree
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    presentation = 'http://schemas.openxmlformats.org/presentationml/2006/main'
    sections = 'http://schemas.microsoft.com/office/powerpoint/2010/main'
    blocked = {f'{{{presentation}}}custShowLst': '自定义放映',
               f'{{{sections}}}sectionLst': '分节',
               f'{{{presentation}}}sldRg': '按页范围放映'}
    roots = [prs._element]
    for rel in prs.part.rels.values():
        if not rel.is_external and rel.reltype == RT.PRES_PROPS:
            # python-pptx retains presProps as an opaque part. Slide ranges live here.
            roots.append(etree.fromstring(rel.target_part.blob,
                         parser=etree.XMLParser(resolve_entities=False, no_network=True)))
    for root in roots:
        for node in root.iter():
            if node.tag in blocked and (len(node) or node.attrib):
                raise OpError('文稿包含' + blocked[node.tag] + '，暂不能安全增删或移动幻灯片；原文件未改动。')
    _renumber_slides(prs)


def _delete_slide(prs, index):
    """Remove only navigation to the deleted slide, retaining link text and other targets."""
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    from pptx.parts.slide import SlidePart
    relationship_ns = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    drawing_ns = 'http://schemas.openxmlformats.org/drawingml/2006/main'
    rid_attr = f'{{{relationship_ns}}}id'
    hyperlink_tags = {f'{{{drawing_ns}}}hlinkClick', f'{{{drawing_ns}}}hlinkHover'}
    ids = prs.slides._sldIdLst
    element = ids[index]
    target = prs.part.related_part(element.rId)
    own_notes = {rel.target_part for rel in target.rels.values()
                 if not rel.is_external and rel.reltype == RT.NOTES_SLIDE}
    plan = []
    for part in list(prs.part.package.iter_parts()):
        if part is target or part in own_notes:
            continue  # These parts become unreachable together after removal.
        for rel in list(part.rels.values()):
            if rel.is_external or rel.target_part is not target:
                continue
            root = getattr(part, '_element', None)
            if root is None or rel.reltype != RT.SLIDE:
                raise OpError('待删页有无法安全处理的入向部件引用，未删除。')
            references = [node for node in root.iter() if any(
                name.startswith('{' + relationship_ns + '}') and value == rel.rId
                for name, value in node.attrib.items())]
            if part is prs.part:
                if references != [element]:
                    raise OpError('待删页还有非普通幻灯片列表引用，未删除。')
                continue
            if (not references and not isinstance(part, SlidePart)) or any(
                node.tag not in hyperlink_tags or node.get(rid_attr) != rel.rId for node in references):
                raise OpError('待删页有不属于点击/悬停跳转的引用，未删除。')
            plan.append((part, rel.rId, references))
    removed = 0
    for part, rid, nodes in plan:
        for node in nodes:
            node.getparent().remove(node)
            removed += 1
        part.drop_rel(rid)  # All references have now been removed, including shared rIds.
    rid = element.rId
    ids.remove(element)
    prs.part.drop_rel(rid)
    if any(part is target for part in prs.part.package.iter_parts()):
        raise OpError('待删页仍有未知引用，未写入。')
    _renumber_slides(prs)
    return removed


def pptx_edit(src, out, options, images):
    from pptx import Presentation
    prs = Presentation(src)
    ids = prs.slides._sldIdLst  # python-pptx 没有公开的删除/移动接口
    report = []
    for op in _ops(options):
        name = op['op']
        count = len(prs.slides)
        if name in ('add_slide', 'delete_slide', 'move_slide'):
            _check_slide_structure(prs)
        if name == 'replace_text':
            find, repl, budget = _find_replace(op)
            total = 0
            for frame in _pptx_frames(prs):
                for paragraph in frame.paragraphs:
                    if budget is not None and total >= budget:
                        break
                    total += _replace_runs(paragraph, find, repl, None if budget is None else budget - total)
            report.append({'op': name, 'replaced': total})
        elif name == 'add_slide':
            _add_slide(prs, op.get('slide'), images)
            if op.get('position') is not None:
                element = ids[-1]
                ids.remove(element)
                ids.insert(_int(op['position'], 'position', 0, count), element)
            report.append({'op': name, 'slide_count': len(prs.slides)})
        elif name == 'delete_slide':
            removed = _delete_slide(prs, _int(op.get('index'), 'index', 0, count - 1))
            report.append({'op': name, 'slide_count': len(prs.slides), 'removed_internal_links': removed,
                           'note': '指向已删除页面的内部点击/悬停跳转已移除；链接文字及其他跳转保持。' if removed else ''})
        elif name == 'move_slide':
            element = ids[_int(op.get('index'), 'index', 0, count - 1)]
            ids.remove(element)
            ids.insert(_int(op.get('to'), 'to', 0, count - 1), element)
            report.append({'op': name})
        elif name in ('set_text', 'set_bullets'):
            slide = prs.slides[_int(op.get('slide'), 'slide', 0, count - 1)]
            shapes = list(slide.shapes)
            if not shapes:
                raise OpError('该页没有形状。')
            shape = shapes[_int(op.get('shape'), 'shape', 0, len(shapes) - 1)]
            if not shape.has_text_frame:
                raise OpError('该形状没有文本框；先用 office_inspect 查看 shape 序号。')
            frame = shape.text_frame
            if name == 'set_bullets':
                _bullets(frame, op.get('items'))
            else:
                lines = str(op.get('text', '')).split('\n')
                first = frame.paragraphs[0]
                if first.runs:  # 保留第一个 run 的格式
                    first.runs[0].text = lines[0]
                    for run in first.runs[1:]:
                        run.text = ''
                else:
                    first.text = lines[0]
                for extra in frame.paragraphs[1:]:
                    extra._p.getparent().remove(extra._p)
                for line in lines[1:]:
                    frame.add_paragraph().text = line
            report.append({'op': name})
        elif name == 'set_notes':
            slide = prs.slides[_int(op.get('slide'), 'slide', 0, count - 1)]
            slide.notes_slide.notes_text_frame.text = str(op.get('text', ''))
            report.append({'op': name})
        else:
            raise OpError(f'未知 PPTX 操作 {name!r}；可用 replace_text/add_slide/delete_slide/move_slide/'
                          'set_text/set_bullets/set_notes。')
    prs.save(out)
    return {'operations': report}


def pptx_verify(out):
    from pptx import Presentation
    return {'slides': len(Presentation(out).slides)}


# ======================================================================== 入口
HANDLERS = {
    'docx': (docx_inspect, docx_create, docx_edit, docx_verify),
    'xlsx': (xlsx_inspect, xlsx_create, xlsx_edit, xlsx_verify),
    'pptx': (pptx_inspect, pptx_create, pptx_edit, pptx_verify),
}


def run(request):
    kind, op = request.get('kind'), request.get('op')
    if kind not in HANDLERS or op not in ('inspect', 'create', 'edit'):
        raise OpError('请求无效。')
    inspect, create, edit, verify = HANDLERS[kind]
    options, images = request.get('options') or {}, request.get('images') or {}
    if op == 'inspect':
        return inspect(request['src'], options)
    result = create(request['out'], options, images) if op == 'create' else \
        edit(request['src'], request['out'], options, images)
    with zipfile.ZipFile(request['out']) as archive:
        broken = archive.testzip()
        names = archive.namelist()
    if broken:
        raise OpError('写出的文件压缩包校验失败：' + broken)
    if len(names) != len(set(names)):
        raise OpError('写出的文件含重名部件，已放弃写入（原文件未改动）。')
    result['verify'] = verify(request['out'])
    return result


def main():
    try:
        result = run(json.loads(sys.stdin.buffer.read().decode('utf-8')))
    except OpError as error:
        result = {'error': str(error)}
    except Exception as error:  # noqa: BLE001 - 子进程边界，统一转成可读错误
        result = {'error': '处理失败（' + type(error).__name__ + '）：' + _clip(str(error), 300)}
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False, default=str).encode('utf-8'))


if __name__ == '__main__':
    main()
