"use strict";
// The server owns reminders and pinning. A window only acknowledges the exact
// completed reply on screen, never an earlier stream or a background prefetch.
globalThis.MWSidebar=(()=>{
  let items=new Map(),counts={},signature='',seenTimer=0,viewKey='',ack='',catchingUp='';
  let drag=null,hover=null,moving=false;
  const expanded=new Set();
  const list=$('chatList');
  function sync(snapshot){
    if(!snapshot)return false;
    const next=JSON.stringify(snapshot),changed=signature!==next;
    if(changed){
      signature=next;counts=snapshot.subagents||{};
      items=new Map((snapshot.items||[]).map(c=>[c.id,c]));
    }
    const chat=state.chat,mid=items.get(chat?.id)?.unread_message_id;
    // Another window may have started and finished a short turn between polls.
    if(mid&&!catchingUp&&!state.runs.has(chat.id)&&!chat.messages?.some(m=>m.id===mid&&['complete','error'].includes(m.status))){
      catchingUp=mid;
      const version=state.chatVersion;
      api('/api/chat?'+new URLSearchParams({id:chat.id})).then(data=>{
        if(state.chat!==chat||state.chatVersion!==version||state.runs.has(chat.id)||data.active_run_id)return;
        state.chat=data.chat;updateView();scrollBottom();
      }).catch(()=>{}).finally(()=>{catchingUp='';});
    }
    checkVisible();
    return changed;
  }
  function visibleReply(){
    const id=state.chat?.id,mid=items.get(id)?.unread_message_id;
    if(!mid||document.hidden||!document.hasFocus()||document.querySelector('dialog[open]')||state.runs.has(id))return null;
    const msg=state.chat.messages?.find(m=>m.id===mid);
    if(!msg||!['complete','error'].includes(msg.status))return null;
    const area=$('messagesScroll'),node=$('messageList')._nodes?.get(mid);
    if(!node?.isConnected)return null;
    const bounds=area.getBoundingClientRect(),box=node.getBoundingClientRect();
    if(!box.height||box.bottom<bounds.top+12||box.bottom>bounds.bottom+4)return null;
    // A narrow-screen drawer or full-page overlay can cover a geometrically visible reply.
    if(!area.contains(document.elementFromPoint(box.left+box.width/2,box.bottom-8)))return null;
    return {id,mid};
  }
  function inspect(){
    const now=visibleReply();
    if(viewKey===(now?.mid||''))return;
    clearTimeout(seenTimer);viewKey=now?.mid||'';
    if(!now||ack===now.mid)return;
    seenTimer=setTimeout(async()=>{
      viewKey='';
      if(visibleReply()?.mid!==now.mid||ack===now.mid)return;
      ack=now.mid;
      try{
        await api('/api/chat/sidebar',{id:now.id,action:'seen',message_id:now.mid});
        await refreshActiveRuns();
      }catch{/* A later poll retries only while the reply is still visible. */}
      finally{ack='';}
    },800);
  }
  let frame=0;
  function checkVisible(){
    if(!frame)frame=requestAnimationFrame(()=>{frame=0;inspect();});
  }
  for(const event of ['focus','resize'])window.addEventListener(event,checkVisible);
  window.addEventListener('blur',()=>{clearTimeout(seenTimer);viewKey='';});
  document.addEventListener('visibilitychange',()=>{checkVisible();if(!document.hidden&&state.sidebarFeatures)refreshActiveRuns();});
  $('messagesScroll').addEventListener('scroll',checkVisible,{passive:true});
  document.addEventListener('close',checkVisible,true);
  function dot(error=false){
    const d=el('span','unread-dot'+(error?' has-error':''));
    d.role='img';d.title=error?'任务出错，尚未查看':'完成后尚未查看';d.setAttribute('aria-label',d.title);
    return d;
  }
  function decorate(row,chat,run){
    if(!state.sidebarFeatures||chat.subagent||chat.origin==='delegation'||isAuxiliaryProject(chat.project_id))return;
    const info=items.get(chat.id),line=row.querySelector('.chat-name-row'),choose=row.querySelector('.chat-select');
    row.dataset.projectId=chat.project_id;
    if(info?.unread_message_id&&!run){
      line.prepend(dot(info.result_status==='error'));row.classList.add('has-unread');
    }
    if(info?.pinned_at){
      const pin=el('span','sidebar-pin');pin.title='已置顶';pin.setAttribute('aria-label','已置顶');
      pin.append(icon('pin'));line.append(pin);
    }
    if(!run&&!chat.archived&&chat.project_id){
      choose.draggable=true;choose.title+='\n拖到项目名可移动会话';
    }
  }
  function project(head,p){
    const n=[...items.values()].filter(c=>c.project_id===p.id&&c.unread_message_id&&!chatRunState(c.id)).length;
    if(!n||state.showArchived||state.expandedProjects.has(p.id))return;
    const badge=el('span','project-unread',String(n));
    badge.title=n+' 条结果待查看';badge.setAttribute('aria-label',badge.title);
    head.querySelector('.project-chat-count')?.remove();
    head.insertBefore(badge,head.querySelector('.project-more'));
  }
  function groups(container){
    const rows=[...items.values()].filter(c=>!chatRunState(c.id)&&state.projects.some(p=>p.id===c.project_id));
    const pending=rows.filter(c=>c.unread_message_id);
    const pins=rows.filter(c=>!c.unread_message_id&&c.pinned_at).sort((a,b)=>b.pinned_at.localeCompare(a.pinned_at));
    for(const [key,title,entries] of [['unread','待查看',pending],['pinned','已置顶',pins]]){
      if(!entries.length)continue;
      const section=el('section','sidebar-priority '+key+'-group'),heading=el('div','priority-heading');
      section.setAttribute('aria-label',title);
      heading.append(el('span','',title),el('span','priority-count',String(entries.length)));
      section.append(heading);
      for(const c of entries.slice(0,expanded.has(key)?undefined:5)){
        const row=chatRow(c),caption=el('small','recent-project',c.project_name);
        caption.title=c.project_name;row.querySelector('.chat-select').append(caption);section.append(row);
      }
      if(entries.length>5)section.append(button(expanded.has(key)?'收起':'还有 '+(entries.length-5)+' 条',null,()=>{
        if(expanded.has(key))expanded.delete(key);else expanded.add(key);renderProjectTree();
      },'project-show-more'));
      container.append(section);
    }
  }
  async function act(chat,action){
    closeMenu();
    const {chat:saved}=await api('/api/chat/sidebar',{id:chat.id,action});
    if(state.chat?.id===chat.id)Object.assign(state.chat,saved);
    if(action==='file'||action==='restore')await refreshChats(chat.project_id);
    await refreshActiveRuns();
    if(action==='file')toast('已收入此项目的「子代理会话」');
    if(action==='restore')toast('已恢复为普通会话');
  }
  function dialogFor(title){
    const dialog=el('dialog','app-dialog compact sidebar-picker'),head=el('div','dialog-heading');
    const close=()=>dialog.close();
    head.append(el('h2','',title),button('','close',close,'icon-button'));
    head.lastChild.setAttribute('aria-label','关闭');
    dialog.append(head);dialog.addEventListener('close',()=>dialog.remove(),{once:true});
    document.body.append(dialog);dialog.showModal();return dialog;
  }
  async function agents(project){
    closeMenu();
    const data=await api('/api/chats?'+new URLSearchParams({project_id:project.id,subagents:'1'}));
    const dialog=dialogFor('子代理会话 · '+project.name);
    const list=el('div','sidebar-choices');dialog.append(list);
    for(const c of data.chats){
      const item=el('div','agent-item'),pick=button('',null,()=>{dialog.close();guarded(()=>loadChat(c.id));},'sidebar-choice');
      pick.append(el('strong','',c.title),el('small','',[c.subagent==='worker'?'工作台':'外部',c.model,dayLabel(c.updated_at),c.archived?'已归档':''].filter(Boolean).join(' · ')));
      item.append(pick);
      if(c.subagent==='external')item.append(button('移回主列表',null,()=>guarded(async()=>{
        await act(c,'restore');item.remove();if(!list.children.length)dialog.close();
      }),'secondary-button'));
      list.append(item);
    }
    if(!list.children.length)list.append(el('p','field-hint','暂无子代理会话'));
  }
  function projectMenu(menu,p){
    if(!counts[p.id])return;
    const entry=button('子代理会话（'+counts[p.id]+'）','folder',()=>guarded(()=>agents(p)));
    menu.insertBefore(entry,menu.children[2]);
  }
  function chatMenu(menu,chat){
    if(!state.sidebarFeatures||chat.archived||chat.subagent||chat.origin==='delegation'||isAuxiliaryProject(chat.project_id))return;
    const pinned=items.get(chat.id)?.pinned_at;
    const end=menu.lastChild;
    menu.insertBefore(button(pinned?'取消置顶':'置顶会话','pin',()=>guarded(()=>act(chat,pinned?'unpin':'pin'))),end);
    const move=button('移动到项目','folder',()=>pickTarget(chat));
    const file=button('归为子代理',null,()=>guarded(()=>act(chat,'file')));
    if(chatRunState(chat.id)){
      move.disabled=file.disabled=true;move.title=file.title='任务结束后可用';
    }
    menu.insertBefore(move,end);menu.insertBefore(file,end);
  }
  function pickTarget(chat){
    closeMenu();
    const dialog=dialogFor('移动到项目'),list=el('div','sidebar-choices');
    const find=el('input','text-input');find.placeholder='搜索项目';find.setAttribute('aria-label','搜索项目');
    dialog.append(find,list);
    const targets=state.projects.filter(p=>p.kind!=='auxiliary'&&p.id!==chat.project_id);
    function render(){
      list.replaceChildren();
      const q=find.value.trim().toLowerCase();
      for(const p of targets.filter(p=>(p.name+' '+p.path).toLowerCase().includes(q))){
        const pick=button('',null,()=>{dialog.close();guarded(()=>moveTo(chat,p));},'sidebar-choice');
        pick.append(el('strong','',p.name),el('small','',p.path));list.append(pick);
      }
      if(!list.children.length)list.append(el('p','field-hint','没有可选项目'));
    }
    find.addEventListener('input',render);render();find.focus();
  }
  async function moveTo(chat,target){
    if(moving||!target||chat.project_id===target.id)return;
    if(chatRunState(chat.id))throw new Error('请等会话结束后再移动。');
    if(state.chat?.id===chat.id&&state.memoryDirty)throw new Error('请先保存记忆面板中的修改。');
    const key=chat.project_id+'|'+chat.id,next=target.id+'|'+chat.id;
    const draft=currentComposerKey()===key?saveComposerDraft():composerDrafts.get(key);
    if(draft?.sending||draft?.attachments.some(a=>a.status==='uploading'))throw new Error('正在发送或上传附件，请稍后移动。');
    moving=true;
    try{
      await syncDrafts();
      if(draft&&draftSignature(draftWire(key,draft))!==(draftSync.synced.get(key)||''))throw new Error('草稿尚未保存，请稍后再试。');
      const {chat:saved}=await api('/api/chat/move',{id:chat.id,project_id:target.id,expected_project_id:chat.project_id});
      if(draft){
        for(const a of draft.attachments)a.id=saved.attachment_id_map?.[a.id]||a.id;
        composerDrafts.delete(key);composerDrafts.set(next,draft);
        draftSync.synced.delete(key);
        persistComposerDrafts();
      }
      if(state.chat?.id===chat.id){
        state.project=target;Object.assign(state.chat,saved);persist('project',target.id);
        for(const m of state.chat.messages||[])for(const a of m.attachments||[]){
          if(saved.attachment_id_map?.[a.id])a.id=saved.attachment_id_map[a.id];
        }
        restoreComposerDraft();renderProjects();updateView();
        await loadMemories();
      }
      state.expandedProjects.add(target.id);
      await Promise.all([refreshChats(chat.project_id,{recent:false}),refreshChats(target.id),refreshActiveRuns()]);
      toast('已移至「'+target.name+'」'+(saved.cli_detached?'。下次将开启新的 CLI 会话。':''));
      const location=list.querySelector('.project-branch .chat-row[data-chat-id="'+chat.id+'"] .chat-select');
      if(document.activeElement===document.body&&location)location.focus({preventScroll:true});
    }finally{moving=false;}
  }
  function clearHover(){hover?.classList.remove('drop-target');hover=null;}
  function clearDrag(){
    clearHover();drag?.row.classList.remove('is-dragging');drag=null;
    list.classList.remove('dragging-chat');
  }
  list.addEventListener('dragstart',e=>{
    const select=e.target.closest('.chat-select[draggable="true"]'),row=select?.closest('.chat-row');
    if(!row||moving||chatRunState(row.dataset.chatId))return;
    closeMenu();
    drag={row,id:row.dataset.chatId,project_id:row.dataset.projectId};
    e.dataTransfer.effectAllowed='move';
    e.dataTransfer.setData('application/x-mw-chat',drag.id);
    requestAnimationFrame(()=>{if(drag){row.classList.add('is-dragging');list.classList.add('dragging-chat');}});
  });
  function targetOf(e){
    const branch=e.target.closest('.project-branch');
    if(!branch||!drag||branch.dataset.projectId===drag.project_id)return;
    return state.projects.find(p=>p.id===branch.dataset.projectId&&p.kind!=='auxiliary');
  }
  list.addEventListener('dragover',e=>{
    if(!drag)return;
    const target=targetOf(e),head=target&&e.target.closest('.project-branch').querySelector('.project-tree-heading');
    if(head!==hover){clearHover();if(head){hover=head;head.classList.add('drop-target');}}
    if(target){e.preventDefault();e.dataTransfer.dropEffect='move';}
  });
  list.addEventListener('dragleave',e=>{if(!list.contains(e.relatedTarget))clearHover();});
  list.addEventListener('drop',e=>{
    if(!drag)return;
    const target=targetOf(e),chat=drag;clearDrag();
    if(!target||e.dataTransfer.getData('application/x-mw-chat')!==chat.id)return;
    e.preventDefault();guarded(()=>moveTo(chat,target));
  });
  document.addEventListener('dragend',clearDrag,true);
  window.addEventListener('blur',clearDrag);
  return {sync,checkVisible,decorate,groups,project,projectMenu,chatMenu};
})();
