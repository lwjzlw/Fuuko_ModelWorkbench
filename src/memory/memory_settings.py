"""Local controls for memory maintenance; never provider credentials."""
import json
import os
from pathlib import Path
import threading
import uuid

LOCK=threading.RLock()
DEFAULTS={'version':1,'auto_enabled':True,'semantic_enabled':True,'idle_seconds':90,'daily_calls':12}


def read(data_dir):
    path=Path(data_dir)/'memory_settings.json'
    if not path.exists():return dict(DEFAULTS)
    if path.stat().st_size>4096:raise ValueError('记忆设置文件过大。')
    value=json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value,dict) or set(value)-set(DEFAULTS):raise ValueError('记忆设置无效。')
    result={**DEFAULTS,**value}
    if type(result['version']) is not int or result['version']!=1 or any(type(result[k]) is not bool for k in ('auto_enabled','semantic_enabled')):
        raise ValueError('记忆设置无效。')
    if type(result['idle_seconds']) is not int or not 30<=result['idle_seconds']<=3600:
        raise ValueError('整理空闲时间须为30到3600秒。')
    if type(result['daily_calls']) is not int or not 1<=result['daily_calls']<=100:
        raise ValueError('每日后台模型调用上限须为1到100次。')
    return result


def update(data_dir,values):
    if not isinstance(values,dict) or set(values)-{'auto_enabled','semantic_enabled','idle_seconds','daily_calls'}:
        raise ValueError('记忆设置字段无效。')
    with LOCK:
        current=read(data_dir);candidate={**current,**values}
        if any(type(candidate[k]) is not bool for k in ('auto_enabled','semantic_enabled')) or type(candidate['idle_seconds']) is not int or not 30<=candidate['idle_seconds']<=3600 or type(candidate['daily_calls']) is not int or not 1<=candidate['daily_calls']<=100:
            raise ValueError('记忆设置取值无效。')
        directory=Path(data_dir);directory.mkdir(parents=True,exist_ok=True)
        path=directory/'memory_settings.json';temp=path.with_name('memory-settings-'+uuid.uuid4().hex+'.tmp')
        try:
            temp.write_text(json.dumps(candidate,ensure_ascii=False,indent=2),encoding='utf-8');os.replace(temp,path)
        finally:
            if temp.exists():temp.unlink()
    return candidate
