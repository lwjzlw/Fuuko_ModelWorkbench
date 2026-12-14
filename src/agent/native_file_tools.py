"""MW file extensions over the shared path, backup and atomic-write contracts."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import shutil
import subprocess

from ai_platform_bridge import load_platform
load_platform()
from ai_platform.contracts.tools import FILE_SCHEMAS as SHARED_SCHEMAS
from ai_platform.contracts.tools import ToolError, validate_file_arguments as shared_validate
from ai_platform.tools.files import FileTools, NO_WINDOW

FILE_SCHEMAS = copy.deepcopy(SHARED_SCHEMAS)
_edit_schema = next(s for s in FILE_SCHEMAS if s['name'] == 'edit_file')
_edit_schema['description'] += (' 可传 edits[{old_text,new_text,expected_count?}] 一次修改同文件多处，'
    '与顶层 old_text/new_text/expected_count 互斥。全部基于修改前原文定位，匹配失败或重叠时整批拒绝。')
_edit_schema['parameters']['required'] = ['path']
_edit_schema['parameters']['properties']['edits'] = {
    'type': 'array', 'minItems': 1, 'items': {'type': 'object',
        'properties': {k: copy.deepcopy(_edit_schema['parameters']['properties'][k])
                       for k in ('old_text', 'new_text', 'expected_count')},
        'required': ['old_text', 'new_text'], 'additionalProperties': False}}


def checked_edits(edits):
    if not isinstance(edits, list) or not edits:
        raise ToolError('arguments', 'edits 须为非空替换列表。')
    for item in edits:
        if (not isinstance(item, dict) or set(item) - {'old_text', 'new_text', 'expected_count'}
                or not isinstance(item.get('old_text'), str) or not item['old_text']
                or not isinstance(item.get('new_text'), str)
                or type(item.get('expected_count', 1)) is not int
                or not 1 <= item.get('expected_count', 1) <= 10000):
            raise ToolError('arguments', '每处替换须有非空 old_text、new_text 和可选正整数 expected_count。')
    return edits


def validate_file_arguments(name, arguments):
    if name != 'edit_file' or not isinstance(arguments, dict) or 'edits' not in arguments:
        return shared_validate(name, arguments)
    if set(arguments) & {'old_text', 'new_text', 'expected_count'}:
        raise ToolError('arguments', 'edits 与单处替换参数互斥。')
    checked_edits(arguments['edits'])
    # Reuse the original shared validation for every common parameter.
    common = {k: v for k, v in arguments.items() if k != 'edits'}
    checked = shared_validate(name, {**common, 'old_text': 'placeholder', 'new_text': ''})
    checked.pop('old_text')
    checked.pop('new_text')
    checked['edits'] = copy.deepcopy(arguments['edits'])
    return checked


def _replacement(text, match, new_text):
    logical = new_text.replace('\r\n', '\n').replace('\r', '\n')
    eols = re.findall(r'\r\n|\r|\n', match.group())
    following = re.search(r'\r\n|\r|\n', text[match.end():])
    preceding = re.findall(r'\r\n|\r|\n', text[:match.start()])
    default = eols[-1] if eols else following.group() if following else preceding[-1] if preceding else '\n'
    lines = logical.split('\n')
    return lines[0] + ''.join((eols[i] if i < len(eols) else default) + line
                              for i, line in enumerate(lines[1:]))


class WorkbenchFileTools(FileTools):
    @staticmethod
    def _python_check(selected, raw, result):
        suffix = selected.suffix.lower()
        if suffix in ('.py', '.pyw'):
            FileTools._python_check(selected, raw, result)
            result['syntax_check'] = {'ok': result['syntax_check'] == 'ok',
                'message': result.get('warning') or 'Python 语法检查通过。'}
        elif suffix == '.json':
            try:
                json.loads(raw)
            except (ValueError, UnicodeError) as error:
                result['syntax_check'] = {'ok': False, 'message': 'JSON 语法检查失败：' + str(error)}
            else:
                result['syntax_check'] = {'ok': True, 'message': 'JSON 语法检查通过。'}
        elif suffix in ('.js', '.cjs', '.mjs'):
            node = shutil.which('node')
            if node is None:
                result['syntax_check'] = {'ok': None, 'message': '未找到 node，已跳过 JavaScript 语法检查。'}
                return result
            try:
                checked = subprocess.run([node, '--check', str(selected)], capture_output=True,
                    text=True, encoding='utf-8', errors='replace', timeout=10, creationflags=NO_WINDOW)
                result['syntax_check'] = {'ok': checked.returncode == 0,
                    'message': 'JavaScript 语法检查通过。' if checked.returncode == 0 else
                               'JavaScript 语法检查失败：' + (checked.stderr or checked.stdout)[-4000:]}
            except (OSError, subprocess.TimeoutExpired) as error:
                result['syntax_check'] = {'ok': None, 'message': 'JavaScript 语法检查未完成：' + type(error).__name__}
        return result

    def edit_file(self, path, old_text=None, new_text=None, expected_count=None,
                  encoding='utf-8', expected_sha256=None, edits=None):
        if edits is None:
            result = super().edit_file(path, old_text, new_text,
                expected_count=1 if expected_count is None else expected_count,
                encoding=encoding, expected_sha256=expected_sha256)
            result['file_sha256'] = result['sha256']
            return result
        if old_text is not None or new_text is not None or expected_count is not None:
            raise ToolError('arguments', 'edits 与单处替换参数互斥。')
        checked_edits(edits)
        expected = self._expected_sha(expected_sha256)
        selected = self.path(path, write=True)
        if selected.stat().st_size > self.write_limit:
            raise ToolError('edit', '文件超过编辑大小上限。')
        original = selected.read_bytes()
        original_sha = hashlib.sha256(original).hexdigest()
        if expected is not None and original_sha != expected:
            raise ToolError('conflict', '文件在读取后发生变化，请重新读取后编辑。')
        text = original.decode(encoding)
        spans, outcomes = [], []
        for index, item in enumerate(edits):
            logical = item['old_text'].replace('\r\n', '\n').replace('\r', '\n')
            pattern = re.compile(r'(?:\r\n|\r|\n)'.join(re.escape(part) for part in logical.split('\n')))
            matches = list(pattern.finditer(text))
            if len(matches) != item.get('expected_count', 1):
                raise ToolError('conflict', '第 ' + str(index + 1) + ' 处原文匹配次数不符，整批未写入。')
            spans.extend((m.start(), m.end(), _replacement(text, m, item['new_text'])) for m in matches)
            outcomes.append({'index': index, 'replacements': len(matches)})
        spans.sort(key=lambda row: row[0])
        cursor, pieces = 0, []
        for start, end, replacement in spans:
            if start < cursor:
                raise ToolError('conflict', '多处替换范围重叠，整批未写入。')
            pieces.extend((text[cursor:start], replacement))
            cursor = end
        pieces.append(text[cursor:])
        raw = ''.join(pieces).encode(encoding)
        result = self._python_check(selected, raw, self._write(selected, raw, original_sha))
        result.update(file_sha256=result['sha256'], edits=outcomes)
        return result
