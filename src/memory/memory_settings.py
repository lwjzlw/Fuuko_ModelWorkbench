"""Local controls for memory maintenance; never provider credentials."""
import json
import os
from pathlib import Path
import threading
import uuid

LOCK=threading.RLock()
DEFAULTS={'version':1,'auto_enabled':True,'semantic_enabled':True,'idle_seconds':90,
          'confirm_shared_notes':False}


def _validated(values):
    if (type(values['version']) is not int or values['version']!=1
            or any(type(values[k]) is not bool for k in ('auto_enabled','semantic_enabled','confirm_shared_notes'))):
        raise ValueError('记忆设置无效。')
    if type(values['idle_seconds']) is not int or values['idle_seconds']<0:
        raise ValueError('整理空闲时间须为非负整数秒。')
    return values


def read(data_dir):
    path=Path(data_dir)/'memory_settings.json'
    if not path.exists():return dict(DEFAULTS)
    if path.stat().st_size>4096:raise ValueError('记忆设置文件过大。')
    value=json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value,dict):raise ValueError('记忆设置无效。')
    # Old versions wrote a daily quota. Reading settings never rewrites the file.
    value.pop('daily_calls',None)
    if set(value)-set(DEFAULTS):raise ValueError('记忆设置无效。')
    return _validated({**DEFAULTS,**value})


def update(data_dir,values):
    if isinstance(values,dict) and 'daily_calls' in values:
        raise ValueError('记忆整理已取消每日次数限制，请移除 daily_calls。')
    if not isinstance(values,dict) or set(values)-(DEFAULTS.keys()-{'version'}):
        raise ValueError('记忆设置字段无效。')
    with LOCK:
        candidate=_validated({**read(data_dir),**values})
        # Versions before the shared-note switch reject unknown settings. Keep the
        # default file compatible, including after the user switches it back off.
        persisted=dict(candidate)
        if not persisted['confirm_shared_notes']:
            persisted.pop('confirm_shared_notes')
        directory=Path(data_dir);directory.mkdir(parents=True,exist_ok=True)
        path=directory/'memory_settings.json';temp=path.with_name('memory-settings-'+uuid.uuid4().hex+'.tmp')
        try:
            temp.write_text(json.dumps(persisted,ensure_ascii=False,indent=2),encoding='utf-8');os.replace(temp,path)
        finally:
            if temp.exists():temp.unlink()
    return candidate
