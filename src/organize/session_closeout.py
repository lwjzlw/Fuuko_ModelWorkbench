"""Declarative closeout index, bound to the current human chat. Never marks done."""
from datetime import date, datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import uuid

from workspace_paths import _ordinary_chain

CATEGORIES = ('code', 'config', 'mixed', 'analysis', 'artifact')
FIELDS = {'action','category','summary','changes','checks','backups','activation','pending','waiting_for','valid_through','limitations','next_action','limit','work_path','work_node'}
BOUNDARY = '助手声明不是用户验收。回执关联只证明来源。命令启动目录、声明覆盖和执行前后摘要分开核对，均不证明实际测试覆盖。无回执为声明/未核验，不自动完成、归档或删除。'
WAIT_LABELS = {'user': '用户', 'external': '外部'}
SECRET = re.compile(r'(?i)(-----BEGIN [\w ]*PRIVATE KEY|\bBearer\s+\S+|\b(?:sk|ghp|github_pat)[-_][\w-]{12,}|\bAKIA[A-Z0-9]{16}|(?:api[_ -]?key|access[_ -]?token|refresh[_ -]?token|password|passwd|secret|密码|密钥|令牌)\s*[=:：]\s*\S+|(?<!\w)\w+://[^\s/]+:[^\s/@]+@)')
PRIVATE = {'.ssh','.aws','.azure','.kube','.gnupg','.codex','.kimi','.kimi-code','.claude','credentials','secrets','auth.json','.npmrc','.pypirc'}


def text(value, field, maximum=None, required=False):
    # The encoded record shares one transport budget across its fields.
    if maximum is None:
        maximum = MAX_PAYLOAD_CHARS
    if not isinstance(value,str) or len(value)>maximum or any(ord(c)<32 and c not in '\n\t' for c in value) or (required and not value.strip()):
        raise ValueError(field+' 类型或长度无效。')
    parts = re.split(r'[\\/\s]+',value.lower())
    if SECRET.search(value.replace('"', '').replace("'", '')) or any(p in PRIVATE or p.startswith('.env') or p.endswith(('.dpapi','.pem','.key','.pfx','.kdbx')) for p in parts):
        raise ValueError('只保存脱敏摘要和安全路径，拒绝凭据与其他助手私有数据。')
    return value.strip()


def strings(value, field, paths=False):
    if not isinstance(value,list):
        raise ValueError(field+' 须为列表。')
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
        if (value.get('running') is True or value.get('truncated') is True or value.get('timed_out') is True
                or value.get('cancelled') is True or value.get('evidence_saved') is False):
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


def pending_lines(payload):
    """Keep legacy strings intact. Only an explicit actor can identify a user wait."""
    actor = WAIT_LABELS.get(payload.get('waiting_for'))
    return [(actor + ' · ' if actor else '') + p for p in payload.get('pending', []) if isinstance(p, str) and p.strip()]


def followup_preview(node):
    """Read-only. Compare current fields with the original text, never classify prose."""
    latest = node.get('latest') or {}
    current = node['waiting_on']
    previous = '；'.join(pending_lines(latest))
    origin = None
    if node['state'] != 'done' and not node.get('archived') and (current or node['state'] == 'waiting'):
        origin = 'manual'
        if previous and current in (previous, previous[:2000]) and node['state'] != 'blocked':
            origin = latest.get('waiting_for') or 'legacy'
    counts = {'failed': 0, 'not_run': 0}
    for check in latest.get('checks', []):
        if check.get('status') in counts:
            counts[check['status']] += 1
    return {'wait_origin': origin, 'check_counts': counts}


def wait_type(node):
    # 'you' is the legacy client key for an unspecified follow-up.
    origin = node.get('wait_origin')
    return origin if origin in WAIT_LABELS else 'you'


def evidence_path(store, project, raw, *, directory=False):
    """Only ordinary project files, rechecked even for already stored references."""
    value = text(raw, 'test_dir' if directory else 'path', 1024, True).replace('\\', '/')
    root = Path(project)
    parts = [] if directory and value == '.' else value.split('/')
    if (not root.is_absolute() or str(root).startswith(('\\\\','//')) or root == root.parent
            or any(p in ('', '.', '..') or p.endswith((' ', '.')) or re.search(r'[:*?"<>|\t\n]', p)
                   or re.fullmatch(r'(?i)(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]|conin\$|conout\$)(?:\..*)?', p)
                   for p in parts)):
        raise ValueError('版次只接受项目相对路径。')
    target = root.joinpath(*parts)
    private = PRIVATE | {'.git','.private','gcloud','credentials.json','credentials.toml','id_rsa','id_ed25519','id_ecdsa'}
    data = store.data_dir
    if (any(p.lower() in private or p.lower().startswith('.env') or p.lower().endswith('.p12') for p in target.parts)
            or ((data == target or data in target.parents) and root.parent != data / 'projects')):
        raise ValueError('不支持私有数据路径。')
    try:
        if (_ordinary_chain(root, target) and target.resolve(strict=True) == target
                and (target.is_dir() if directory else target.is_file())):
            return value, target
    except (RuntimeError, OSError):
        pass
    raise ValueError('请核对项目内的普通文件或测试目录，不支持链接。')


class VersionCheck:
    """Bound work per history page. The submitted digest is never filled from the current file."""
    def __init__(self, store, db):
        self.store, self.db = store, db
        self.cache = {}
        self.remaining = 64 * 1024 * 1024

    def digest(self, path):
        if path in self.cache:
            return self.cache[path]
        before = path.lstat()
        if len(self.cache) >= 32 or before.st_size > self.remaining:
            return None
        self.remaining -= before.st_size
        self.cache[path] = None
        with path.open('rb') as stream:
            opened = os.fstat(stream.fileno())
            if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1 or not os.path.samestat(before, opened)
                    or before.st_size != opened.st_size or path.resolve(strict=True) != path):
                return None
            digest = hashlib.sha256()
            left = opened.st_size
            while left:
                chunk = stream.read(min(1048576, left))
                if not chunk:
                    return None
                digest.update(chunk)
                left -= len(chunk)
            after = path.lstat()
            if (not os.path.samestat(opened, after) or opened.st_size != after.st_size
                    or opened.st_mtime_ns != after.st_mtime_ns):
                return None
        self.cache[path] = digest.hexdigest()
        return self.cache[path]

    def annotate(self, row):
        project = None
        for check in row.get('checks', []):
            if not isinstance(check, dict) or not ('path' in check or 'test_dir' in check):
                continue
            check['version_status'] = 'unverified'
            digest = check.get('command_sha256') or check.get('sha256')
            if not digest or check.get('status') == 'not_run' or check.get('scope') == 'development_copy':
                continue
            if project is None:
                project = self.db.execute('SELECT path FROM projects WHERE id=?', (row['project_id'],)).fetchone()[0]
            try:
                _, target = evidence_path(self.store, project, check['path'])
                actual = self.digest(target)
            except (KeyError, ValueError, RuntimeError, OSError):
                continue
            if actual:
                check['version_status'] = 'matched' if actual == digest else 'stale'


CHECK_DETAILS = ('status','summary','verification','verification_label','message_id','call_id','path','sha256',
                 'test_dir','scope','command_evidence','command_sha256')


def _relative_target(root, raw):
    # Lexical only. Do not stat an untrusted absolute path, UNC share or device.
    if not isinstance(raw,str) or not raw or len(raw)>1024 or raw != raw.strip() or '\x00' in raw:
        return None
    candidate = Path(raw)
    if candidate.anchor:
        if not candidate.is_absolute() or not candidate.is_relative_to(root):
            return None
        candidate = candidate.relative_to(root)
    if '..' in candidate.parts or not candidate.parts:
        return None
    return candidate


def command_versions(native, paths):
    """Bounded read of declared regular files. Any failure leaves only the declaration."""
    if not isinstance(paths,list) or not paths or native.mode != 'full':
        return {}
    versions = VersionCheck(native.store,None)
    versions.remaining = 8 * 1024 * 1024
    captured = {}
    for value in paths[:8]:
        relative = _relative_target(native.workspace,value)
        if relative is None or len(relative.as_posix())>256:
            continue
        try:
            key, path = evidence_path(native.store,native.workspace,relative.as_posix())
            if native.path(str(path)) != path:
                continue
            digest = versions.digest(path)
            if digest:
                captured[key] = digest
        except Exception:
            # Includes denied native file access. No impact on the command.
            continue
    return captured


def _command_grade(entry, receipt, root, copy_id):
    """No script interpretation. Only terminal native launch facts and explicit target declarations."""
    if entry['status']=='not_run' or receipt.get('name')!='run_command':
        return 'source_only'
    envelope = receipt.get('result')
    result = envelope.get('result') if isinstance(envelope,dict) else None
    if (receipt.get('status')!='complete' or not isinstance(result,dict) or envelope.get('ok') is not True
            or type(result.get('exit_code')) is not int or result['exit_code']!=0 or failed(receipt)):
        return 'terminal_unverified'
    launch = result.get('launch_context')
    if (not isinstance(launch,dict) or launch.get('semantics')!='launch_only'
            or not all(isinstance(launch.get(k),str) and launch[k] for k in ('workspace','cwd'))):
        return 'launch_unverified'
    if Path(launch['workspace'])!=root or launch.get('development_copy_id')!=copy_id:
        return 'workspace_mismatch'
    if Path(launch['cwd'])!=root/entry.get('test_dir','.'):
        return 'directory_mismatch'
    arguments = receipt.get('arguments')
    declared = arguments.get('verify_paths') if isinstance(arguments,dict) else None
    if not entry.get('path') or not isinstance(declared,list) or not declared:
        return 'coverage_unverified'
    target = Path(entry['path'])
    if not any(_relative_target(root,value)==target for value in declared):
        return 'target_mismatch'
    files = result.get('verification_files')
    if isinstance(files,dict):
        for path,digest in files.items():
            if Path(path)!=target:
                continue
            if digest is None:
                return 'revision_unstable'
            if isinstance(digest,str) and re.fullmatch('[a-f0-9]{64}',digest):
                entry['command_sha256']=digest
                if entry.get('sha256',digest)!=digest:
                    return 'digest_mismatch'
                return 'revision_recorded'
    return 'target_declared'


COMMAND_LABELS = {
    'source_only':'仅关联来源，未核实检查',
    'terminal_unverified':'仅关联来源，成功终态未核实',
    'launch_unverified':'仅关联来源，启动目录未核实',
    'workspace_mismatch':'仅声明，回执工作区或开发副本不符',
    'directory_mismatch':'仅声明，命令启动目录与测试目录不符',
    'coverage_unverified':'仅声明，缺少明确的文件覆盖范围',
    'target_mismatch':'仅声明，命令声明的覆盖范围不含此文件',
    'target_declared':'启动目录与声明目标一致，命令版次未核实',
    'revision_unstable':'仅声明，命令前后文件变化或无法复核',
    'digest_mismatch':'仅声明，所报哈希与命令版次不符',
    'revision_recorded':'启动目录与声明目标一致，命令前后文件哈希一致',
}


def checks(native,db,raw):
    if not isinstance(raw,list):
        raise ValueError('checks须为列表。')
    out=[]
    for c in raw:
        if not isinstance(c,dict) or set(c)-{'status','summary','message_id','call_id','path','test_dir','sha256'} or c.get('status') not in ('passed','failed','not_run'):
            raise ValueError('检查字段或状态无效。')
        entry={'status':c['status'],'summary':text(c.get('summary'),'check.summary',required=True),'verification':'declared_unverified','verification_label':'声明/未核验'}
        if 'sha256' in c:
            if 'path' not in c or not isinstance(c['sha256'], str) or not re.fullmatch('[0-9a-fA-F]{64}', c['sha256']):
                raise ValueError('sha256 需对应 path，填写测试当时的 64 位十六进制摘要。')
            entry['sha256'] = c['sha256'].lower()
        if any(k in c for k in ('path','test_dir','message_id','call_id')):
            project = Path(db.execute('SELECT path FROM projects WHERE id=?', (native.project_id,)).fetchone()[0])
            root = Path(getattr(native,'workspace',None) or project)
            copy = getattr(native,'dev_copy',None) or {}
            copy_id = copy.get('id','')
            if root!=project or copy_id:
                if not copy_id or root==project or project not in [Path(p) for p in copy.get('origins',())]:
                    raise ValueError('当前工作目录与登记项目不一致，无法关联版次。')
                entry['scope']='development_copy'
            for key in ('path', 'test_dir'):
                if key in c:
                    entry[key], _ = evidence_path(native.store, root, c[key], directory=key == 'test_dir')
        if 'message_id' in c or 'call_id' in c:
            mid=text(c.get('message_id'),'message_id',200,True)
            cid=text(c.get('call_id'),'call_id',200,True)
            row=db.execute('''SELECT t.payload FROM message_tools t JOIN messages m ON m.id=t.message_id JOIN chats c ON c.id=m.chat_id
                WHERE m.id=? AND m.chat_id=? AND c.project_id=? AND c.origin='human' AND m.role='assistant'
                AND m.origin='assistant' AND m.provider=? AND m.model=?''',(mid,native.chat_id,native.project_id,native.provider,native.model)).fetchone()
            receipts=json.loads(row['payload']) if row else []
            candidates=[r for r in receipts if isinstance(r,dict) and r.get('call_id')==cid]
            if len(candidates)!=1 or 'result' not in candidates[0]:
                raise ValueError('证据须为当前项目当前聊天当前来源模型的真实工具回执。')
            receipt=candidates[0]
            if c['status']=='passed' and failed(receipt):
                raise ValueError('失败回执不能登记为passed。')
            grade=_command_grade(entry,receipt,root,copy_id)
            entry.update(message_id=mid,call_id=cid,verification='receipt_linked',
                         command_evidence=grade,verification_label=COMMAND_LABELS[grade])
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
    versions = VersionCheck(native.store, db)
    for r in rows:
        row={**{k:r[k] for k in r.keys() if k!='payload'},**json.loads(r['payload'])}
        versions.annotate(row)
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
        if 'work_path' in args and 'work_node' in args:
            raise ValueError('work_node 与 work_path 二选一。')
        for key in ('work_path', 'work_node'):
            if key in args and (not isinstance(args[key], str) or not args[key].strip()):
                from organization_store import OrganizationError
                raise OrganizationError('arguments', '请给出有效工作节点或省略该字段。')
    with native.store._connection() as db:
        db.execute('BEGIN IMMEDIATE' if action == 'record' else 'BEGIN')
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
        if 'waiting_for' in args:
            if not payload['pending'] or args['waiting_for'] not in ('user','external'):
                raise ValueError('waiting_for 仅可随非空 pending 指定 user 或 external。')
            payload['waiting_for'] = args['waiting_for']
        if 'valid_through' in args:
            end = args['valid_through']
            try:
                if not isinstance(end, str) or date.fromisoformat(end).isoformat() != end:
                    raise ValueError
            except ValueError:
                raise ValueError('valid_through 需为有效的本地日期 YYYY-MM-DD。') from None
            payload['valid_through'] = end
        if 'limitations' in args:
            payload['limitations'] = strings(args['limitations'], 'limitations')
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
        # File the exact record under the same lock. A rejected or stale address
        # must never leave an invisible contribution behind a failed tool call.
        if graph is not None:
            filed=graph.file_closeout(identity,p,c,payload,args.get('work_path'),args.get('work_node'),db=db,
                                      snapshot=getattr(native,'_work_snapshot',None))
            acknowledgement['work_node']=filed or {'unfiled':True,'note':'待归入。本条是本轮唯一收尾时，可在本轮用 session_organize 补上 work_path。'}
            validate_result(acknowledgement)
        if item and getattr(native.store,'work_tree',None) is not None:
            native.store.work_tree.apply_closeout(item,payload,db=db)
    return acknowledgement
