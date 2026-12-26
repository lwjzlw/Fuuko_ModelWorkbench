"""Transactional human acceptance and bounded public metadata. No model calls."""
import hashlib
import json
import re
import uuid
from organization_store import keys, text, identity, boolean, pagination, now, FIELDS


def migrate(store):
    with store._connection() as db:
        # A host and a freshly started worker can see the old schema concurrently.
        db.execute('BEGIN IMMEDIATE')
        columns = {r['name'] for r in db.execute('PRAGMA table_info(chats)')}
        for name, declaration in [('title_source', "TEXT NOT NULL DEFAULT 'unknown'"), ('title_revision', 'INTEGER NOT NULL DEFAULT 0'),
                                  ('title_locked', 'INTEGER NOT NULL DEFAULT 0 CHECK (title_locked IN (0,1))'),
                                  ('title_source_message_id', "TEXT NOT NULL DEFAULT ''"), ('session_accepted_message_id', "TEXT NOT NULL DEFAULT ''")]:
            if name not in columns:
                db.execute('ALTER TABLE chats ADD COLUMN '+name+' '+declaration)


def safe(value, maximum=200):
    from context_state import safe_text
    value = re.sub(r'-----BEGIN [^-]*(?:PRIVATE KEY|CERTIFICATE)-----.*?(?:-----END [^-]+-----|$)', '[密钥块已隐藏]', str(value), flags=re.S)
    value = re.sub(r'(?i)\bBearer\s+[^\s]+|\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+', '[令牌已隐藏]', value)
    # A credential field can contain spaces, cookie pairs or quoted secrets;
    # omit the rest of that line rather than risk exporting a partial secret.
    value = re.sub(r'''(?i)(?:api[_ -]?key|password|passwd|secret|(?:access|refresh|auth|id)[_ -]?token|token|authorization|cookie|密码|密钥)["']?\s*[:=：][^\r\n]*''', '[凭据字段行已隐藏]', value)
    value = safe_text(value)
    value = re.sub(r'(?i)[a-z]:[\\/][^\s\n，。；]*|/(?:home|Users|tmp|var)/[^\s\n，。；]*', '[本地路径]', value)
    return value[:maximum]


def automatic_title(content):
    # Literal cleaned goal excerpt, not semantic classification or inference.
    value = re.sub(r'```.*?```|https?://\S+', ' ', content, flags=re.S)
    lines = [re.sub(r'^\s*(?:#{1,6}|[-*>]|\d+[.)、])\s*', '', s).strip() for s in value.splitlines()]
    value = ' '.join(s for s in lines if s and not s.startswith('[本轮参考'))
    value = re.sub(r'^(?:你好[，,！!。 ]*|请帮我|麻烦帮我|帮我|请)', '', value).strip()
    value = safe(re.split(r'[。！？!?；;]', value, maxsplit=1)[0], 72).strip()
    return (value[:47]+'…') if len(value)>48 else value or '附件分析'


def create_item(org, db, project_id, fields, actor, source):
    fields = org.validate_fields(fields, {'kind':'task','workstream':'','state':'triage','next_action':'','waiting_on':'','result':'','archived':False})
    if 'title' not in fields:
        raise ValueError('创建正式工作项需要 title。')
    stamp = now()
    item = {'id':uuid.uuid4().hex,'project_id':project_id,**fields,'revision':1,'created_at':stamp,'updated_at':stamp}
    db.execute('INSERT INTO organization_items ('+','.join(item)+') VALUES ('+','.join('?' for _ in item)+')', tuple(item.values()))
    org.event(db,item['id'],'create',None,actor=actor,source_message_id=source)
    return item


def link_item(org, db, chat, item, actor, source):
    old = db.execute('SELECT item_id FROM organization_chats WHERE chat_id=?',(chat['id'],)).fetchone()
    if old:
        if old['item_id'] != item['id']:
            raise ValueError('会话已有正式归属；不自动移出。')
        return
    before = org.snapshot(db,item['id'])
    primary = not db.execute('SELECT 1 FROM organization_chats WHERE item_id=? AND is_primary=1',(item['id'],)).fetchone()
    db.execute('INSERT INTO organization_chats VALUES (?,?,?,?)',(chat['id'],item['id'],int(primary),now()))
    org.bump(db,item['id'])
    org.event(db,item['id'],'chat_link',before,actor=actor,source_message_id=source)


# Openers that say nothing about the work: a placeholder title waits for a later message instead.
GENERIC_OPENERS = {'继续', '继续上一个对话的工作', '继续上一个会话的工作', '继续工作', '接着做', '接着来', '开始', '你好', '在吗',
                   'continue', 'go on', 'hi', 'hello'}


def provisional_title(content):
    """Title for a placeholder-titled chat from this message, or None when the message is only a generic opener."""
    if not isinstance(content, str) or not content.strip():
        return None
    title = automatic_title(content)
    plain = re.sub(r'^(?:好的|好|嗯|行|可以|ok|okay)+', '', re.sub(r'[\s，,。.!！?？~～…]+', '', title).lower())
    if title == '附件分析' or len(plain) < 3 or plain in {re.sub(r'[\s，,。.!！?？~～…]+', '', g).lower() for g in GENERIC_OPENERS}:
        return None
    return title


PRIOR_MESSAGES_CHECKED = 30


def retitle_placeholder(db, chat, message_id):
    """The chat's first human message with real content names it, whatever the current title came from
    (placeholder, continuation, import or a rename): titles are not protected as "manual".
    Left alone: explicitly locked titles, titles already named from content ('auto': first message or the assistant), and chats
    that already had a substantive message, so a long conversation is not renamed by a later message."""
    current = db.execute('SELECT title_source,title_revision,title_locked FROM chats WHERE id=?', (chat['id'],)).fetchone()
    if current is None or current['title_locked'] or current['title_source'] == 'auto':
        return
    row = db.execute('SELECT content FROM messages WHERE id=?', (message_id,)).fetchone()
    title = provisional_title(row['content'] if row else '')
    if not title:
        return
    earlier = db.execute("""SELECT content FROM messages WHERE chat_id=? AND role='user' AND origin='human' AND id<>?
        ORDER BY sequence LIMIT ?""", (chat['id'], message_id, PRIOR_MESSAGES_CHECKED + 1)).fetchall()
    if len(earlier) > PRIOR_MESSAGES_CHECKED or any(provisional_title(r['content']) for r in earlier):
        return
    db.execute("UPDATE chats SET title=?,title_source='auto',title_revision=title_revision+1,title_source_message_id=? WHERE id=? AND title_revision=?",
               (title, message_id, chat['id'], current['title_revision']))


def accept_first(store, db, chat, message_id):
    """Inside insertion's IMMEDIATE transaction; failure rolls back message and item."""
    if chat['origin'] == 'human':
        retitle_placeholder(db, chat, message_id)
    row = db.execute("SELECT id,content FROM messages WHERE chat_id=? AND role='user' AND origin='human' ORDER BY sequence LIMIT 1",(chat['id'],)).fetchone()
    if chat['origin']!='human' or row is None or row['id']!=message_id:
        return
    # Durable acceptance marker also respects a user's later explicit unlink.
    # Retrying the same first source must not recreate or relink a work item.
    accepted = db.execute('SELECT session_accepted_message_id FROM chats WHERE id=?', (chat['id'],)).fetchone()[0]
    if accepted:
        return
    db.execute('UPDATE chats SET session_accepted_message_id=? WHERE id=?', (message_id, chat['id']))
    # The work item keeps the literal excerpt even when the chat title is still a placeholder.
    current = db.execute('SELECT title,title_source FROM chats WHERE id=?', (chat['id'],)).fetchone()
    title = provisional_title(row['content']) or (current['title'] if current and current['title_source'] != 'placeholder' else automatic_title(row['content']))
    # 辅助工作 chats (tests, comparisons a model started) get no work item of their own, like a sub-agent's.
    project = db.execute('SELECT kind FROM projects WHERE id=?', (chat['project_id'],)).fetchone()
    if chat['subagent'] or (project is not None and project['kind'] == 'auxiliary'):
        return
    if not db.execute('SELECT 1 FROM organization_chats WHERE chat_id=?',(chat['id'],)).fetchone():
        item = create_item(store.organization,db,chat['project_id'],{'title':title,'state':'triage'},'system',message_id)
        link_item(store.organization,db,chat,item,'system',message_id)


def bound_chat(store, db, chat_id, project_id):
    chat = dict(store._chat(db,chat_id))
    if chat['origin']!='human' or chat['project_id']!=project_id:
        raise ValueError('只允许当前项目真人会话。')
    return chat


def title_change(db, chat, title, revision, source):
    title = text(title,'标题',200,False)
    if chat['title_locked']:
        raise ValueError('用户已固定标题，请保留标题，其他会话整理操作可单独提交。')
    if chat['title_source'] != 'placeholder' and revision is None:
        raise ValueError('修改已有标题需要 title_revision；先查询当前版本。')
    if revision is not None and (type(revision) is not int or revision!=chat['title_revision']):
        raise ValueError('title_revision 冲突。')
    changed = db.execute("UPDATE chats SET title=?,title_source='auto',title_revision=title_revision+1,title_source_message_id=? WHERE id=? AND title_revision=?",(title,source,chat['id'],chat['title_revision'])).rowcount
    if changed!=1:
        raise ValueError('标题已改变，未覆盖。')


def organize(native, args, *, work=None):
    keys(args,{'title','title_revision','work_item','note','formal_action','item_id','revision','fields'})
    action = args.get('formal_action','query')
    if action not in ('query','create','link','update') or (action=='query' and set(args)&{'item_id','revision','fields'}):
        raise ValueError('正式字段需要明确 formal_action。')
    if 'title_revision' in args and 'title' not in args:
        raise ValueError('title_revision 需要 title。')
    store, org = native.store, native.store.organization
    source = getattr(native,'assistant_message_id','') or ''
    if action != 'query' and not source:
        raise ValueError('正式工作项变更需要当前助手消息来源。')
    changed = []
    with org.connection(True) as db:
        if getattr(native, 'cli_session_bound', False):
            # Validate the run's pending message and exact source inside the
            # same write transaction, not just at HTTP admission time.
            import session_closeout
            session_closeout.context(native, db)
        chat = bound_chat(store,db,native.chat_id,native.project_id)
        if source and not db.execute("SELECT 1 FROM messages WHERE id=? AND chat_id=? AND role='assistant' AND origin='assistant'",(identity(source),chat['id'])).fetchone():
            raise ValueError('助手来源消息无效。')
        if 'title' in args:
            title_change(db,chat,args['title'],args.get('title_revision'),source)
            changed.append('title')
        if 'work_item' in args or 'note' in args:
            current = store._attribution(db,chat['id']) or {}
            item = text(args.get('work_item',current.get('work_item','')),'work_item',80)
            if any(ord(c) < 32 for c in item):
                raise ValueError('旧短标签不能含控制字符。')
            note = text(args.get('note',current.get('note','') if item else ''),'note',500)
            if not item and note:
                raise ValueError('设置备注需要 work_item。')
            if item:
                db.execute('INSERT INTO chat_attribution VALUES (?,?,?,?) ON CONFLICT(chat_id) DO UPDATE SET work_item=excluded.work_item,note=excluded.note,updated_at=excluded.updated_at',(chat['id'],item,note,now()))
            else:
                db.execute('DELETE FROM chat_attribution WHERE chat_id=?',(chat['id'],))
            changed.append('attribution')
        if action=='create':
            if set(args)&{'item_id','revision'} or db.execute('SELECT 1 FROM organization_chats WHERE chat_id=?',(chat['id'],)).fetchone():
                raise ValueError('会话已有正式归属或 create 参数冲突。')
            fields = args.get('fields',{})
            keys(fields,FIELDS,{'title'})
            item = create_item(org,db,chat['project_id'],fields,'assistant',source)
            link_item(org,db,chat,item,'assistant',source)
            changed.append('formal_item')
        elif action in ('link','update'):
            if 'item_id' not in args or 'revision' not in args:
                raise ValueError('需要 item_id 和 revision。')
            item = org.checked(db,args['item_id'],args['revision'])
            if item['project_id']!=chat['project_id']:
                raise ValueError('工作项不属于当前项目。')
            if action=='link':
                if 'fields' in args:
                    raise ValueError('link 不接受 fields。')
                link_item(org,db,chat,item,'assistant',source)
            else:
                if not db.execute('SELECT 1 FROM organization_chats WHERE chat_id=? AND item_id=?',(chat['id'],item['id'])).fetchone():
                    raise ValueError('只能更新当前正式归属。')
                fields = args.get('fields',{})
                keys(fields,FIELDS)
                if not fields:
                    raise ValueError('update 需要 fields。')
                values = org.validate_fields(fields,item)
                before = org.snapshot(db,item['id'])
                db.execute('UPDATE organization_items SET '+','.join(k+'=?' for k in fields)+' WHERE id=?',(*[values[k] for k in fields],item['id']))
                org.bump(db,item['id'])
                org.event(db,item['id'],'update',before,actor='assistant',source_message_id=source)
            changed.append('formal_item')
        chat = dict(store._chat(db,chat['id']))
        attribution = store._attribution(db,chat['id'])
        item = db.execute('SELECT i.* FROM organization_items i JOIN organization_chats l ON i.id=l.item_id WHERE l.chat_id=?',(chat['id'],)).fetchone()
        formal = org.public_item(db,item) if item else None
        # Bounded candidate projection: do not repeat every item's long result
        # field and exceed the plugin envelope after a successful transaction.
        candidates = [dict(r) for r in db.execute('SELECT id,title,revision,state,archived FROM organization_items WHERE project_id=? AND archived=0 ORDER BY updated_at DESC,id LIMIT 40',(chat['project_id'],))]
        tree = {}
        if work is not None:
            tree = store.work_graph.organize_chat(db, chat['project_id'], chat['id'], work, getattr(native, '_work_snapshot', None), source)
            if 'work_plan' in tree:
                changed.append('work_plan')
            elif work.get('work_path') or work.get('work_node'):
                changed.append('work_node')
    return {**tree,'chat_id':chat['id'],'title':chat['title'],'title_source':chat['title_source'],'title_revision':chat['title_revision'],
            'title_editable':not chat['title_locked'],'title_locked':bool(chat['title_locked']),
            'title_revision_required':chat['title_source']!='placeholder',
            'title_source_message_id':chat['title_source_message_id'],'attribution':attribution,'formal_item':formal,'formal_items':candidates,'changed':changed}


def inventory(native,args):
    keys(args,{'all_projects','include_archived','include_first_human','query','limit','offset'})
    all_projects = boolean(args.get('all_projects',False),'all_projects')
    archived = boolean(args.get('include_archived',False),'include_archived')
    excerpt = boolean(args.get('include_first_human',False),'include_first_human')
    limit,offset = args.get('limit',25),args.get('offset',0)
    pagination(limit,offset)
    query = text(args.get('query',''),'query',200).lower()
    store = native.store
    with store.organization.connection() as db:
        bound_chat(store,db,native.chat_id,native.project_id)
        rows = db.execute("""SELECT c.id,c.project_id,c.title,c.title_source,c.title_revision,c.title_locked,c.title_source_message_id,c.created_at,c.updated_at,c.archived,p.name AS project_name,l.item_id FROM chats c JOIN projects p ON p.id=c.project_id LEFT JOIN organization_chats l ON l.chat_id=c.id WHERE c.origin='human' AND (? OR c.project_id=?) AND (? OR c.archived=0) AND (?='' OR instr(lower(c.title||' '||p.name),?)>0) ORDER BY c.created_at,c.id LIMIT ? OFFSET ?""",(all_projects,native.project_id,archived,query,query,limit+1,offset)).fetchall()
        result = []
        for row in rows[:limit]:
            chat = dict(row)
            chat['archived'] = bool(chat['archived'])
            chat['title_locked'] = bool(chat['title_locked'])
            chat['title'],chat['project_name'] = safe(chat['title']),safe(chat['project_name'])
            item = store.organization.row(db,chat['item_id']) if chat['item_id'] else None
            chat['formal_item'] = {k:safe(item[k]) if k=='title' else item[k] for k in ('id','title','revision','state','archived')} if item else None
            legacy = store._attribution(db,chat['id'])
            chat['legacy_attribution'] = {k:safe(legacy[k],500) for k in ('work_item','note')} if legacy else None
            if excerpt:
                first = db.execute("SELECT id,content FROM messages WHERE chat_id=? AND role='user' AND origin='human' ORDER BY sequence LIMIT 1",(chat['id'],)).fetchone()
                sanitized = safe(first['content'],1000001) if first else ''
                chat['first_human'] = {'source_id':'message:'+first['id'],'message_id':first['id'],'excerpt':sanitized[:320],'truncated':len(sanitized)>320,'redacted':sanitized!=first['content']} if first else None
            if sum(len(json.dumps(r, ensure_ascii=False)) for r in result) + len(json.dumps(chat, ensure_ascii=False)) > 45000:
                break
            result.append(chat)
    return {'chats':result,'next_offset':offset+len(result) if len(rows)>len(result) else None,'scope':'all_projects' if all_projects else 'current_project','include_archived':archived,'notice':'只读脱敏白名单；摘录不代表完整阅读或分类授权。'}


PLAN_TTL_SECONDS = 24 * 60 * 60
GROUP_RULE = '同批 new_triage 的规范化标题完全相同则共用一个新 triage 工作项；不按关键词或语义合并。'


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def _plans(db):
    # Lazy independent ledger: no change to schema version 10.
    db.execute('''CREATE TABLE IF NOT EXISTS session_classification_plans (
        preview_hash TEXT PRIMARY KEY, project_id TEXT NOT NULL, chat_id TEXT NOT NULL,
        provider TEXT NOT NULL, model TEXT NOT NULL, assistant_message_id TEXT NOT NULL,
        payload TEXT NOT NULL, created_at TEXT NOT NULL, applied_at TEXT NOT NULL DEFAULT '',
        confirmation_message_id TEXT NOT NULL DEFAULT '', confirmation_call_id TEXT NOT NULL DEFAULT '',
        result_json TEXT NOT NULL DEFAULT '')''')


def _assistant_source(native, db):
    source = identity(getattr(native, 'assistant_message_id', ''))
    row = db.execute("SELECT * FROM messages WHERE id=? AND chat_id=? AND role='assistant' AND origin='assistant'",
                     (source, native.chat_id)).fetchone()
    if row is None or row['provider'] != getattr(native, 'provider', None) or row['model'] != getattr(native, 'model', None):
        raise ValueError('需要当前聊天真实助手及精确 provider/model 来源。')
    return dict(row)


def _classification_snapshot(store, db, chat):
    old = db.execute('SELECT i.id,i.revision FROM organization_chats l JOIN organization_items i ON l.item_id=i.id WHERE l.chat_id=?', (chat['id'],)).fetchone()
    version = {'updated_at':chat['updated_at'], 'title_revision':chat['title_revision'],
               'title_source':chat['title_source'], 'title_sha256':hashlib.sha256(chat['title'].encode()).hexdigest(),
               'archived':bool(chat['archived'])}
    legacy = store._attribution(db, chat['id'])
    version['legacy_sha256'] = hashlib.sha256(_canonical(legacy).encode()).hexdigest()
    public_legacy = {k:safe(v,500) if isinstance(v,str) else v for k,v in legacy.items()} if legacy else None
    return dict(old) if old else None, version, public_legacy


def classification_preview(native,args):
    keys(args,{'mappings'},{'mappings'})
    mappings = args['mappings']
    if not isinstance(mappings,list) or not 1<=len(mappings)<=100:
        raise ValueError('mappings 须为 1–100 项。')
    store,org = native.store,native.store.organization
    rows,seen = [],set()
    with org.connection(True) as db:
        bound_chat(store,db,native.chat_id,native.project_id)
        assistant = _assistant_source(native, db)
        for mapping in mappings:
            keys(mapping,{'chat_id','item_id','new_triage','reason','source_id'},{'chat_id','reason','source_id'})
            chat_id = identity(mapping['chat_id'])
            if chat_id in seen:
                raise ValueError('重复会话映射。')
            seen.add(chat_id)
            chat = bound_chat(store,db,chat_id,native.project_id)
            reason = text(mapping['reason'],'reason',1000,False)
            source = text(mapping['source_id'],'source_id',100,False)
            message_id = identity(source.removeprefix('message:'))
            if not db.execute("SELECT 1 FROM messages WHERE id=? AND chat_id=? AND role='user' AND origin='human'",(message_id,chat_id)).fetchone():
                raise ValueError('source_id 必须引用该会话真人消息。')
            if ('item_id' in mapping)==('new_triage' in mapping):
                raise ValueError('只能提供 item_id 或 new_triage 之一。')
            if 'item_id' in mapping:
                item = org.row(db,mapping['item_id'])
                if item['project_id']!=chat['project_id']:
                    raise ValueError('只能映射同项目工作项。')
                target = {'item_id':item['id'],'revision':item['revision'],'title':safe(item['title'])}
            else:
                new = mapping['new_triage']
                keys(new,{'title'},{'title'})
                title = text(new['title'],'title',200,False)
                if safe(title,200) != title:
                    raise ValueError('新工作项标题含需脱敏内容，请改用安全标题。')
                target = {'new_triage':{'title':title,'state':'triage'}}
            old, version, legacy = _classification_snapshot(store, db, chat)
            if old and old['id'] != target.get('item_id'):
                raise ValueError('已有正式归属不可隐式移出；本接口首版仅关联未归属会话。')
            rows.append({'chat_id':chat_id,'old_title':safe(chat['title']), 'old_item':old,
                         'old_version':version, 'old_legacy':legacy, 'target':target,
                         'reason':safe(reason,1000),'source_id':'message:'+message_id,
                         'changes':[] if old else ['formal_item_link'],
                         'preserve':['title','state','archived','legacy_attribution']})
        rows.sort(key=lambda r:r['chat_id'])
        context = {'project_id':native.project_id, 'chat_id':native.chat_id,
                   'provider':assistant['provider'], 'model':assistant['model'],
                   'assistant_message_id':assistant['id']}
        encoded = _canonical({'context':context, 'mappings':rows, 'group_rule':GROUP_RULE})
        if len(encoded) > 45000:
            raise ValueError('预览输出超过安全预算，请拆成更小批次；未应用任何改动。')
        digest = hashlib.sha256(encoded.encode()).hexdigest()
        _plans(db)
        db.execute('''INSERT OR IGNORE INTO session_classification_plans
            (preview_hash,project_id,chat_id,provider,model,assistant_message_id,payload,created_at)
            VALUES (?,?,?,?,?,?,?,?)''', (digest, native.project_id, native.chat_id,
                assistant['provider'], assistant['model'], assistant['id'], encoded, now()))
        plan = db.execute('SELECT created_at,applied_at FROM session_classification_plans WHERE preview_hash=?', (digest,)).fetchone()
    return {'preview_hash':digest,'mappings':rows,'context':context,'group_rule':GROUP_RULE,
            'created_at':plan['created_at'], 'expires_after_seconds':PLAN_TTL_SECONDS,
            'applied':bool(plan['applied_at']),'requires_user_confirmation':True,'apply_available':True,
            'confirmation_phrase':'确认应用 '+digest,
            'confirmation_instruction':'先向用户展示完整 mappings，再用 ask_user 的 question 明确包含此 hash，并让用户选择精确 confirmation_phrase；持久化回执后才可 apply。'}


def _confirmation(db, plan, message_id, call_id):
    row = db.execute('''SELECT m.*,t.payload FROM messages m JOIN message_tools t ON t.message_id=m.id
        WHERE m.id=? AND m.chat_id=? AND m.role='assistant' AND m.origin='assistant'
        AND m.provider=? AND m.model=?''', (identity(message_id),plan['chat_id'],plan['provider'],plan['model'])).fetchone()
    origin = db.execute('SELECT sequence FROM messages WHERE id=?', (plan['assistant_message_id'],)).fetchone()
    if row is None or origin is None or row['sequence'] < origin['sequence']:
        raise ValueError('没有同聊天、同来源助手的持久化确认回执。')
    call_id = text(call_id,'confirmation_call_id',300,False)
    try:
        tools = json.loads(row['payload'])
    except (ValueError,TypeError):
        raise ValueError('确认回执损坏。') from None
    matches = [t for t in tools if isinstance(t,dict) and t.get('call_id') == call_id]
    if len(matches) != 1:
        raise ValueError('确认调用不存在或不唯一。')
    tool = matches[0]
    args, result = tool.get('arguments'), tool.get('result')
    if isinstance(result,dict) and set(result) >= {'ok','result'}:
        result = result['result'] if result['ok'] is True else None
    if (tool.get('name') != 'ask_user' or tool.get('status') != 'complete'
            or not isinstance(args,dict) or not isinstance(args.get('question'),str)
            or plan['preview_hash'] not in args['question']
            or not isinstance(result,dict) or result.get('from') != 'user'
            or result.get('answer') != '确认应用 '+plan['preview_hash']):
        raise ValueError('必须由真实用户精确确认此预览 hash；模型参数不是确认。')
    return call_id


def classification_apply(native,args):
    from datetime import datetime, timezone
    keys(args, {'preview_hash','confirmation_message_id','confirmation_call_id'},
         {'preview_hash','confirmation_message_id','confirmation_call_id'})
    digest = text(args['preview_hash'],'preview_hash',64,False)
    if not re.fullmatch('[0-9a-f]{64}',digest):
        raise ValueError('preview_hash 无效。')
    store, org = native.store, native.store.organization
    with org.connection(True) as db:
        bound_chat(store,db,native.chat_id,native.project_id)
        assistant = _assistant_source(native,db)
        _plans(db)
        found = db.execute('SELECT * FROM session_classification_plans WHERE preview_hash=?',(digest,)).fetchone()
        if found is None:
            raise ValueError('预览不存在。')
        plan = dict(found)
        if (plan['project_id'],plan['chat_id'],plan['provider'],plan['model']) != (native.project_id,native.chat_id,assistant['provider'],assistant['model']):
            raise ValueError('预览不属于当前聊天/项目/来源。')
        call_id = _confirmation(db,plan,args['confirmation_message_id'],args['confirmation_call_id'])
        if plan['applied_at']:
            if (plan['confirmation_message_id'],plan['confirmation_call_id']) != (args['confirmation_message_id'],call_id):
                raise ValueError('批次已由另一确认回执应用。')
            return dict(json.loads(plan['result_json']), idempotent=True)
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(plan['created_at'].replace('Z','+00:00'))).total_seconds()
        if not 0 <= age <= PLAN_TTL_SECONDS:
            raise ValueError('预览已过期，请重新预览和确认。')
        if hashlib.sha256(plan['payload'].encode()).hexdigest() != digest:
            raise ValueError('预览内容校验失败。')
        rows = json.loads(plan['payload'])['mappings']
        # Validate every original value BEFORE any item revision can be bumped.
        for row in rows:
            chat = bound_chat(store,db,row['chat_id'],native.project_id)
            old,version,legacy = _classification_snapshot(store,db,chat)
            if (old,version,legacy) != (row['old_item'],row['old_version'],row['old_legacy']):
                raise ValueError('会话或旧工作项已变化；整批拒绝，请重新预览。')
            source = identity(row['source_id'].removeprefix('message:'))
            if not db.execute("SELECT 1 FROM messages WHERE id=? AND chat_id=? AND role='user' AND origin='human'",(source,chat['id'])).fetchone():
                raise ValueError('原始真人来源已失效。')
            target = row['target']
            if 'item_id' in target:
                item = org.checked(db,target['item_id'],target['revision'])
                if item['project_id'] != native.project_id or (old and old['id'] != item['id']):
                    raise ValueError('目标工作项越界或已有正式归属。')
            elif old:
                raise ValueError('已有正式归属不可移出。')
        groups,results = {},[]
        for row in rows:
            target = row['target']
            if 'new_triage' in target:
                title = target['new_triage']['title']
                if title not in groups:
                    groups[title] = create_item(org,db,native.project_id,{'title':title,'state':'triage'},'assistant',assistant['id'])
                item = groups[title]
            else:
                item = org.row(db,target['item_id'])
            link_item(org,db,{'id':row['chat_id']},item,'assistant',assistant['id'])
            results.append({'chat_id':row['chat_id'],'item_id':item['id'],
                            'action':'unchanged' if row['old_item'] else 'linked',
                            'created_in_batch':'new_triage' in target})
        for row in results:
            row['item_revision'] = org.row(db,row['item_id'])['revision']
        result = {'preview_hash':digest,'applied':True,'idempotent':False,'results':results,
                  'group_rule':GROUP_RULE,'preserved':['title','state','archived','legacy_attribution'],
                  'confirmation_message_id':args['confirmation_message_id'],'confirmation_call_id':call_id}
        db.execute('''UPDATE session_classification_plans SET applied_at=?,confirmation_message_id=?,
            confirmation_call_id=?,result_json=? WHERE preview_hash=?''',
            (now(),args['confirmation_message_id'],call_id,_canonical(result),digest))
    return result


def handoff_status(native,args):
    keys(args,{'chat_id'})
    return native.store.session_handoff_metadata(args.get('chat_id',native.chat_id),native.project_id)
