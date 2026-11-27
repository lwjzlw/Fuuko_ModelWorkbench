"""Read the exact public source representation cited by a bound handoff."""
import re

from handoff_store import HandoffStore, HandoffError


def _source(store, chat_id, provider, model, message_id, handoff_id, source_id, expected_sha256):
    if (not isinstance(handoff_id,str) or not re.fullmatch(r'[a-f0-9]{32}',handoff_id)
            or not isinstance(source_id,str) or not 1 <= len(source_id) <= 600 or '\x00' in source_id):
        raise ValueError('接续来源需要完整的 handoff_id 和 source_id。')
    store._validate_evidence_hash(expected_sha256)
    handoffs=HandoffStore(store)
    record=handoffs.get(handoff_id,chat_id=chat_id,provider=provider,model=model)
    captured=next((item for item in record['sources'] if item['source_id']==source_id),None)
    if captured is None or captured['message_id']!=message_id:
        raise HandoffError('handoff_binding','来源不属于此接续包和消息。')
    with store._connection() as db:
        # Only _snapshot's public columns are eligible, never native/private state.
        _,_,sources=handoffs._snapshot(db,chat_id,provider,model,record['cut_sequence'])
    current=next((item for item in sources if item['source_id']==source_id),None)
    if current is None or current['sha256']!=captured['sha256']:
        raise HandoffError('handoff_stale','接续引用的原文已改变或被移除；未返回过时原文。')
    store._evidence_hash(current['text'],expected_sha256 or captured['sha256'])
    return current


def linked_handoff_scope(store,source_chat_id,handoff_id):
    """(provider, model) a handoff of a user-linked source chat is bound to.

    The caller checks the link first; read/find still verify the full binding."""
    if not isinstance(handoff_id,str) or not re.fullmatch(r'[a-f0-9]{32}',handoff_id):
        raise ValueError('接续来源需要完整的 handoff_id 和 source_id。')
    record=HandoffStore(store).get(handoff_id,chat_id=source_chat_id)
    return record['provider'],record['model']


def read(store,chat_id,provider,model,message_id,handoff_id,source_id,offset=0,limit=8000,expected_sha256=''):
    if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=16000:
        raise ValueError('接续证据分页参数无效。')
    source=_source(store,chat_id,provider,model,message_id,handoff_id,source_id,expected_sha256)
    text=source['text'];end=min(len(text),offset+limit)
    return {'chat_id':chat_id,'provider':provider,'model':model,'message_id':message_id,
            'handoff_id':handoff_id,'source_id':source_id,'source_kind':source['kind'],
            'role':source['role'],'status':source['status'],
            'message_status':source.get('message_status',source['status']),
            'tool_status':source.get('tool_status'),
            'content':text[offset:end],'offset':offset,'next_offset':end if end<len(text) else None,
            'total_chars':len(text),'truncated':offset>0 or end<len(text),
            'source_sha256':source['sha256'],'redacted':True,
            'offset_basis':'接续捕获的同一脱敏公开来源；工具来源包括名称、参数、状态和结果，不包含私有推理。'}


def find(store,chat_id,provider,model,message_id,handoff_id,source_id,query,offset=0,max_matches=5,expected_sha256=''):
    if (not isinstance(query,str) or not 1<=len(query)<=200 or not query.strip() or '\x00' in query
            or type(offset) is not int or offset<0 or type(max_matches) is not int or not 1<=max_matches<=10):
        raise ValueError('接续证据检索参数无效。')
    source=_source(store,chat_id,provider,model,message_id,handoff_id,source_id,expected_sha256)
    text=source['text'];matches=[];more=False
    for match in re.compile(re.escape(query),re.IGNORECASE).finditer(text,min(offset,len(text))):
        if len(matches)==max_matches:more=True;break
        start,end=max(0,match.start()-160),min(len(text),match.end()+360)
        matches.append({'offset':start,'end_offset':end,'match_offset':match.start(),'match_end':match.end(),
            'content':text[start:end],'read_arguments':{'message_id':message_id,'handoff_id':handoff_id,
                'source_id':source_id,'offset':start,'limit':end-start,'expected_sha256':source['sha256']}})
    return {'message_id':message_id,'handoff_id':handoff_id,'source_id':source_id,
            'source_sha256':source['sha256'],'source_kind':source['kind'],'total_chars':len(text),
            'matches':matches,'match_count':len(matches),'truncated':more,
            'next_offset':matches[-1]['match_end'] if more else None,'offset':offset,
            'query_mode':'literal_case_insensitive','scope':{'chat_id':chat_id,'provider':provider,'model':model},
            'coverage_note':'仅检索接续包捕获的同一公开来源；源工具结果本身可能只是有界预览。'}
