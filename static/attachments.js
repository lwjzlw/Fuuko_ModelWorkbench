"use strict";

const composerDrafts=new Map();
const attachmentCache=new Map();
// Temporary and window-local. A reload keeps the protection, a fresh window
// starts with the usual Enter-to-send behaviour.
function composerProtected(){return document.getElementById('protectInput')?.getAttribute('aria-pressed')==='true';}
function bindComposerProtection(){
  const toggle=$('protectInput'),input=$('promptInput');
  const set=enabled=>{
    toggle.setAttribute('aria-pressed',String(enabled));
    toggle.title=enabled?'Enter 换行，Ctrl / ⌘ + Enter 发送，点击发送需确认。再次点击关闭。':'临时防误发，Enter 换行，点击发送需确认';
    $('sendMessage').title=enabled?'确认发送（Ctrl / ⌘ + Enter 直接发送）':'发送消息';
  };
  let enabled=false;
  try{enabled=sessionStorage.getItem('workbench-protect-input')==='1';}catch{}
  set(enabled);
  toggle.addEventListener('click',()=>{
    const next=!composerProtected();set(next);
    try{sessionStorage.setItem('workbench-protect-input',next?'1':'0');}catch{}
    toast(next?'Enter 换行，Ctrl / ⌘ + Enter 直接发送，点击发送需确认':'已恢复 Enter 发送');
    input.focus({preventScroll:true});
  });
  input.addEventListener('compositionstart',()=>{input._composing=true;});
  input.addEventListener('compositionend',()=>{input._composing=false;input._compositionEnd=performance.now();});
}
function composingPrompt(e){
  const input=$('promptInput');
  return e?.isComposing||e?.keyCode===229||input._composing||performance.now()-input._compositionEnd<80;
}
const composerSubmissions=new WeakSet();
async function submitComposer(action,shortcut=false){
  const draft=composerDraft();
  if(composingPrompt()||composerSubmissions.has(draft))return;
  if(!shortcut&&composerProtected()&&!window.confirm('防误发已开启。现在发送输入框中的内容？'))return;
  composerSubmissions.add(draft);
  try{await guarded(action);}finally{composerSubmissions.delete(draft);updateComposer();}
}
const draftSync={synced:new Map(),pending:new Map(),failed:new Set(),timer:null,savedAt:''};
function draftIdentity(){return crypto.randomUUID().replaceAll('-','');}
function currentComposerKey(){return state.project?.id?state.project.id+'|'+(state.chat?.id||'new'):'';}
function composerDraft(key=currentComposerKey()){
  if(!composerDrafts.has(key))composerDrafts.set(key,{text:'',files:[],attachments:[],sending:false});
  return composerDrafts.get(key);
}
function draftContent(d){return Boolean(d?.text.trim()||d?.files.length||d?.attachments.length);}
function readComposerDraft(row){
  const settings=row.settings||null;
  const d={text:String(row.text||''),files:Array.isArray(row.files)?row.files:[],sending:false,settings,
    editId:row.edit_id,receiptSeq:row.receipt_seq||0,
    questionId:settings?.question_id||null,teamAssist:settings?.team_assist===true,
    teamSelection:settings?.team_selection,teamAssistSettings:settings?.team_assist_settings,
    attachments:(row.attachments||[]).map(a=>({...a,localId:a.localId||'draft-'+a.id,
      status:a.id?'ready':'error',error:a.id?'':'上传未完成，请移除后重新选择。'}))};
  d.settingsOnly=Boolean(settings&&!draftContent(d));
  return d;
}
try{
  for(const [key,row] of JSON.parse(sessionStorage.getItem('workbench-composer-drafts')||'[]')){
    if(typeof key==='string'&&row&&Array.isArray(row.attachments)){
      const draft=readComposerDraft(row);
      composerDrafts.set(key,draft);
      if(row.synced)draftSync.synced.set(key,draftSignature(draftWire(key,draft)));
    }
  }
}catch{}
function currentDraftSettings(d){
  const team=globalThis.MWTeam,selection=team?.selection?.(),override=team?.draftEffort?.();
  return {
    ...(state.provider&&state.model?{provider:state.provider,model:state.model}:{}),
    effort:(state.chat?state.chat.effort:state.effortDraft)||'',
    team_assist:Boolean(state.chat?state.chat.team_assist:d.teamAssist),
    ...(!state.chat&&d.teamAssistSettings?{team_assist_settings:d.teamAssistSettings}:{}),
    ...(selection?{team_selection:selection}:{}),
    ...(selection&&override!==undefined?{team_effort:override}:{}),
    ...(d.questionId&&d.text.trim()?{question_id:d.questionId}:{})
  };
}
function cacheComposerDrafts(){
  for(const d of composerDrafts.values())if(!draftContent(d)&&!d.settingsOnly)d.settings=null;
  const rows=[...composerDrafts].filter(([key,d])=>key&&(draftContent(d)||d.settingsOnly))
    .map(([key,d])=>[key,{text:d.text,files:d.files,attachments:d.attachments,settings:d.settings,
      edit_id:d.editId,receipt_seq:d.receiptSeq,
      synced:draftSync.synced.get(key)===draftSignature(draftWire(key,d))&&d.attachments.every(a=>a.status==='ready')}]);
  try{sessionStorage.setItem('workbench-composer-drafts',JSON.stringify(rows));}catch{}
}
function persistComposerDrafts(){
  cacheComposerDrafts();
  scheduleDraftSync();
}
function saveComposerDraft(){
  const d=composerDraft();
  if(d.text!==$('promptInput').value)d.editId=draftIdentity();
  d.text=$('promptInput').value;d.files=state.files;
  if(draftContent(d))d.settingsOnly=false;
  if(!d.text.trim())d.questionId=null;
  d.settings=draftContent(d)||d.settingsOnly?currentDraftSettings(d):null;
  persistComposerDrafts();renderDraftStatus();return d;
}
// Only a deliberate adjustment can create a settings-only draft. Merely
// opening a project must not pin today's defaults. Clearing a message deletes it.
function draftSettingsChanged({turn=false}={}){
  const d=composerDraft();
  if(!state.chat||turn)d.settingsOnly=true;
  saveComposerDraft();updateComposer();
}
function restoreComposerDraft(){
  const d=composerDraft(),s=d.settings;
  state.files=d.files;$('promptInput').value=d.text;
  state.effortDraft=!state.chat?s?.effort||'':'';
  if(s){
    if(s.provider&&s.model){state.provider=s.provider;state.model=s.model;}
    if(state.chat)state.chat.effort=s.effort||'';
    globalThis.MWTeam?.restoreDraftSettings?.(s);
    renderProvider();
  }else if(!state.chat){
    globalThis.MWTeam?.newDraft?.();
    applyDefaultSelection();renderProvider();
  }
  renderFiles();resizePrompt();renderDraftStatus();
}
function draftSelectionIssue(d){
  const s=d.settings;
  if(!s)return '';
  if(d.questionId&&state.runs.get(state.chat?.id)?.waiting?.call_id!==d.questionId)
    return '这份草稿对应的提问已变化或尚未恢复。请等待原问题，或核对并编辑草稿后再发送。';
  if(s.provider&&s.provider===state.provider&&!selectedProvider()?.configured)
    return '草稿原来源「'+(selectedProvider()?.label||s.provider)+'」不可用。请重新连接或手动选择模型。';
  if(unavailableDraftEffort(d))
    return '草稿中的推理强度已不可用。请选择其他档位或改用来源默认值。';
  return '';
}
function unavailableDraftEffort(d){
  const s=d.settings,cap=state.effortCap,value=state.chat?state.chat.effort:state.effortDraft;
  if(!value||!s||s.provider!==state.provider||s.model!==state.model||globalThis.MWTeam?.selection?.())return '';
  if(cap?.provider!==state.provider||cap.model!==state.model||cap.mode==='variant')return '';
  return cap.mode==='level'&&cap.options?.some(o=>o.value===value)?'':value;
}
// Server-side drafts survive window close, restart and the random port (localStorage is per-origin).
function draftWire(key,d){
  const [project_id,chat_key]=key.split('|');
  if(!/^[0-9a-f]{32}$/.test(project_id||'')||!(chat_key==='new'||/^[0-9a-f]{32}$/.test(chat_key||'')))return null;
  return {project_id,chat_key,text:d?.text||'',files:[...(d?.files||[])],edit_id:d?.editId,receipt_seq:d?.receiptSeq||0,
    attachment_ids:(d?.attachments||[]).filter(a=>a.id&&a.status!=='error'&&a.status!=='uploading').map(a=>a.id),
    settings:draftContent(d)||d?.settingsOnly?d.settings:null};
}
function draftSignature(w){
  return w&&(w.text.trim()||w.files.length||w.attachment_ids.length||w.settings)?
    JSON.stringify([w.text,w.files,w.attachment_ids,w.settings,w.edit_id,w.receipt_seq]):'';
}
// Both the POST response and the poller may see the same transition. Never read the
// active project's controls when settling an input for a background conversation.
function reconcileDraft(key,change,defer=false){
  const d=composerDraft(key);
  if(change.seq&&change.seq<=(d.receiptSeq||0))return false;
  if(change.seq)d.receiptSeq=change.seq;
  const files=change.attachments||[];
  if(change.action==='accept'){
    if(d.editId===change.edit_id){
      d.text='';d.questionId=null;d.editId=undefined;
      if(d.settings)delete d.settings.question_id;
    }
    const ids=new Set(files.map(a=>a.id));
    d.attachments=d.attachments.filter(a=>!ids.has(a.id));
  }else if(change.action==='return'){
    if(change.text){
      d.text=[d.text.trimEnd(),change.text].filter(Boolean).join('\n\n');
      d.editId=change.id;
      if(change.question_id){
        d.questionId=change.question_id;d.settings={...d.settings,question_id:d.questionId};
      }
    }
    for(const f of files)if(f.id&&!d.attachments.some(a=>a.id===f.id))
      d.attachments.push({...f,localId:'returned-'+f.id,status:'ready'});
    d.settingsOnly=false;
  }
  if(defer)return true;
  if(key===currentComposerKey()){
    $('promptInput').value=d.text;
    resizePrompt();renderDraftAttachments();
  }else persistComposerDrafts();
  return true;
}
async function loadServerDrafts(refresh=false){
  try{
    const data=await api('/api/drafts');
    const fresh=new Set();
    const rows=new Map((data.drafts||[]).map(row=>[row.project_id+'|'+row.chat_key,row]));
    // Another page may have acknowledged and compacted the receipts while
    // this one was offline. A synchronized cache may then be stale, even when
    // the durable draft is now empty. Preserve all unsaved local edits.
    for(const change of data.receipts||[]){
      const key=change.project_id+'|'+change.chat_key,d=composerDrafts.get(key);
      if(!d||d.sending||change.seq<=(d.receiptSeq||0))continue;
      if(d.attachments.some(a=>a.status!=='ready')||
         (draftSync.synced.get(key)||'')!==draftSignature(draftWire(key,d)))continue;
      Object.assign(d,readComposerDraft(rows.get(key)||{}),{receiptSeq:change.seq});
      fresh.add(key);
    }
    for(const row of data.drafts||[]){
      const key=row.project_id+'|'+row.chat_key,existing=composerDrafts.get(key),saved=readComposerDraft(row);
      if(!existing||(!refresh&&!draftContent(existing)&&!existing.settingsOnly)){
        composerDrafts.set(key,saved);fresh.add(key);
      }
    }
    for(const change of data.receipts||[]){
      const key=change.project_id+'|'+change.chat_key;
      if(!composerDrafts.has(key))fresh.add(key);
      if(fresh.has(key))composerDraft(key).receiptSeq=change.seq;
      else reconcileDraft(key,change);
    }
    for(const key of fresh){
      const saved=composerDraft(key);
      draftSync.synced.set(key,draftSignature(draftWire(key,saved)));
      if(refresh&&key===currentComposerKey())restoreComposerDraft();
    }
    if(fresh.size)cacheComposerDrafts();
    if(!refresh)for(const row of data.drafts||[]){
      const key=row.project_id+'|'+row.chat_key;
      if(!fresh.has(key)){
        const saved=readComposerDraft(row);saved.receiptSeq=composerDraft(key).receiptSeq;
        draftSync.synced.set(key,draftSignature(draftWire(key,saved)));
      }
    }
    if(refresh&&fresh.size&&typeof renderProjects==='function')renderProjects();
  }catch{toast('未能读取本机草稿，请检查工作台连接。');}
  renderDraftStatus();
}
function scheduleDraftSync(){clearTimeout(draftSync.timer);draftSync.timer=setTimeout(()=>syncDrafts(),450);}
function syncOneDraft(key,keepalive){
  // One in-flight save per draft. Re-read the live draft after the write,
  // so a delayed response cannot overwrite a newer selection or undo a send.
  const pending=draftSync.pending.get(key);
  if(pending)return pending;
  const d=composerDrafts.get(key),wire=draftWire(key,d),signature=draftSignature(wire);
  if(!wire||d?.sending)return false;
  if((draftSync.synced.get(key)||'')===signature){draftSync.failed.delete(key);return true;}
  if(!signature){wire.text='';wire.files=[];wire.attachment_ids=[];}
  const body=JSON.stringify(wire);
  const sent=keepalive&&token&&new Blob([body]).size<64000?
    fetch('/api/draft',{method:'POST',keepalive:true,headers:{'X-Workbench-Token':token,'Content-Type':'application/json'},
      body,cache:'no-store',credentials:'omit'}).then(r=>{if(!r.ok)throw new Error('draft');}):api('/api/draft',wire);
  const job=sent.then(()=>{
    const had=Boolean(draftSync.synced.get(key));
    if(signature)draftSync.synced.set(key,signature);else draftSync.synced.delete(key);
    if(signature)cacheComposerDrafts();
    if(had!==Boolean(signature)&&key!==currentComposerKey())draftSync.listChanged=true;
    draftSync.failed.delete(key);draftSync.savedAt=new Date().toISOString();
  }).catch(async error=>{
    draftSync.failed.add(key);
    if(!keepalive&&error.message?.includes('草稿有新的提交或退回'))await loadServerDrafts(true);
  }).finally(()=>draftSync.pending.delete(key))
    // A submitter joining a pending autosave must see the final write result.
    .then(()=>!draftSync.failed.has(key)&&syncOneDraft(key,keepalive||document.hidden));
  draftSync.pending.set(key,job);return job;
}
async function syncDrafts(keepalive=false){
  clearTimeout(draftSync.timer);
  const keys=new Set([...composerDrafts.keys(),...draftSync.synced.keys()]);
  await Promise.all([...keys].map(key=>syncOneDraft(key,keepalive)));
  renderDraftStatus();
  if(draftSync.listChanged&&!keepalive&&typeof renderProjects==='function'){draftSync.listChanged=false;renderProjects();}
  if(draftSync.failed.size&&!keepalive)draftSync.timer=setTimeout(()=>syncDrafts(),5000);
}
function hasSavedDraft(key){return Boolean(draftSync.synced.get(key));}
function renderDraftStatus(){
  const node=document.getElementById('draftStatus');if(!node)return;
  const key=currentComposerKey(),signature=draftSignature(draftWire(key,composerDrafts.get(key)));
  const failed=draftSync.failed.has(key);
  let text='';
  if(failed)text='草稿暂未保存到本机，稍后自动重试';
  else if(signature&&draftSync.synced.get(key)===signature)
    text='草稿已保存'+(draftSync.savedAt?' '+new Date(draftSync.savedAt).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'}):'');
  node.textContent=text;node.hidden=!text;node.classList.toggle('error',failed);
}
function attachmentSize(size){if(size<1024)return size+' B';return size>=1024*1024?(size/(1024*1024)).toFixed(1)+' MiB':Math.ceil(size/1024)+' KiB';}
function attachmentImageSupport(model){if(typeof model?.image_input==='boolean')return model.image_input;const cap=model?.capabilities;if(Array.isArray(cap)){if(cap.includes('text_only'))return false;if(cap.includes('image_input')||cap.includes('vision')||cap.includes('multimodal'))return true;}else if(cap&&typeof cap==='object'){if(typeof cap.image_input==='boolean')return cap.image_input;if(cap.text_only===true)return false;if(cap.vision===true||cap.multimodal===true)return true;}return null;}
function draftHasImage(d=composerDraft()){return d.attachments.some(a=>a.kind==='image');}
function draftAttachmentIssue(d=composerDraft()){const invalid=draftSelectionIssue(d);if(invalid)return invalid;const provider=globalThis.MWTeam?.selection?.()?globalThis.MWTeam.inputProvider():typeof selectedProvider==='function'?selectedProvider():null;if(provider?.supports_images===false&&(draftHasImage(d)||state.chat?.messages?.some(m=>m.attachments?.some(a=>a.kind==='image'))))return '当前来源的工作台接入尚未实现图片传输（不代表所选模型不支持图片），请移除图片或换用其他来源。';if(d.attachments.some(a=>a.status==='uploading'))return '附件正在保存到本机…';if(d.attachments.some(a=>a.status==='error'))return '有附件未上传成功，请移除后重新选择。';if((typeof composerMode!=='function'||composerMode()!=='team')&&attachmentImageSupport(currentModel())===false){if(draftHasImage(d))return '当前模型明确不支持图片，请换模型或移除图片。';if(state.chat?.messages?.some(m=>m.attachments?.some(a=>a.kind==='image')))return '当前对话包含图片，所选模型不支持图片。请换模型或新建对话。';}return '';}
async function localBinary(path,options={}){if(!token)throw new Error('请从工作台快捷方式重新打开。');const response=await fetch(path,{...options,headers:{'X-Workbench-Token':token,...options.headers},credentials:'omit',cache:'no-store',redirect:'error'});if(!response.ok){let message='附件操作未完成。';try{message=(await response.json()).error||message;}catch{}throw new Error(message);}return response;}
async function attachmentBlob(attachment){if(!attachmentCache.has(attachment.id)){const pending=(async()=>{const response=await localBinary('/api/attachment?'+new URLSearchParams({id:attachment.id}));const blob=await response.blob();const entry={blob,url:URL.createObjectURL(blob)};if(attachmentCache.size>24){const oldest=attachmentCache.keys().next().value;if(oldest!==attachment.id){const previous=attachmentCache.get(oldest);attachmentCache.delete(oldest);previous.then(value=>URL.revokeObjectURL(value.url)).catch(()=>{});}}return entry;})();attachmentCache.set(attachment.id,pending);pending.catch(()=>{if(attachmentCache.get(attachment.id)===pending)attachmentCache.delete(attachment.id);});}return attachmentCache.get(attachment.id);}
async function previewAttachment(attachment,projectId){
  return showImagePreview({label:attachment.name||'图片',
    load:async()=>{const {blob}=await attachmentBlob(attachment);return blob;},
    open:()=>api('/api/open',{project_id:projectId,attachment_id:attachment.id,action:'open'}),
    folder:()=>api('/api/open',{project_id:projectId,attachment_id:attachment.id,action:'folder'})});
}
function attachmentThumbnail(attachment,preview){
  const box=preview?button('',null,()=>guarded(preview),'attachment-thumbnail'):el('span','attachment-thumbnail');
  box.append(icon(attachment.kind==='image'?'image':'file'));
  if(preview){box.title='预览图片：'+attachment.name;box.setAttribute('aria-label',box.title);}
  return box;
}
async function downloadAttachment(attachment){const {url}=await attachmentBlob(attachment);const a=document.createElement('a');a.href=url;a.download=attachment.name||'attachment';a.click();}
function attachmentCard(attachment,remove){
  const projectId=attachment.project_id||state.chat?.project_id||state.project?.id;
  const card=el('div','attachment-card'+(attachment.status==='error'?' error':''));
  card.dataset.attachmentId=attachment.id||attachment.localId||'';
  const preview=attachment.id&&attachment.kind==='image'?()=>previewAttachment(attachment,projectId):null;
  card.append(attachmentThumbnail(attachment,preview));
  const detail=el('div','attachment-info');
  const name=preview?button(attachment.name,null,()=>guarded(preview),'attachment-name file-reference-name'):el('strong','attachment-name',attachment.name);
  if(preview){name.title='预览图片：'+attachment.name;name.setAttribute('aria-label',name.title);}
  detail.append(name,el('span','attachment-meta',attachment.status==='uploading'?'正在保存到本机…':attachment.status==='error'?attachment.error:attachmentSize(attachment.size||0)+(attachment.kind==='image'?' · 图片':' · 文档')));
  if(attachment.warning)detail.append(el('span','attachment-warning',attachment.warning));
  card.append(detail);
  const actions=el('div','attachment-actions');
  if(attachment.id){for(const [action,glyph,label]of[['open','open','用默认应用打开'],['folder','folder','打开所在文件夹']]){
    const b=button('',glyph,()=>guarded(()=>api('/api/open',{project_id:projectId,attachment_id:attachment.id,action})),'icon-button small attachment-open');
    b.title=label;b.setAttribute('aria-label',label+'：'+attachment.name);actions.append(b);
  }}
  if(remove){const b=button('','close',remove,'icon-button small attachment-remove');b.title='移除待发附件';b.setAttribute('aria-label','移除附件：'+attachment.name);actions.append(b);}
  card.append(actions);return card;
}
function renderDraftAttachments(){const d=composerDraft(),list=$('attachmentChips'),chipSig=JSON.stringify([state.project?.id,d.attachments.map(a=>[a.localId||a.id,a.id,a.status,a.error,a.warning])]);if(list._sig!==chipSig||list._draft!==d){list._sig=chipSig;list._draft=d;list.replaceChildren();for(const attachment of d.attachments)list.append(attachmentCard(attachment,()=>{d.attachments=d.attachments.filter(a=>a!==attachment);saveComposerDraft();renderDraftAttachments();updateComposer();}));list.hidden=!d.attachments.length;}const issue=draftAttachmentIssue(d),unknown=draftHasImage(d)&&(attachmentImageSupport(currentModel())===null||(typeof composerMode==='function'&&composerMode()==='team'&&attachmentImageSupport(currentModel())===false));const hint=$('attachmentHint');hint.textContent=issue||(unknown?'此模型的图片理解能力尚未验证，发送后将尝试图片输入。':d.attachments.length?'附件保存在本机，点击发送后才交给模型。':'');hint.classList.toggle('error',Boolean(issue&&!d.attachments.some(a=>a.status==='uploading')));hint.hidden=!hint.textContent;}
function renderMessageAttachments(node,attachments){if(!Array.isArray(attachments)||!attachments.length)return;const list=el('div','message-attachments');for(const attachment of attachments)list.append(attachmentCard({...attachment,status:'ready'}));node.append(list);}
async function addAttachments(files){
  if(!state.project){openProjectDialog();return;}
  const projectId=state.project.id,draft=saveComposerDraft(),queue=[];
  for(const file of Array.from(files||[])){
    const item={localId:crypto.randomUUID(),name:file.name,size:file.size,mime:file.type||'',
      kind:(file.type||'').startsWith('image/')?'image':'text',status:'uploading'};
    draft.attachments.push(item);queue.push({file,item});
  }
  saveComposerDraft();renderDraftAttachments();updateComposer();
  for(const {file,item} of queue){
    try{
      const response=await localBinary('/api/attachments?'+new URLSearchParams({project_id:projectId,name:file.name}),
        {method:'POST',headers:{'Content-Type':'application/octet-stream'},body:file});
      const result=await response.json();
      if(!result.attachment?.id)throw new Error('附件保存结果无效，请重新选择。');
      Object.assign(item,result.attachment,{status:'ready',warning:result.warning||result.attachment.warning||''});
    }catch(error){item.status='error';item.error=error.message||'附件未保存成功';}
    persistComposerDrafts();
    if(composerDraft()===draft){renderDraftAttachments();updateComposer();}
  }
}
function initAttachmentEvents(){const input=$('attachmentInput');$('addFile').addEventListener('click',()=>{if(!state.project){openProjectDialog();return;}input.click();});input.addEventListener('change',()=>{const files=Array.from(input.files||[]);input.value='';guarded(()=>addAttachments(files));});$('promptInput').addEventListener('paste',event=>{const files=Array.from(event.clipboardData?.items||[]).filter(item=>item.kind==='file'&&item.type.startsWith('image/')).map(item=>item.getAsFile()).filter(Boolean);if(files.length){event.preventDefault();guarded(()=>addAttachments(files));}});// 拖放判定范围：整个会话区（main-shell），不只是输入框；高亮同时标在会话区和输入框上。
const composer=$('composer');const drop=document.querySelector('.main-shell')||composer;let depth=0;const setDragOver=on=>{drop.classList.toggle('drag-over',on);composer.classList.toggle('drag-over',on);};drop.addEventListener('dragenter',event=>{if(Array.from(event.dataTransfer?.types||[]).includes('Files')){event.preventDefault();depth++;setDragOver(true);}});drop.addEventListener('dragover',event=>{if(Array.from(event.dataTransfer?.types||[]).includes('Files')){event.preventDefault();event.dataTransfer.dropEffect='copy';}});drop.addEventListener('dragleave',()=>{if(--depth<=0){depth=0;setDragOver(false);}});drop.addEventListener('drop',event=>{if(!event.dataTransfer?.files.length)return;event.preventDefault();depth=0;setDragOver(false);guarded(()=>addAttachments(event.dataTransfer.files));});document.addEventListener('dragover',event=>{if(Array.from(event.dataTransfer?.types||[]).includes('Files'))event.preventDefault();});document.addEventListener('drop',event=>{if(event.dataTransfer?.files.length&&!drop.contains(event.target)){event.preventDefault();toast('把文件拖到右侧对话区即可添加。');}});window.addEventListener('pagehide',()=>{saveComposerDraft();syncDrafts(true);});document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='hidden'){saveComposerDraft();syncDrafts(true);}});window.addEventListener('beforeunload',()=>{saveComposerDraft();syncDrafts(true);for(const pending of attachmentCache.values())pending.then(value=>URL.revokeObjectURL(value.url)).catch(()=>{});});}
