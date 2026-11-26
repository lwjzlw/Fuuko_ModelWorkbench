"""Explicit shared tool-service settings, separate from all chat providers.

The host supplies a data root. Discovery never decrypts a key. Windows CurrentUser
DPAPI stores a key in an immutable revision file; replacing settings is atomic.
"""
from __future__ import annotations
import copy
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import uuid
from ..contracts.tools import ToolError
from ..control.resources import OperationLock

SERVICE = {'id':'deepseek','base_url':'https://api.deepseek.com','protocol':'tool_api',
           'auth':{'mode':'bearer'}}

def _safe_path(path):
    for part in [*reversed(path.parents),path]:
        try:info=part.lstat()
        except FileNotFoundError:continue
        if stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0)&0x400:
            raise ToolError('service_path','工具服务目录不能使用链接。')
        if stat.S_ISREG(info.st_mode) and info.st_nlink>1:
            raise ToolError('service_path','工具服务文件不能使用硬链接。')
    return path

def _crypt(raw,encrypt=False):
    if sys.platform!='win32':raise ToolError('credential','工具凭据仅支持 Windows 当前用户。')
    if not raw or len(raw)>65536:raise ToolError('credential','工具凭据大小无效。')
    class Blob(ctypes.Structure):
        _fields_=[('size',ctypes.c_uint32),('data',ctypes.POINTER(ctypes.c_ubyte))]
    crypt=ctypes.WinDLL('crypt32',use_last_error=True);kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    operation=crypt.CryptProtectData if encrypt else crypt.CryptUnprotectData
    operation.argtypes=[ctypes.POINTER(Blob),ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_uint32,ctypes.POINTER(Blob)]
    operation.restype=ctypes.c_int
    kernel.LocalFree.argtypes=[ctypes.c_void_p];kernel.LocalFree.restype=ctypes.c_void_p
    buffer=(ctypes.c_ubyte*len(raw)).from_buffer_copy(raw)
    incoming,outgoing=Blob(len(raw),buffer),Blob()
    if not operation(ctypes.byref(incoming),None,None,None,None,1,ctypes.byref(outgoing)):
        raise ToolError('credential','当前 Windows 用户无法处理工具凭据。')
    try:return ctypes.string_at(outgoing.data,outgoing.size)
    finally:
        ctypes.memset(buffer,0,len(raw))
        if outgoing.data:
            ctypes.memset(outgoing.data,0,outgoing.size);kernel.LocalFree(outgoing.data)

class ToolServiceStore:
    def __init__(self,root,*,crypt=None):
        self.root=Path(root).absolute()
        self._crypt=crypt or _crypt
        self._lock=OperationLock(lambda:_safe_path(self.root/'.settings.lock'))

    def _read(self):
        path=_safe_path(self.root/'services.json')
        try:
            if path.stat().st_size>16384:raise ValueError()
            value=json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:return {'schema_version':1,'revision':0,'enabled':False,'key_id':None}
        except (OSError,ValueError,UnicodeError):raise ToolError('service_config','工具服务配置无效，原文件未修改。') from None
        if (not isinstance(value,dict) or set(value)!={'schema_version','revision','enabled','key_id'}
            or value['schema_version']!=1 or type(value['revision']) is not int or value['revision']<0
            or type(value['enabled']) is not bool
            or value['key_id'] is not None and (not isinstance(value['key_id'],str) or not re.fullmatch('[a-f0-9]{32}',value['key_id']))):
            raise ToolError('service_config','工具服务配置无效，原文件未修改。')
        return value

    def snapshot(self,identity='deepseek'):
        if identity!='deepseek':raise ToolError('service','未知工具服务。')
        value=self._read()
        path=_safe_path(self.root/'credentials'/(str(value['key_id'])+'.dpapi'))
        return {**copy.deepcopy(SERVICE),**value,'configured':bool(value['key_id'] and path.is_file())}

    def public_status(self):
        item=self.snapshot()
        return {'revision':item['revision'],'services':[{'id':'deepseek','name':'DeepSeek 搜索与抓取',
                'enabled':item['enabled'],'configured':item['configured'],'endpoint':SERVICE['base_url'],
                'status':'可用' if item['enabled'] and item['configured'] else '已关闭' if not item['enabled'] else '未配置密钥'}]}

    def get_key(self,identity='deepseek',expected=None):
        item=self.snapshot(identity)
        if expected is None or item!=expected:raise ToolError('service_changed','工具服务设置已更改，请重新发起任务。')
        if not item['enabled'] or not item['configured']:raise ToolError('service_unavailable','工具服务未启用或未配置密钥。')
        path=_safe_path(self.root/'credentials'/(item['key_id']+'.dpapi'))
        try:
            with path.open('rb') as stream:encrypted=stream.read(65537)
            key=self._crypt(encrypted,False).decode('utf-8')
        except ToolError:raise
        except (OSError,UnicodeError,ValueError):raise ToolError('credential','工具服务凭据不可用。') from None
        if not key or len(key)>8192 or any(ord(c)<33 or ord(c)>126 for c in key):
            raise ToolError('credential','工具服务凭据无效。')
        # A concurrent change after decryption must not dispatch under stale settings.
        if self.snapshot(identity)!=item:raise ToolError('service_changed','工具服务设置已更改，请重新发起任务。')
        return key

    def update(self,body):
        if not isinstance(body,dict) or set(body)-{'id','enabled','api_key','expected_revision'} or body.get('id','deepseek')!='deepseek':
            raise ToolError('service_config','工具服务参数无效。')
        if type(body.get('expected_revision')) is not int:raise ToolError('revision','工具服务设置需要 revision。')
        if 'enabled' in body and type(body['enabled']) is not bool:raise ToolError('service_config','工具开关必须是布尔值。')
        key=body.get('api_key')
        if key is not None and (not isinstance(key,str) or len(key)>8192 or any(ord(c)<33 or ord(c)>126 for c in key)):
            raise ToolError('credential','工具密钥格式无效。')
        _safe_path(self.root);self.root.mkdir(parents=True,exist_ok=True)
        if not self._lock.acquire(blocking=False):raise ToolError('busy','另一个应用正在保存工具服务设置，请刷新后重试。')
        try:
            value=self._read()
            if value['revision']!=body['expected_revision']:raise ToolError('revision','工具服务设置已由另一个应用修改，请刷新后重试。')
            if key:
                key_id=uuid.uuid4().hex
                path=_safe_path(self.root/'credentials'/(key_id+'.dpapi'))
                path.parent.mkdir(parents=True,exist_ok=True)
                with path.open('xb') as stream:stream.write(self._crypt(key.encode('utf-8'),True))
                value['key_id']=key_id
            value.update(revision=value['revision']+1,enabled=body.get('enabled',value['enabled']))
            target=_safe_path(self.root/'services.json')
            temporary=_safe_path(self.root/('.services-'+uuid.uuid4().hex+'.tmp'))
            try:
                with temporary.open('x',encoding='utf-8') as stream:
                    json.dump(value,stream,ensure_ascii=False,indent=2);stream.flush();os.fsync(stream.fileno())
                os.replace(temporary,target)
            finally:
                if temporary.exists():temporary.unlink()
            return self.public_status()
        finally:self._lock.release()
