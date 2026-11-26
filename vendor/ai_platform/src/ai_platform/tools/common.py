"""Provider-independent tool schemas, limits and redaction. No host imports/I/O."""
from __future__ import annotations
import json
import os
import re
import subprocess
from ..contracts.tools import ToolError

NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0
MAX_PLUGIN_RESULT_CHARS = 60000
PROTECTED_PARTS = {'.ssh', '.aws', '.azure', '.kube', '.gnupg', '.private', 'credentials', 'secrets', 'gcloud', '.codex', '.kimi', '.kimi-code'}
PROTECTED_FILES = {'auth.json', 'credentials.json', 'credentials.toml', '.npmrc', '.pypirc', 'id_rsa', 'id_ed25519', 'id_ecdsa'}
SECRET_PATTERN = re.compile(r'''(?i)(?:\b(?:sk|ghp|github_pat|xox[baprs])[-_][A-Za-z0-9_-]{16,}|-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----|(?:api[_ -]?key|password|secret|access[_ -]?token)["']?\s*[:=]\s*["']?[^\s"']{12,})''')
_SENSITIVE_FIELD = re.compile(r'(?i)^(?:api[-_ ]?key|password|passwd|secret|(?:access|refresh|auth|id)[-_ ]?token|token|authorization|cookie|private[-_ ]?key)$')

def schema(name, description, properties, required=()):
    return {'name':name, 'description':description,
            'parameters':{'type':'object','properties':properties,'required':list(required),'additionalProperties':False}}

def _redact(value):
    if isinstance(value,dict):
        return {SECRET_PATTERN.sub('[疑似凭据已隐藏]',str(key)):
                '[疑似凭据已隐藏]' if _SENSITIVE_FIELD.fullmatch(str(key)) else _redact(item)
                for key,item in value.items()}
    if isinstance(value,list):return [_redact(item) for item in value]
    if isinstance(value,str):return SECRET_PATTERN.sub('[疑似凭据已隐藏]',value)
    return value

def validate(arguments,spec):
    if not isinstance(arguments,dict):raise ToolError('arguments','工具参数必须是对象。')
    if set(arguments)-set(spec['properties']) or set(spec.get('required',[]))-set(arguments):
        raise ToolError('arguments','工具参数缺少必填字段或含未知字段。')
    for key,value in arguments.items():
        field=spec['properties'][key];kind=field.get('type')
        valid={'string':isinstance(value,str),'integer':type(value) is int,
               'boolean':type(value) is bool,'number':type(value) in (int,float),
               'array':isinstance(value,list),'object':isinstance(value,dict)}.get(kind,False)
        if not valid or ('enum' in field and value not in field['enum']):
            raise ToolError('arguments','工具参数类型或取值无效：'+key)
        if isinstance(value,str) and not field.get('minLength',0)<=len(value)<=field.get('maxLength',50000):
            raise ToolError('range','工具文本长度超出范围：'+key)
    try:encoded=json.dumps(arguments,ensure_ascii=False,allow_nan=False)
    except (ValueError,TypeError,RecursionError):raise ToolError('arguments','工具参数必须是有效 JSON。') from None
    if len(encoded)>50000:raise ToolError('arguments','工具参数过长。')


SELF_INTERRUPT_PATTERNS = (
    re.compile(r'(?i)\b(?:stop-process|spps|kill)\b[^\n;|]*?["\']?\bpythonw?(?:\.exe)?\b'),
    re.compile(r'(?i)\btaskkill(?:\.exe)?\b[^\n;|]*?/im\s+["\']?pythonw?(?:\.exe|\*)?\b'),
    re.compile(r'(?i)\b(?:get-process|gps|ps)\s+(?:-name\s+)?["\']?pythonw?\*?["\']?[^\n;]*\|\s*(?:stop-process|spps|kill)\b'),
    re.compile(r'(?i)\b(?:stop-computer|restart-computer)\b'),
    re.compile(r'(?i)\bshutdown(?:\.exe)?\s+[/-][srhpgl]\b'),
    re.compile(r'(?i)\b(?:SetSuspendState|powrprof(?:\.dll)?\s*,)'),
)
