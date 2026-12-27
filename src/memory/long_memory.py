"""Scoped durable notes and local FTS retrieval of complete conversation text."""
from __future__ import annotations
import hashlib
import json
import re
import sqlite3
import uuid
from datetime import datetime,timezone
import memory_lifecycle as lifecycle


def now():return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def human_chat_clause(db, alias='c'):
    """Old databases predate provenance; new databases fail closed on its value."""
    columns={row['name'] for row in db.execute('PRAGMA table_info(chats)')}
    return " AND "+alias+".origin='human'" if 'origin' in columns else ''


def human_message_clause(db, alias='m'):
    columns={row['name'] for row in db.execute('PRAGMA table_info(messages)')}
    if 'origin' not in columns:return ''
    return " AND (("+alias+".role='user' AND "+alias+".origin='human') OR ("+alias+".role='assistant' AND "+alias+".origin='assistant'))"


class LongMemory:
    def __init__(self,store):
        self.store=store
        with store._connection() as db:
            db.executescript('''
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS recall_documents(
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, scope TEXT NOT NULL,
                    project_id TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
                    title TEXT NOT NULL, content TEXT NOT NULL, chat_id TEXT NOT NULL DEFAULT '',
                    message_id TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL,
                    archived INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS recall_sources(message_id TEXT PRIMARY KEY,stamp TEXT NOT NULL,status TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS recall_revisions(
                    id TEXT PRIMARY KEY,note_id TEXT NOT NULL,payload TEXT NOT NULL,reason TEXT NOT NULL,
                    actor TEXT NOT NULL,source_chat TEXT NOT NULL,created_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS recall_scope ON recall_documents(project_id,provider,model,scope,archived);
                CREATE INDEX IF NOT EXISTS recall_source_message ON recall_documents(message_id);
            ''')
            # Inspect and install FTS under the same writer lock. A second
            # executescript would commit before the column migrations below.
            had_fts=db.execute("SELECT 1 FROM sqlite_master WHERE name='recall_fts'").fetchone() is not None
            db.execute('''CREATE VIRTUAL TABLE IF NOT EXISTS recall_fts USING fts5(title,content,content='recall_documents',content_rowid='rowid',tokenize='trigram');''')
            db.execute('''CREATE TRIGGER IF NOT EXISTS recall_insert AFTER INSERT ON recall_documents BEGIN
                    INSERT INTO recall_fts(rowid,title,content) VALUES(new.rowid,new.title,new.content); END;''')
            db.execute('''CREATE TRIGGER IF NOT EXISTS recall_delete AFTER DELETE ON recall_documents BEGIN
                    INSERT INTO recall_fts(recall_fts,rowid,title,content) VALUES('delete',old.rowid,old.title,old.content); END;''')
            db.execute('''CREATE TRIGGER IF NOT EXISTS recall_update AFTER UPDATE ON recall_documents BEGIN
                    INSERT INTO recall_fts(recall_fts,rowid,title,content) VALUES('delete',old.rowid,old.title,old.content);
                    INSERT INTO recall_fts(rowid,title,content) VALUES(new.rowid,new.title,new.content); END;''')
            if not had_fts:
                # A pre-existing content table may already contain notes. Build
                # external-content FTS before migration updates fire its triggers.
                db.execute("INSERT INTO recall_fts(recall_fts) VALUES('rebuild')")
            columns={row['name'] for row in db.execute('PRAGMA table_info(recall_documents)')}
            if 'managed_by' not in columns:
                db.execute("ALTER TABLE recall_documents ADD COLUMN managed_by TEXT NOT NULL DEFAULT 'user'")
                db.execute("UPDATE recall_documents SET managed_by=COALESCE((SELECT actor FROM recall_revisions WHERE note_id=recall_documents.id ORDER BY created_at DESC LIMIT 1),'user') WHERE kind='note'")
            if 'source_refs' not in columns:db.execute("ALTER TABLE recall_documents ADD COLUMN source_refs TEXT NOT NULL DEFAULT '[]'")
            lifecycle.ensure_schema(db)

    def _context(self,project_id,provider,model):
        from store import _selection
        _selection(provider,model)
        with self.store._connection() as db:self.store._project(db,project_id)

    @staticmethod
    def _scope(project_id,provider,model):
        return "(d.scope='global' OR (d.project_id=? AND (d.scope='project' OR (d.scope='model' AND d.provider=? AND d.model=?))))",[project_id,provider,model]

    def sync(self,chat_id=None):
        """Index only completed visible messages. No private native reasoning/tools/media."""
        from native_tools import SECRET_PATTERN
        count=0
        while True:
            with self.store._connection() as db:
                human=human_chat_clause(db)
                if human:
                    # Remove derived recall material only. Child conversation
                    # history remains available through its owned result bridge.
                    db.execute("DELETE FROM recall_documents WHERE kind='archive' AND chat_id IN (SELECT c.id FROM chats c WHERE c.origin!='human')")
                    db.execute("DELETE FROM recall_sources WHERE message_id IN (SELECT m.id FROM messages m JOIN chats c ON c.id=m.chat_id WHERE c.origin!='human')")
                messages=human_message_clause(db)
                if messages:
                    db.execute("DELETE FROM recall_documents WHERE kind='archive' AND message_id IN (SELECT m.id FROM messages m WHERE NOT ("+messages.removeprefix(' AND ')+"))")
                    db.execute("DELETE FROM recall_sources WHERE message_id IN (SELECT m.id FROM messages m WHERE NOT ("+messages.removeprefix(' AND ')+"))")
                where=" AND m.chat_id=?" if chat_id else ''
                rows=db.execute('''SELECT m.*,c.project_id,c.title AS chat_title FROM messages m
                    JOIN chats c ON c.id=m.chat_id LEFT JOIN recall_sources s ON s.message_id=m.id
                    WHERE (s.message_id IS NULL OR s.stamp!=m.updated_at OR s.status!=m.status)'''+human+messages+where+
                    ' ORDER BY m.sequence LIMIT 200',(chat_id,) if chat_id else ()).fetchall()
                if not rows:break
                for row in rows:
                    db.execute('DELETE FROM recall_documents WHERE kind=? AND message_id=?',('archive',row['id']))
                    if row['status']=='complete' and row['provider'] and row['model']:
                        content=SECRET_PATTERN.sub('[疑似凭据已隐藏]',row['content'])
                        # All text remains searchable; return only bounded pieces.
                        for part,start in enumerate(range(0,len(content),3600)):
                            text=content[start:start+4000]
                            identity='history_'+row['id']+'_'+str(part)
                            title=SECRET_PATTERN.sub('[疑似凭据已隐藏]',row['chat_title'])+' · '+('用户' if row['role']=='user' else '模型答复')
                            db.execute('''INSERT INTO recall_documents(id,kind,scope,project_id,provider,model,title,content,chat_id,message_id,updated_at)
                                VALUES(?,?,?,?,?,?,?,?,?,?,?)''',(identity,'archive','model',row['project_id'],row['provider'],row['model'],title,
                                text,row['chat_id'],row['id'],row['updated_at']))
                        count+=1
                    db.execute('INSERT INTO recall_sources(message_id,stamp,status) VALUES(?,?,?) ON CONFLICT(message_id) DO UPDATE SET stamp=excluded.stamp,status=excluded.status',
                        (row['id'],row['updated_at'],row['status']))
        return count

    @staticmethod
    def _terms(query):
        tokens=[]
        short_entities={'ui','io','c++','c#','r'}
        for word in re.findall(r'[a-zA-Z0-9_]+(?:\+\+|#)?|[\u3400-\u9fff]{2,}',query[:1500]):
            if re.search(r'[\u3400-\u9fff]',word):
                tokens.extend(word[i:i+3] for i in range(max(1,len(word)-2)))
            elif len(word)>=3 or word.lower() in short_entities:tokens.append(word.lower())
        common={'what','with','this','that','please','之前','什么','如何','请问','一下','现在','这个'}
        return list(dict.fromkeys(t for t in tokens if t not in common))[:40]

    @staticmethod
    def _short_pattern(term):
        # Latin short entities must not match inside ordinary words (UI in build,
        # R in error). Chinese two-character terms retain substring matching.
        if re.search(r'[a-zA-Z0-9_]',term):
            return re.compile(r'(?<![a-zA-Z0-9_+#])'+re.escape(term)+r'(?![a-zA-Z0-9_+#])',re.IGNORECASE)
        return re.compile(re.escape(term))

    def _public(self,row,full=False,*,db=None):
        from native_tools import SECRET_PATTERN
        value={k:row[k] for k in ('id','kind','scope','title','chat_id','message_id','provider','model','updated_at','archived')}
        value['title']=SECRET_PATTERN.sub('[疑似凭据已隐藏]',value['title'])
        value['archived']=bool(value['archived'])
        value['managed_by']=row['managed_by'] if 'managed_by' in row.keys() else 'user'
        value['source_refs']=json.loads(row['source_refs']) if 'source_refs' in row.keys() else []
        if row['kind']=='note':
            value.update(lifecycle.public_fields(row))
            if value['status']=='candidate' and value['managed_by'] in lifecycle.AUTOMATED:
                value['requires_confirmation']=lifecycle.requires_confirmation(self,row)
            if db is None:
                with self.store._connection() as source_db:
                    value['source_valid']=lifecycle.source_valid(source_db,row)
            else:value['source_valid']=lifecycle.source_valid(db,row)
            value['effective_active']=value['effective_active'] and value['source_valid']
            value['subject']=SECRET_PATTERN.sub('[疑似凭据已隐藏]',value['subject'])
        content=SECRET_PATTERN.sub('[疑似凭据已隐藏]',row['content'])
        value['excerpt']=content[:500]
        if row['kind']=='archive':
            match=re.fullmatch(r'history_'+re.escape(row['message_id'])+r'_(\d+)',row['id'])
            value['source_offset']=int(match.group(1))*3600 if match else 0
            value['read_arguments']={'id':row['id'],'whole_message':True,
                                     'offset':value['source_offset'],'limit':8000}
        else:
            value['read_arguments']={'id':row['id'],'offset':0,'limit':8000}
        if full:value['content']=content
        return value

    @classmethod
    def _snippet(cls,content,query,size):
        positions=[content.lower().find(term.lower()) for term in cls._terms(query)]
        matches=[position for position in positions if position>=0]
        start=max(0,min(matches)-200) if matches else 0
        start=min(start,max(0,len(content)-size))
        return content[start:start+size],start

    def search(self,project_id,provider,model,query='',limit=20,kind='all',exclude_chat_id='',archived=False,exclude_failed_turns=False,*,status='active'):
        self._context(project_id,provider,model)
        if not isinstance(query,str) or len(query)>5000 or type(limit) is not int or not 1<=limit<=50 or kind not in ('all','note','archive') or type(archived) is not bool or type(exclude_failed_turns) is not bool:
            raise ValueError('检索参数无效。')
        if not isinstance(status,str) or status not in lifecycle.STATUSES|{'all'}:raise ValueError('记忆状态筛选无效。')
        where,args=self._scope(project_id,provider,model)
        with self.store._connection() as db:
            human=human_chat_clause(db);messages=human_message_clause(db)
            if status=='active' and not archived:where+=' AND '+lifecycle.source_sql(db)
        if status=='active' and not archived:
            where+=' AND d.archived=0 AND '+lifecycle.active_sql()
        elif status=='active':
            # Explicit legacy archived management query, never automatic recall.
            where+=' AND d.archived=1'
        else:
            where+=" AND (d.kind='note' OR d.archived=?)";args.append(int(archived))
            if status!='all':
                where+=" AND d.kind='note' AND "+(lifecycle.stale_sql() if status=='stale' else 'd.lifecycle_status=?')
                if status!='stale':args.append(status)
        where+=" AND (d.kind='note' OR EXISTS(SELECT 1 FROM chats c WHERE c.id=d.chat_id AND c.archived=0"+human+"))"
        where+=" AND (d.kind='note' OR EXISTS(SELECT 1 FROM messages m WHERE m.id=d.message_id"+messages+"))"
        if kind!='all':where+=' AND d.kind=?';args.append(kind)
        if exclude_chat_id:where+=' AND (d.kind=\'note\' OR d.chat_id!=?)';args.append(exclude_chat_id)
        if exclude_failed_turns:
            # A submitted user message is "complete" even when its reply failed.
            # Keep its archive intact for explicit history reads, but do not
            # inject that unfinished request into another task by default.
            # Recheck live state here (also used for cached semantic hits), so
            # changing a reply's status never requires rebuilding the index.
            where+=''' AND NOT (d.kind='archive' AND EXISTS(
                SELECT 1 FROM messages source JOIN messages reply ON reply.chat_id=source.chat_id
                WHERE source.id=d.message_id AND source.role='user' AND reply.role='assistant'
                  AND reply.status IN ('error','cancelled') AND reply.sequence=(
                    SELECT min(following.sequence) FROM messages following
                    WHERE following.chat_id=source.chat_id AND following.sequence>source.sequence)))'''
        tokens=self._terms(query)
        # Keep enough lexical candidates for later semantic fusion. Type is only
        # a tie-break: generic notes cannot displace a rare, relevant archive hit.
        candidate_limit=min(400,max(50,limit*8))
        with self.store._connection() as db:
            lifecycle.register_source_checks(db)
            if query.strip():
                long=[t for t in tokens if len(t)>=3 and '+' not in t and '#' not in t]
                short=[t for t in tokens if t not in long]
                rows=[]
                if long:
                    match=' OR '.join('"'+t.replace('"','""')+'"' for t in long)
                    sql='SELECT d.*,bm25(recall_fts) AS score FROM recall_fts JOIN recall_documents d ON d.rowid=recall_fts.rowid WHERE recall_fts MATCH ? AND '+where+' ORDER BY score,(d.kind=\'note\') DESC,d.updated_at DESC,d.id LIMIT ?'
                    rows=db.execute(sql,[match,*args,candidate_limit]).fetchall()
                if short:
                    patterns=[self._short_pattern(term) for term in short]
                    db.create_function('recall_short_score',2,lambda title,content:sum(bool(pattern.search(title+'\n'+content)) for pattern in patterns))
                    short_rows=db.execute('SELECT d.*,recall_short_score(d.title,d.content) AS short_score FROM recall_documents d WHERE '+where+" AND short_score>0 ORDER BY short_score DESC,(d.kind='note') DESC,d.updated_at DESC,d.id LIMIT ?",[*args,candidate_limit]).fetchall()
                    if rows:
                        ranked={row['id']:1/(60+rank) for rank,row in enumerate(rows,1)}
                        by_id={row['id']:row for row in rows}
                        for rank,row in enumerate(short_rows,1):
                            by_id[row['id']]=row;ranked[row['id']]=ranked.get(row['id'],0)+1/(60+rank)
                        coverage={}
                        for identity,row in by_id.items():
                            text=row['title']+'\n'+row['content']
                            coverage[identity]=sum(term in text.lower() for term in long)+sum(bool(pattern.search(text)) for pattern in patterns)
                        rows=[by_id[identity] for identity in sorted(ranked,key=lambda identity:(ranked[identity],coverage[identity],by_id[identity]['kind']=='note',by_id[identity]['updated_at']),reverse=True)[:candidate_limit]]
                    else:rows=short_rows
            else:rows=db.execute('SELECT d.* FROM recall_documents d WHERE '+where+' ORDER BY d.updated_at DESC LIMIT ?',[*args,limit]).fetchall()
            scope,scopeargs=self._scope(project_id,provider,model)
            scope+=' AND '+lifecycle.source_sql(db)
            scope+=" AND (d.kind='note' OR EXISTS(SELECT 1 FROM chats c WHERE c.id=d.chat_id"+human+"))"
            scope+=" AND (d.kind='note' OR EXISTS(SELECT 1 FROM messages m WHERE m.id=d.message_id"+messages+"))"
            stats=db.execute("SELECT count(CASE WHEN kind='note' AND archived=0 AND "+lifecycle.active_sql()+" THEN 1 END) AS notes,count(DISTINCT CASE WHEN kind='archive' THEN message_id END) AS archive_messages FROM recall_documents d WHERE "+scope,scopeargs).fetchone()
        rows=list(rows);semantic_hits={};retrieval='keyword';semantic_note=''
        if query.strip() and not archived and status=='active':
            import memory_settings
            if memory_settings.read(self.store.data_dir)['semantic_enabled']:
                try:
                    from semantic_memory import SemanticMemory
                    result=SemanticMemory(self.store).search(project_id,provider,model,query,limit=min(50,candidate_limit),exclude_chat_id=exclude_chat_id,kind=kind)
                    semantic_note=result.get('reason','')
                    if result.get('available'):
                        retrieval='hybrid'
                        semantic_hits={hit['id']:hit for hit in result['items'] if hit['score']>=0.30}
                        # Recheck SQL scope and current archive state even for cached vector hits.
                        ranked={row['id']:1/(60+i) for i,row in enumerate(rows,1)}
                        by_id={row['id']:row for row in rows}
                        with self.store._connection() as db:
                            lifecycle.register_source_checks(db)
                            for rank,(identity,hit) in enumerate(semantic_hits.items(),1):
                                row=db.execute('SELECT d.* FROM recall_documents d WHERE d.id=? AND '+where,[identity,*args]).fetchone()
                                if row is not None:
                                    by_id[identity]=row;ranked[identity]=ranked.get(identity,0)+1/(60+rank)
                        rows=[by_id[identity] for identity in sorted(ranked,key=ranked.get,reverse=True)[:limit]]
                except Exception:
                    semantic_note='本机语义检索暂不可用，已使用关键词检索。'
        rows=rows[:limit]
        items=[]
        with self.store._connection() as db:
            for row in rows:
                item=self._public(row,True,db=db)
                content=item.pop('content')
                hit=semantic_hits.get(item['id'])
                if hit:
                    start=min(max(0,hit['offset']-100),max(0,len(content)-500))
                    item['excerpt'],item['excerpt_offset']=content[start:start+500],start
                    item['semantic_score']=hit['score']
                else:
                    item['excerpt'],item['excerpt_offset']=self._snippet(content,query,500)
                if item['kind']=='note':
                    item['read_arguments'].update(offset=item['excerpt_offset'],
                        expected_sha256=hashlib.sha256(content.encode('utf-8')).hexdigest())
                items.append(item)
        if status=='active' and not archived:
            items=[item for item in items if item['kind']!='note' or item['effective_active']]
        return {'items':items,'counts':dict(stats),'auto_index':True,'auto_recall':True,
            'status_filter':status,
            'retrieval':retrieval,'semantic_note':semantic_note,
            'excluded_failed_turns':exclude_failed_turns,
            'note':'历史片段是当时的记录，不是已验证的当前事实；私有记录按项目、来源和精确模型隔离。'+
                ('失败/取消轮次的用户原文未自动带入；需排查该历史时用 memory_search(kind="archive") 或 memory_get(id)。' if exclude_failed_turns else '')}

    def get(self,project_id,provider,model,identity,*,offset=0,limit=None,expected_sha256='',whole_message=False):
        self._context(project_id,provider,model)
        if not isinstance(identity,str) or len(identity)>150:raise ValueError('记忆标识无效。')
        if (type(offset) is not int or offset<0 or (limit is not None and (type(limit) is not int or not 1<=limit<=16000))
                or type(whole_message) is not bool or not isinstance(expected_sha256,str)
                or (expected_sha256 and not re.fullmatch(r'[a-f0-9]{64}',expected_sha256))):
            raise ValueError('记忆分页参数无效。')
        where,args=self._scope(project_id,provider,model)
        with self.store._connection() as db:
            where+=" AND (d.kind='note' OR EXISTS(SELECT 1 FROM chats c WHERE c.id=d.chat_id"+human_chat_clause(db)+"))"
            where+=" AND (d.kind='note' OR EXISTS(SELECT 1 FROM messages m WHERE m.id=d.message_id"+human_message_clause(db)+"))"
            row=db.execute('SELECT d.* FROM recall_documents d WHERE d.id=? AND '+where,[identity,*args]).fetchone()
            if row is None:raise ValueError('未找到当前范围内的记忆。')
            result=self._public(row,True,db=db)
            if whole_message and row['kind']=='archive':
                source=db.execute("SELECT m.* FROM messages m JOIN chats c ON c.id=m.chat_id WHERE m.id=? AND m.chat_id=? AND c.project_id=? AND m.provider=? AND m.model=? AND m.status='complete'"+human_chat_clause(db)+human_message_clause(db),
                                  (row['message_id'],row['chat_id'],project_id,provider,model)).fetchone()
                if source is None:raise ValueError('原始记忆消息已不可用；未把索引片段当作全文。')
                from native_tools import SECRET_PATTERN
                result['content']=SECRET_PATTERN.sub('[疑似凭据已隐藏]',source['content'])
                result['excerpt']=result['content'][:500]
                result['updated_at']=source['updated_at']
                result['source_offset']=0
        text=result['content'];fingerprint=hashlib.sha256(text.encode('utf-8')).hexdigest()
        if expected_sha256 and fingerprint!=expected_sha256:raise ValueError('记忆内容已变化，旧分页位置失效；请重新检索。')
        if offset>len(text):raise ValueError('记忆分页起点超过原文长度。')
        # Whole-message reads are always bounded even when old callers omit a limit.
        effective=8000 if whole_message and limit is None else limit
        end=len(text) if effective is None else min(len(text),offset+effective)
        result.update(content=text[offset:end],offset=offset,total_chars=len(text),next_offset=end,
                      has_more=end<len(text),truncated=offset>0 or end<len(text),sha256=fingerprint,
                      whole_message=whole_message,offset_basis='脱敏后 Unicode 字符')
        result['read_arguments']={'id':identity,'offset':end,'limit':effective or 8000,
                                  'whole_message':whole_message,'expected_sha256':fingerprint}
        return result

    def save_note(self,project_id,provider,model,scope,title,content,reason,*,actor='user',chat_id='',message_id='',note_id=None,metadata=None,expected_revision=None):
        from native_tools import SECRET_PATTERN
        from store import _text
        self._context(project_id,provider,model)
        if actor not in ('user','model','auto'):raise ValueError('记忆写入者无效。')
        if scope not in ('model','project','global'):raise ValueError('记忆范围无效。')
        title=_text(title,'标题',200,strip=True);content=_text(content,'记忆内容',12000,strip=True)
        reason=_text(reason,'保存原因',1000,strip=True)
        if SECRET_PATTERN.search(title+'\n'+content+'\n'+reason):raise ValueError('记忆内容疑似包含凭据，未保存。')
        if chat_id:
            chat=self.store.get_chat(chat_id)
            if chat['project_id']!=project_id:raise ValueError('来源对话不属于此项目。')
            if actor!='user' and chat.get('origin','human')!='human':
                raise ValueError('委派对话不能写入普通长期记忆。')
        if message_id:
            if not chat_id:raise ValueError('指定来源消息时需要来源对话。')
            with self.store._connection() as db:
                message=db.execute('SELECT * FROM messages WHERE id=?',(message_id,)).fetchone()
            if message is None or message['chat_id']!=chat_id:raise ValueError('来源消息不属于此对话。')
            if actor!='user' and 'origin' in message.keys() and message['origin'] not in ('human','assistant'):
                raise ValueError('委派或运行时消息不能作为普通长期记忆来源。')
        identity=note_id or 'note_'+uuid.uuid4().hex
        if not re.fullmatch(r'note_[a-f0-9]{32}',identity):raise ValueError('记忆条目标识无效。')
        p='' if scope=='global' else project_id
        source=provider if scope=='model' else '';selected=model if scope=='model' else ''
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            old=db.execute('SELECT * FROM recall_documents WHERE id=?',(identity,)).fetchone()
            if old and (old['kind']!='note' or (old['scope'],old['project_id'],old['provider'],old['model'])!=(scope,p,source,selected)):
                raise ValueError('不能借更新条目更改记忆归属。')
            if not old and note_id:raise ValueError('要更新的条目不存在。')
            if old:
                lifecycle.check_revision(old,expected_revision,required=False)
                if old['lifecycle_status'] in ('superseded','retracted'):
                    raise ValueError('已替代或撤回的条目不能借编辑恢复。')
                if actor!='user' and old['managed_by']=='user':raise ValueError('自动写入不能覆盖人工条目。')
            elif expected_revision is not None:raise ValueError('新条目不能指定已有版本。')
            values=lifecycle.metadata(metadata,old)
            if actor!='user' and metadata is None and old is None:values['assertion_type']='derived'
            staged_old=old if old is not None and actor!='user' else None
            if staged_old is not None:
                identity='note_'+uuid.uuid4().hex
                supplied=metadata or {}
                values['supersedes']=list(dict.fromkeys([staged_old['id'],*supplied.get('supersedes',[])]))
                values['conflicts_with']=supplied.get('conflicts_with',[])
                values['related_revisions']=dict(supplied.get('related_revisions',{}))
                values['related_revisions'][staged_old['id']]=staged_old['revision']
                old=None
            status=old['lifecycle_status'] if old and actor=='user' else (
                'candidate' if actor!='user' or values['supersedes'] or values['conflicts_with'] else 'active')
            if old and any(values[key]!=json.loads(old[key]) for key in ('supersedes','conflicts_with')):
                status='candidate'
            if not note_id:
                duplicates=db.execute("SELECT * FROM recall_documents WHERE kind='note' AND scope=? AND project_id=? AND provider=? AND model=? AND title=? AND content=? AND archived=0 AND lifecycle_status IN (?,'active')",(scope,p,source,selected,title,content,status)).fetchall()
                for duplicate in duplicates:
                    # An identical note in use already covers this; one whose sources changed does not.
                    if lifecycle.metadata(None,duplicate)==values and (duplicate['lifecycle_status']!='active' or lifecycle.source_valid(db,duplicate)):
                        return self._public(duplicate,True)
            previous=old if old is not None else staged_old
            managed_by=previous['managed_by'] if previous and previous['managed_by']!='user' else actor
            if previous and (not chat_id or (actor=='user' and managed_by!='user')):
                chat_id,message_id=previous['chat_id'],previous['message_id']
            if old:
                db.execute('INSERT INTO recall_revisions VALUES(?,?,?,?,?,?,?)',(uuid.uuid4().hex,identity,json.dumps(dict(old),ensure_ascii=False),reason,actor,chat_id,now()))
            db.execute('''INSERT INTO recall_documents(id,kind,scope,project_id,provider,model,title,content,chat_id,message_id,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title,content=excluded.content,chat_id=excluded.chat_id,message_id=excluded.message_id,updated_at=excluded.updated_at,archived=0''',
                (identity,'note',scope,p,source,selected,title,content,chat_id,message_id,now()))
            db.execute('UPDATE recall_documents SET managed_by=?,lifecycle_status=?,revision=? WHERE id=?',(managed_by,status,old['revision']+1 if old else 1,identity))
            if staged_old is not None:
                refs=json.loads(staged_old['source_refs'])
                if staged_old['message_id'] and not any(ref.get('message_id')==staged_old['message_id'] for ref in refs):
                    refs.append({'chat_id':staged_old['chat_id'],'message_id':staged_old['message_id']})
                db.execute('UPDATE recall_documents SET source_refs=? WHERE id=?',(json.dumps(refs),identity))
            if (previous is None or staged_old is not None) and managed_by!='user' and message_id:
                source_row=db.execute('SELECT * FROM messages WHERE id=?',(message_id,)).fetchone()
                refs=refs if staged_old is not None else []
                refs.append({'chat_id':chat_id,'message_id':message_id,'time':source_row['updated_at'],
                             'sha256':lifecycle.source_hash(source_row['content'])})
                refs=list({json.dumps(ref,sort_keys=True,ensure_ascii=False):ref for ref in refs}.values())
                db.execute('UPDATE recall_documents SET source_refs=? WHERE id=?',(json.dumps(refs),identity))
            lifecycle.write_metadata(db,identity,values)
            row=db.execute('SELECT * FROM recall_documents WHERE id=?',(identity,)).fetchone()
            lifecycle.relations(db,row,values)
            if status=='active' and values['subject']:
                conflicting=db.execute("SELECT * FROM recall_documents WHERE kind='note' AND id!=? AND subject=? AND "+lifecycle.active_sql('recall_documents'),(identity,values['subject'])).fetchall()
                if any(lifecycle.same_scope(row,item) and item['content']!=content for item in conflicting):
                    raise ValueError('同主题存在不同活动条目，请先保存候选并明确替代。')
            db.execute('INSERT INTO recall_revisions VALUES(?,?,?,?,?,?,?)',(uuid.uuid4().hex,identity,json.dumps(dict(row),ensure_ascii=False),reason,actor,chat_id,now()))
        return self._public(row,True)

    def apply_maintenance(self,batch,plan,snapshot):
        """Validate every proposal, then stage candidates without changing active notes."""
        from native_tools import SECRET_PATTERN
        if not isinstance(plan,dict) or set(plan)!={'notes'} or not isinstance(plan['notes'],list):
            raise ValueError('后台整理格式无效。')
        sources={row['message_id']:row for row in batch['source']};edits=[];touched=set()
        for proposed in plan['notes']:
            if not isinstance(proposed,dict) or set(proposed)-{'id','title','content','evidence','merge_ids','metadata'}:
                raise ValueError('后台条目字段无效。')
            title=proposed.get('title');content=proposed.get('content');evidence=proposed.get('evidence');identity=proposed.get('id')
            merges=proposed.get('merge_ids',[])
            if identity is not None and (not isinstance(identity,str) or not re.fullmatch(r'note_[a-f0-9]{32}',identity)):
                raise ValueError('后台条目标识无效。')
            if not isinstance(title,str) or not title.strip() or len(title)>200 or not isinstance(content,str) or not content.strip() or len(content)>2000:
                raise ValueError('后台条目内容或长度无效。')
            if SECRET_PATTERN.search(title+'\n'+content):raise ValueError('后台条目疑似包含凭据，未保存。')
            if not isinstance(evidence,list) or not evidence or not isinstance(merges,list) or any(not isinstance(i,str) for i in merges):
                raise ValueError('后台条目依据无效。')
            refs=[]
            for ref in evidence:
                if not isinstance(ref,dict) or set(ref)!={'message_id','quote'} or not isinstance(ref['message_id'],str) or not isinstance(ref['quote'],str) or len(ref['quote'])<8 or len(ref['quote'])>1000:
                    raise ValueError('后台条目必须引用实际原文。')
                source=sources.get(ref['message_id'])
                visible=(source.get('context_before','')+source['content']) if source else ''
                if source is None or ref['quote'] not in visible or SECRET_PATTERN.search(ref['quote']):raise ValueError('后台引用不能在来源原文中核对。')
                refs.append({'chat_id':batch['chat_id'],'message_id':ref['message_id'],'quote':ref['quote'],'time':source['time'],
                             'source_offset':source.get('offset',0)-len(source.get('context_before',''))+visible.index(ref['quote'])})
            for old_id in ([identity] if identity else [])+merges:
                if old_id in touched:raise ValueError('后台整理包含重复修改。')
                old=snapshot.get(old_id)
                if old is None or old.get('managed_by') not in ('auto','model') or old['kind']!='note' or old['scope']!='model' or (old['project_id'],old['provider'],old['model'])!=(batch['project_id'],batch['provider'],batch['model']):
                    raise ValueError('后台整理不能修改手动条目或其他范围。')
                touched.add(old_id)
                refs.extend(json.loads(old.get('source_refs','[]')))
            refs=list({json.dumps(ref,sort_keys=True,ensure_ascii=False):ref for ref in refs}.values())
            values=lifecycle.metadata(proposed.get('metadata'),snapshot.get(identity) if identity else None)
            # The model may classify evidence, but relationship/version authority
            # comes only from the validated snapshot and explicit id/merge_ids.
            if proposed.get('metadata') and set(proposed['metadata']) & {'supersedes','conflicts_with','related_revisions'}:
                raise ValueError('后台关系必须通过已绑定的条目标识提出。')
            values['supersedes']=list(dict.fromkeys(([identity] if identity else [])+merges))
            values['conflicts_with']=[]
            values['related_revisions']={old_id:snapshot[old_id].get('revision',1) for old_id in values['supersedes']}
            if not (proposed.get('metadata') or {}).get('assertion_type'):values['assertion_type']='derived'
            edits.append({'id':'note_'+uuid.uuid4().hex,'title':title.strip(),'content':content.strip(),'refs':refs,'merges':merges,'metadata':values})
        changes=[]
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            bound_sources={};source_hashes={};human_filter=human_chat_clause(db)+human_message_clause(db)
            for source in batch['source']:
                current_source=db.execute('SELECT m.*,c.project_id,c.archived,p.archived AS project_archived FROM messages m JOIN chats c ON c.id=m.chat_id JOIN projects p ON p.id=c.project_id WHERE m.id=?'+human_filter,(source['message_id'],)).fetchone()
                if current_source is None or current_source['archived'] or current_source['project_archived'] or current_source['status']!='complete' or current_source['updated_at']!=source['time'] or (current_source['chat_id'],current_source['project_id'],current_source['provider'],current_source['model'])!=(batch['chat_id'],batch['project_id'],batch['provider'],batch['model']):
                    raise ValueError('来源在整理期间已变更，本批没有写入。')
                bound_sources[source['message_id']]=current_source
            for identity in touched:
                current=db.execute('SELECT * FROM recall_documents WHERE id=?',(identity,)).fetchone()
                if current is None or current['archived'] or current['updated_at']!=snapshot[identity]['updated_at'] or current['revision']!=snapshot[identity].get('revision',1) or current['managed_by'] not in ('auto','model'):
                    raise ValueError('条目在整理期间已变更，本批未覆盖新修改。')
            for edit in edits:
                identity=edit['id']
                for ref in edit['refs']:
                    source=bound_sources.get(ref['message_id'])
                    if source is not None and ref.get('time')==source['updated_at'] and 'sha256' not in ref:
                        key=ref['message_id']
                        if key not in source_hashes:source_hashes[key]=lifecycle.source_hash(source['content'])
                        ref['sha256']=source_hashes[key]
                edit['refs']=list({json.dumps(ref,sort_keys=True,ensure_ascii=False):ref for ref in edit['refs']}.values())
                if edit['metadata']['assertion_type']=='user_reported':
                    has_human=False
                    for message_id in dict.fromkeys(ref['message_id'] for ref in edit['refs']):
                        source=db.execute("SELECT m.id FROM messages m JOIN chats c ON c.id=m.chat_id WHERE m.id=? AND m.role='user'"+human_filter,(message_id,)).fetchone()
                        if source is not None:
                            has_human=True
                            break
                    if not has_human:raise ValueError('用户说法类型必须有真实用户原文依据。')
                duplicates=db.execute("SELECT * FROM recall_documents WHERE kind='note' AND scope='model' AND project_id=? AND provider=? AND model=? AND title=? AND content=? AND archived=0 AND lifecycle_status IN ('candidate','active')",
                        (batch['project_id'],batch['provider'],batch['model'],edit['title'],edit['content'])).fetchone()
                if duplicates and lifecycle.metadata(None,duplicates)==edit['metadata'] and (duplicates['lifecycle_status']!='active' or lifecycle.source_valid(db,duplicates)):continue
                db.execute('''INSERT INTO recall_documents(id,kind,scope,project_id,provider,model,title,content,chat_id,message_id,updated_at,managed_by,source_refs)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title,content=excluded.content,chat_id=excluded.chat_id,
                    message_id=excluded.message_id,updated_at=excluded.updated_at,managed_by='auto',source_refs=excluded.source_refs''',
                    (identity,'note','model',batch['project_id'],batch['provider'],batch['model'],edit['title'],edit['content'],batch['chat_id'],edit['refs'][0]['message_id'],now(),'auto',json.dumps(edit['refs'],ensure_ascii=False)))
                lifecycle.write_metadata(db,identity,edit['metadata'])
                db.execute("UPDATE recall_documents SET lifecycle_status='candidate' WHERE id=?",(identity,))
                current=db.execute('SELECT * FROM recall_documents WHERE id=?',(identity,)).fetchone()
                lifecycle.relations(db,current,edit['metadata'])
                db.execute('INSERT INTO recall_revisions VALUES(?,?,?,?,?,?,?)',(uuid.uuid4().hex,identity,json.dumps(dict(current),ensure_ascii=False),'后台提炼候选，尚未生效','auto',batch['chat_id'],now()))
                changes.append({'id':identity,'title':edit['title'],'merged':[],'proposed_supersedes':edit['metadata']['supersedes'],'status':'candidate','revision':1})
        return changes

    def transition_note(self,project_id,provider,model,identity,action,expected_revision,metadata=None):
        return lifecycle.transition(self,project_id,provider,model,identity,action,expected_revision,metadata)

    def settle_note(self,identity,actor='auto'):
        """Apply the current confirmation policy and activation checks to an automated note.
        Returns the public item, plus pending_reason for a deferred decision."""
        settled=lifecycle.settle(self,identity,actor)
        with self.store._connection() as db:
            row=db.execute('SELECT * FROM recall_documents WHERE id=?',(identity,)).fetchone()
            item=self._public(row,True,db=db) if row is not None else {'id':identity}
        if settled['pending_reason'] and item.get('status')=='candidate':
            item['pending_reason']=settled['pending_reason']
        return item

    def note_history(self,project_id,provider,model,identity):
        item=self.get(project_id,provider,model,identity)
        if item['kind']!='note':raise ValueError('历史片段没有可编辑修订。')
        with self.store._connection() as db:
            rows=db.execute('SELECT * FROM recall_revisions WHERE note_id=? ORDER BY created_at DESC LIMIT 100',(identity,)).fetchall()
        return [{'id':row['id'],'reason':row['reason'],'actor':row['actor'],'created_at':row['created_at'],
                 'item':self._public(json.loads(row['payload']),True)} for row in rows]

    def restore_note(self,project_id,provider,model,identity,revision_id,*,expected_revision=None):
        self.get(project_id,provider,model,identity)
        if not isinstance(revision_id,str):raise ValueError('修订标识无效。')
        with self.store._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT * FROM recall_revisions WHERE note_id=? AND id=?',(identity,revision_id)).fetchone()
            current=db.execute('SELECT * FROM recall_documents WHERE id=?',(identity,)).fetchone()
            if row is None or current['kind']!='note':raise ValueError('找不到该条目的修订。')
            lifecycle.check_revision(current,expected_revision,required=False)
            if current['lifecycle_status'] in ('superseded','retracted'):
                raise ValueError('已替代或撤回的条目不能借还原修订恢复。')
            old=json.loads(row['payload'])
            if any(old[key]!=current[key] for key in ('id','kind','scope','project_id','provider','model')):raise ValueError('修订归属不匹配。')
            db.execute('INSERT INTO recall_revisions VALUES(?,?,?,?,?,?,?)',(uuid.uuid4().hex,identity,json.dumps(dict(current),ensure_ascii=False),'用户还原前快照','user','',now()))
            # Restore content as a candidate. Replaying a revision never restores
            # an old state or old relation graph behind the user's back.
            managed_by=current['managed_by'] if current['managed_by']!='user' else old.get('managed_by','user')
            db.execute("UPDATE recall_documents SET title=?,content=?,chat_id=?,message_id=?,archived=0,source_refs=?,managed_by=?,lifecycle_status='candidate',revision=revision+1,updated_at=? WHERE id=?",
                (old['title'],old['content'],old['chat_id'],old['message_id'],old.get('source_refs','[]'),managed_by,now(),identity))
            values=lifecycle.metadata(None,current)
            for key in ('memory_type','subject','assertion_type','valid_from','valid_until','review_after'):
                values[key]=lifecycle.public_fields(old)[key]
            lifecycle.write_metadata(db,identity,values)
            restored=db.execute('SELECT * FROM recall_documents WHERE id=?',(identity,)).fetchone()
            db.execute('INSERT INTO recall_revisions VALUES(?,?,?,?,?,?,?)',(uuid.uuid4().hex,identity,json.dumps(dict(restored),ensure_ascii=False),'用户还原修订','user','',now()))
        return self._public(restored,True)

    def archive(self,project_id,provider,model,identity,archived):
        item=self.get(project_id,provider,model,identity)
        if item['kind']!='note' or type(archived) is not bool:raise ValueError('只能停用或恢复长期记忆条目。')
        return self.transition_note(project_id,provider,model,identity,'retract' if archived else 'restore',item['revision'])

    def _turn_neighbor(self,project_id,provider,model,item,query):
        """One adjacent turn partner, never a different model or unfinished reply."""
        if item['kind']!='archive':return None
        with self.store._connection() as db:
            source=db.execute('SELECT * FROM messages WHERE id=?',(item['message_id'],)).fetchone()
            if source is None:return None
            before=source['role']=='assistant'
            neighbor=db.execute('SELECT m.* FROM messages m JOIN chats c ON c.id=m.chat_id '
                'WHERE m.chat_id=? AND c.project_id=? AND c.archived=0 AND m.sequence'+('<' if before else '>')+'?'
                +human_chat_clause(db)+' ORDER BY m.sequence '+('DESC' if before else 'ASC')+' LIMIT 1',
                (source['chat_id'],project_id,source['sequence'])).fetchone()
            if (neighbor is None or neighbor['role']!=('user' if before else 'assistant')
                    or neighbor['status']!='complete' or (neighbor['provider'],neighbor['model'])!=(provider,model)):
                return None
            if 'origin' in neighbor.keys() and neighbor['origin']!=('human' if before else 'assistant'):return None
            identity='history_'+neighbor['id']+'_0'
            # Do not manufacture a read reference for a source that has not been indexed.
            if db.execute('SELECT 1 FROM recall_documents WHERE id=?',(identity,)).fetchone() is None:return None
        from native_tools import SECRET_PATTERN
        text=SECRET_PATTERN.sub('[疑似凭据已隐藏]',neighbor['content'])
        content,offset=self._snippet(text,query,600)
        return {'id':identity,'message_id':neighbor['id'],'role':neighbor['role'],'content':content,
                'content_offset':offset,'truncated':len(text)>600,'total_chars':len(text),
                'read_arguments':{'id':identity,'whole_message':True,'offset':offset,'limit':8000}}

    def recall(self,project_id,provider,model,query,chat_id='',max_chars=6500):
        if type(max_chars) is not int or not 2<=max_chars<=1_000_000:
            raise ValueError('检索内容字符预算必须在2到1000000之间。')
        if chat_id and self.store.get_chat(chat_id)['project_id']!=project_id:
            raise ValueError('当前对话不属于此项目。')
        rows=self.search(project_id,provider,model,query,limit=24,exclude_chat_id=chat_id,exclude_failed_turns=True)['items']
        output=[];seen_messages=set()
        for row in rows:
            if row['kind']=='archive' and row['message_id'] in seen_messages:continue
            item=self.get(project_id,provider,model,row['id'])
            if item['kind']=='note' and not item['effective_active']:continue
            selected={k:item[k] for k in ('id','kind','scope','title','chat_id','message_id','updated_at')}
            selected['content'],selected['content_offset']=self._snippet(item['content'],query,1200)
            if 'semantic_score' in row:
                start=min(row['excerpt_offset'],max(0,len(item['content'])-1200))
                selected['content']=item['content'][start:start+1200];selected['content_offset']=start
            selected['truncated']=len(item['content'])>1200
            selected['source_offset']=item.get('source_offset',0)+selected['content_offset']
            selected['read_arguments']={'id':item['id'],'whole_message':item['kind']=='archive',
                                        'offset':selected['source_offset'],'limit':8000}
            if item['kind']=='note':
                selected['read_arguments']['expected_sha256']=item['sha256']
            neighbor=self._turn_neighbor(project_id,provider,model,item,query)
            if neighbor:
                selected['turn_context']=[neighbor]
                if len(json.dumps(output+[selected],ensure_ascii=False))>max_chars:selected.pop('turn_context')
            if len(json.dumps(output+[selected],ensure_ascii=False))>max_chars:continue
            output.append(selected)
            if item['kind']=='archive':seen_messages.add(item['message_id'])
            if selected.get('turn_context'):seen_messages.add(neighbor['message_id'])
        return output
