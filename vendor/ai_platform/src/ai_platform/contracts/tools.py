"""File-tool contracts. Callers own authorization, path policy and receipts."""
from __future__ import annotations
import copy

class ToolError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message

def schema(name, description, properties, required=()):
    return {'name': name, 'description': description,
            'parameters': {'type': 'object', 'properties': properties,
                           'required': list(required), 'additionalProperties': False}}

S = lambda description='': {'type': 'string', 'description': description}
I = lambda description='': {'type': 'integer', 'description': description}
FILE_SCHEMAS = [
    schema('read_file', '读取文本文件。相对路径基于项目；拒绝凭据目录。UTF-8 分页按字符边界对齐；truncated 时用 next_offset 续读。'
           '结果的 file_sha256 是读取时整个文件的版本（不超过 20 MiB 时提供），可传给 write_file/edit_file 的 expected_sha256。',
           {'path': S(), 'encoding': S('默认 utf-8-sig'), 'offset': I('字节偏移，默认 0'), 'max_bytes': I('读取上限，默认 262144，最多 1048576；为保留完整结果和续读游标，实际页可能更小，以 next_offset 为准')}, ['path']),
    schema('list_directory', '列出目录直接子项，不递归；拒绝凭据目录。', {'path': S(), 'limit': I('最多 1000')}, ['path']),
    schema('search_text', '在目录内查找字面文本；跳过凭据、.git、node_modules。结果有扫描上限。',
           {'path': S(), 'text': S(), 'glob': S('文件名 glob，默认 *'), 'max_results': I('最多 200')}, ['path', 'text']),
    schema('write_file', '写文本文件；覆盖前备份原文件，返回备份和 SHA256。不得改工作台/其他助手私有记忆。'
           '覆盖已读文件时传 expected_sha256（read_file 的 file_sha256），文件已被改动则拒绝；新建文件传 create_only=true，已存在则拒绝。',
           {'path': S(), 'content': S(), 'encoding': S('默认 utf-8'),
            'expected_sha256': S('可选，覆盖前文件应有的整文件 SHA256'),
            'create_only': {'type': 'boolean', 'description': '可选，仅在文件不存在时创建；不能与 expected_sha256 同用'}}, ['path', 'content']),
    schema('edit_file', '精确替换文本；原文出现次数与 expected_count 不符时拒绝，写前备份。传 expected_sha256（read_file 的 file_sha256）时，文件在读取后被改动则拒绝。',
           {'path': S(), 'old_text': S(), 'new_text': S(), 'expected_count': I('默认 1'), 'encoding': S('默认 utf-8'),
            'expected_sha256': S('可选，编辑前文件应有的整文件 SHA256')}, ['path', 'old_text', 'new_text'])
]
FILE_TOOL_NAMES = frozenset(item['name'] for item in FILE_SCHEMAS)

def validate_file_arguments(name, arguments):
    """Return an execution copy; never change the caller's model/history arguments."""
    if name not in FILE_TOOL_NAMES:
        raise ToolError('tool_not_allowed', '当前模式不允许此工具。')
    if not isinstance(arguments, dict):
        raise ToolError('arguments', '工具参数必须是 JSON 对象。')
    arguments = copy.deepcopy(arguments)
    if name == 'read_file' and 'file_path' in arguments:
        if 'path' in arguments and arguments['path'] != arguments['file_path']:
            raise ToolError('arguments', 'read_file 的 path 与 file_path 不一致；请只提供 path。')
        arguments['path'] = arguments.pop('file_path')
    spec = next(item['parameters'] for item in FILE_SCHEMAS if item['name'] == name)
    if set(arguments)-set(spec['properties']) or set(spec['required'])-set(arguments):
        if name == 'read_file':
            raise ToolError('arguments', 'read_file 参数无效：必需 path（兼容 file_path）；'
                            '可选 encoding、offset（字节偏移）、max_bytes（读取字节数）。请按上述字段传参。')
        raise ToolError('arguments', '工具参数缺少必需字段或包含未知字段。')
    for key, value in arguments.items():
        field = spec['properties'][key]
        if ((field['type'] == 'string' and not isinstance(value, str))
                or (field['type'] == 'integer' and type(value) is not int)
                or (field['type'] == 'boolean' and type(value) is not bool)):
            raise ToolError('arguments', '工具参数类型无效：' + key)
        if 'enum' in field and value not in field['enum']:
            raise ToolError('arguments', '工具参数取值无效：' + key)
    return arguments
