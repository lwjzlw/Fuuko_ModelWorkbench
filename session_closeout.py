"""Declarative closeout index, bound to the current human chat. Never marks done."""
from datetime import datetime, timezone
import json
import re
import uuid

CATEGORIES = ('code', 'config', 'mixed', 'analysis', 'artifact')
FIELDS = {'action','category','summary','changes','checks','backups','activation','pending','next_action','limit','work_path','work_node'}
BOUNDARY = '助手声明不是用户验收；回执仅核对来源及显式失败，不证明摘要语义。无回执为声明/未核验；不自动完成、归档或删除。'
SECRET = re.compile(r'(?i)(-----BEGIN [\w ]*PRIVATE KEY|\bBearer\s+\S+|\b(?:sk|ghp|github_pat)[-_][\w-]{12,}|\bAKIA[A-Z0-9]{16}|(?:api[_ -]?key|access[_ -]?token|refresh[_ -]?token|password|passwd|secret|密码|密钥|令牌)\s*[=:：]\s*\S+|\w+://[^\s/]+:[^\s/@]+@)')
PRIVATE = {'.ssh','.aws','.azure','.kube','.gnupg','.codex','.kimi','.kimi-code','.claude','credentials','secrets','auth.json','.npmrc','.pypirc'}


def text(value, field, maximum=2000, required=False):
    if not isinstance(value,str) or len(value)>maximum or any(ord(c)<32 and c not in '\n\t' for c in value) or (required and not value.strip()):
        raise ValueError(field+' 类型或长度无效。')
    parts = re.split(r'[\\/\s]+',value.lower())
    if SECRET.search(value.replace('"', '').replace("'", '')) or any(p in PRIVATE or p.startswith('.env') or p.endswith(('.dpapi','.pem','.key','.pfx','.kdbx')) for p in parts):
        raise ValueError('只保存脱敏摘要和安全路径，拒绝凭据与其他助手私有数据。')
    return value.strip()


def strings(value, field, paths=False):
    if not isinstance(value,list) or len(value)>100:
        raise ValueError(field+' 须为最多100项列表。')
    out=[text(v,field,required=True) for v in value]
    if paths:
        for v in out:
            if any(c in v for c in '\n\t=*?<>|"') or '://' in v or '..' in re.split(r'[\\/]',v) or ':' in v[2:]:
                raise ValueError('备份只接受安全纯路径，不接受配置值或命令。')
    return out


def context(native,db):
    if getattr(native,'mode','')!='full' or getattr(native,'delegated',False) or getattr(native,'request',{}).get('delegation_depth'):
        raise ValueError('仅供full模式当前真人聊天使用。')
    values=[getattr(native,k,'') for k in ('project_id','chat_id','assistant_message_id','provider','model','run_id')]
    if not all(isinstance(v,str) and v for v in values):
        raise ValueError('缺少当前项目、聊天、助手消息或执行归属。')
    p,c,m,provider,model,run=values
    row=db.execute('''SELECT c.project_id,c.origin AS chat_origin,m.role,m.origin,m.provider,m.model,m.status
        FROM chats c JOIN messages m ON m.chat_id=c.id WHERE c.id=? AND m.id=?''',(c,m)).fetchone()
    if row is None or row['project_id']!=p or row['chat_origin']!='human' or row['role']!='assistant' or row['origin']!='assistant' or row['provider']!=provider or row['model']!=model or row['status']!='pending':
        raise ValueError('当前真人聊天、助手消息、项目及来源模型不匹配。')
    return values


def schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS task_closeouts (
        id TEXT PRIMARY KEY,project_id TEXT NOT NULL REFERENCES projects(id),chat_id TEXT NOT NULL REFERENCES chats(id),
        message_id TEXT NOT NULL REFERENCES messages(id),provider TEXT NOT NULL,model TEXT NOT NULL,run_id TEXT NOT NULL,
        item_id TEXT,category TEXT NOT NULL,payload TEXT NOT NULL,created_at TEXT NOT NULL)''')
    db.execute('CREATE INDEX IF NOT EXISTS task_closeouts_scope ON task_closeouts(project_id,provider,model,created_at)')


def failed(value):
    if isinstance(value,dict):
        if value.get('running') is True or value.get('truncated') is True:
            return True  # Incomplete evidence must never substantiate a passed declaration.
        if value.get('ok') is False or value.get('success') is False or value.get('error') or value.get('status') in ('failed','error','cancelled','denied','timeout','timed_out','uac_declined','pending','running'):
            return True
        code=value.get('exit_code',value.get('returncode'))
        if code is not None and code!=0:
            return True
        if any(isinstance(value.get(k),str) and re.search(r'(?im)^\s*(FAILED\b|FAIL:|ERROR:)',value[k]) for k in ('stdout','stderr')):
            return True
        return any(failed(value[k]) for k in ('result','results','output') if k in value)
    return isinstance(value,list) and any(failed(v) for v in value)


def checks(native,db,raw):
    if not isinstance(raw,list) or len(raw)>100:
        raise ValueError('checks须为最多100项列表。')
    out=[]
    for c in raw:
        if not isinstance(c,dict) or set(c)-{'status','summary','message_id','call_id'} or c.get('status') not in ('passed','failed','not_run'):
            raise ValueError('检查字段或状态无效。')
        entry={'status':c['status'],'summary':text(c.get('summary'),'check.summary',required=True),'verification':'declared_unverified','verification_label':'声明/未核验'}
        if 'message_id' in c or 'call_id' in c:
            mid=text(c.get('message_id'),'message_id',200,True)
            cid=text(c.get('call_id'),'call_id',200,True)
            row=db.execute('''SELECT t.payload FROM message_tools t JOIN messages m ON m.id=t.message_id JOIN chats c ON c.id=m.chat_id
                WHERE m.id=? AND m.chat_id=? AND c.project_id=? AND c.origin='human' AND m.role='assistant'
                AND m.origin='assistant' AND m.provider=? AND m.model=?''',(mid,native.chat_id,native.project_id,native.provider,native.model)).fetchone()
            receipts=json.loads(row['payload']) if row else []
            receipt=next((r for r in receipts if r.get('call_id')==cid and 'result' in r),None)
            if receipt is None:
                raise ValueError('证据须为当前项目当前聊天当前来源模型的真实工具回执。')
            if c['status']=='passed' and failed(receipt):
                raise ValueError('失败回执不能登记为passed。')
            entry.update(message_id=mid,call_id=cid,verification='receipt_linked',verification_label='原始回执已关联；摘要语义未自动核验')
        out.append(entry)
    return out


# Leave room for native/toolbox envelopes; count the same JSON representation as
# PluginRuntime, including escaping. Payload and complete-record limits are checked
# before INSERT, not by the plugin after the connection has committed.
MAX_PAYLOAD_CHARS = 40000
MAX_RESULT_CHARS = 56000
INDEX_NOTE = '索引可能因limit或返回预算省略；可按category收窄查询。原记录保留，未返回部分不代表不存在。'


def serialized(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def result_budget():
    from work_plugins import MAX_PLUGIN_RESULT_CHARS
    return min(MAX_RESULT_CHARS, MAX_PLUGIN_RESULT_CHARS - 1024)


def validate_result(value):
    if len(serialized(value)) > result_budget():
        raise ValueError('收尾完整记录或返回体超过预算；请缩短摘要/清单，详细内容放项目报告。未保存。')
    return value


def index_result(rows, limit, total):
    return {'recent': rows, 'returned': len(rows), 'requested_limit': limit,
            'total_available': total, 'truncated': len(rows) < total,
            'note': INDEX_NOTE, 'verification_boundary': BOUNDARY}


def recent(native,db,limit,category=None):
    sql=''' FROM task_closeouts t JOIN chats c ON c.id=t.chat_id
        WHERE t.project_id=? AND t.provider=? AND t.model=? AND c.origin='human' '''
    params=[native.project_id,native.provider,native.model]
    if category:
        sql+=' AND t.category=?'
        params.append(category)
    total=db.execute('SELECT count(*)'+sql,params).fetchone()[0]
    rows=db.execute('SELECT t.*'+sql+' ORDER BY t.created_at DESC,t.id DESC LIMIT ?',(*params,limit)).fetchall()
    result=index_result([],limit,total)
    validate_result(result)
    for r in rows:
        row={**{k:r[k] for k in r.keys() if k!='payload'},**json.loads(r['payload'])}
        candidate=index_result(result['recent']+[row],limit,total)
        if len(serialized(candidate)) > result_budget():
            break  # A newest-first prefix only; never silently skip a large record.
        result=candidate
    return validate_result(result)


def call(native,args):
    if not isinstance(args,dict) or set(args)-FIELDS:
        raise ValueError('收尾字段无效。')
    action,category,limit=args.get('action','record'),args.get('category'),args.get('limit',10)
    if action not in ('record','list') or (category is not None and category not in CATEGORIES) or type(limit) is not int or not 1<=limit<=50:
        raise ValueError('action/category/limit无效，limit为1..50。')
    if action=='record' and category is None:
        raise ValueError('record必须提供category和summary。')
    graph=getattr(native.store,'work_graph',None)
    if action=='record' and graph is not None:
        # Validate where the record will be filed before saving it, so a bad path never leaves a saved record behind an error.
        import work_graph
        if args.get('work_path'):
            work_graph.split_path(args['work_path'])
        if args.get('work_node'):
            graph.node(args['work_node'])
    with native.store._connection() as db:
        db.execute('BEGIN IMMEDIATE')
        p,c,m,provider,model,run=context(native,db)
        schema(db)
        if action=='list':
            if set(args)-{'action','category','limit'}:  # work_path/work_node only file a record
                raise ValueError('list仅接受action/category/limit。')
            return recent(native,db,limit,category)
        payload={'summary':text(args.get('summary'),'summary',required=True),
                 'changes':strings(args.get('changes',[]),'changes'),'checks':checks(native,db,args.get('checks',[])),
                 'backups':strings(args.get('backups',[]),'backups',True),'activation':text(args.get('activation',''),'activation'),
                 'pending':strings(args.get('pending',[]),'pending'),'next_action':text(args.get('next_action',''),'next_action')}
        encoded=serialized(payload)
        if len(encoded) > MAX_PAYLOAD_CHARS:
            raise ValueError('收尾payload超过预算；请缩短清单，详细内容放项目报告。未保存。')
        item=None
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if {'organization_chats','organization_items'}<=tables:
            row=db.execute('''SELECT i.id FROM organization_chats c JOIN organization_items i ON i.id=c.item_id
                WHERE c.chat_id=? AND i.project_id=?''',(c,p)).fetchone()
            item=row['id'] if row else None
        identity,stamp=uuid.uuid4().hex,datetime.now(timezone.utc).isoformat()
        complete={'id':identity,'project_id':p,'chat_id':c,'message_id':m,'provider':provider,
                  'model':model,'run_id':run,'item_id':item,'category':category,'created_at':stamp,**payload}
        validate_result(index_result([complete],1,1))
        # Fixed small acknowledgement: no payload/history echo after committing.
        acknowledgement=validate_result({'id':identity,'recorded':True,'item_id':item,
            'verification_boundary':BOUNDARY,'recent':[], 'returned':0,
            'requested_limit':limit,'truncated':True,
            'note':'已登记；record不返回历史索引。请用action=list按需查询，详细记录未丢失。'})
        db.execute('''INSERT INTO task_closeouts
            (id,project_id,chat_id,message_id,provider,model,run_id,item_id,category,payload,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)''',(identity,p,c,m,provider,model,run,item,category,encoded,stamp))
    if graph is not None:
        # File the record in the work tree by content (work_path), not by the chat or project it happened in.
        try:
            filed=graph.file_closeout(identity,p,c,payload,args.get('work_path') or None,args.get('work_node') or None)
        except Exception as error:  # the record is saved; filing can be done later from the work map
            filed={'unfiled':True,'error':str(error)[:300]}
        acknowledgement['work_node']=filed or {'unfiled':True,'note':'未指定 work_path 且本会话还没有对应工作节点：记录在“待归入”，用户可在工作地图中归入。'}
    if item and getattr(native.store,'work_tree',None) is not None:
        try:
            # Goal next step / pending / state follow the newest closeout; never marks it done.
            native.store.work_tree.apply_closeout(item,payload)
        except Exception:
            pass  # The closeout itself is committed; the goal summary is derived convenience.
    return acknowledgement
