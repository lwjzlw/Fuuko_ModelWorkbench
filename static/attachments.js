"use strict";

const composerDrafts=new Map();
const attachmentCache=new Map();
try{for(const [key,value] of JSON.parse(sessionStorage.getItem('workbench-composer-drafts')||'[]')){if(typeof key==='string'&&value&&Array.isArray(value.attachments))composerDrafts.set(key,{text:String(value.text||''),files:Array.isArray(value.files)?value.files:[],attachments:value.attachments.map(a=>({...a,status:a.id?'ready':'error',error:a.id?'':'上传未完成，请移除后重新选择。'})),sending:false});}}catch{}
function currentComposerKey(){return state.project?.id?state.project.id+'|'+(state.chat?.id||'new'):'';}
function composerDraft(key=currentComposerKey()){if(!composerDrafts.has(key))composerDrafts.set(key,{text:'',files:[],attachments:[],sending:false});return composerDrafts.get(key);}
function persistComposerDrafts(){try{sessionStorage.setItem('workbench-composer-drafts',JSON.stringify([...composerDrafts].filter(([key,d])=>key&&(d.text||d.files.length||d.attachments.length)).map(([key,d])=>[key,{text:d.text,files:d.files,attachments:d.attachments}])));}catch{}scheduleDraftSync();}
function saveComposerDraft(){const d=composerDraft();d.text=$('promptInput').value;d.files=state.files;persistComposerDrafts();renderDraftStatus();return d;}
function restoreComposerDraft(){const d=composerDraft();state.files=d.files;$('promptInput').value=d.text;renderFiles();resizePrompt();renderDraftStatus();}
// Server-side drafts survive window close, restart and the random port (localStorage is per-origin).
const draftSync={synced:new Map(),timer:null,failed:false,savedAt:''};
function draftWire(key,d){const [project_id,chat_key]=key.split('|');if(!/^[0-9a-f]{32}$/.test(project_id||'')||!(chat_key==='new'||/^[0-9a-f]{32}$/.test(chat_key||'')))return null;return {project_id,chat_key,text:d?.text||'',files:[...(d?.files||[])],attachment_ids:(d?.attachments||[]).filter(a=>a.id&&a.status!=='error'&&a.status!=='uploading').map(a=>a.id)};}
function draftSignature(w){return w&&(w.text.trim()||w.files.length||w.attachment_ids.length)?JSON.stringify([w.text,w.files,w.attachment_ids]):'';}
async function loadServerDrafts(){try{const data=await api('/api/drafts');for(const row of data.drafts||[]){const key=row.project_id+'|'+row.chat_key,existing=composerDrafts.get(key);const wire={text:row.text||'',files:row.files||[],attachment_ids:(row.attachments||[]).map(a=>a.id)};draftSync.synced.set(key,draftSignature(wire));if(existing&&(existing.text||existing.files.length||existing.attachments.length))continue;composerDrafts.set(key,{text:wire.text,files:[...wire.files],attachments:(row.attachments||[]).map(a=>({...a,localId:'draft-'+a.id,status:'ready'})),sending:false});}}catch{}renderDraftStatus();}
function scheduleDraftSync(){clearTimeout(draftSync.timer);draftSync.timer=setTimeout(()=>syncDrafts(),600);}
function syncDrafts(keepalive=false){clearTimeout(draftSync.timer);const keys=new Set([...composerDrafts.keys(),...draftSync.synced.keys()]);const jobs=[];for(const key of keys){const d=composerDrafts.get(key);if(d?.sending)continue;const wire=draftWire(key,d);if(!wire)continue;const signature=draftSignature(wire);if((draftSync.synced.get(key)||'')===signature)continue;const body={...wire};if(!signature){body.text='';body.files=[];body.attachment_ids=[];}
  const sent=keepalive&&token?fetch('/api/draft',{method:'POST',keepalive:true,headers:{'X-Workbench-Token':token,'Content-Type':'application/json'},body:JSON.stringify(body),cache:'no-store',credentials:'omit'}).then(r=>{if(!r.ok)throw new Error('draft');}):api('/api/draft',body);
  const had=Boolean(draftSync.synced.get(key));jobs.push(sent.then(()=>{if(signature)draftSync.synced.set(key,signature);else draftSync.synced.delete(key);if(had!==Boolean(signature)&&key!==currentComposerKey())draftSync.listChanged=true;draftSync.failed=false;draftSync.savedAt=new Date().toISOString();}).catch(()=>{draftSync.failed=true;}));}
  if(jobs.length)Promise.all(jobs).then(()=>{renderDraftStatus();if(draftSync.listChanged&&!keepalive&&typeof renderProjects==='function'){draftSync.listChanged=false;renderProjects();}if(draftSync.failed&&!keepalive)draftSync.timer=setTimeout(()=>syncDrafts(),5000);});}
function hasSavedDraft(key){return Boolean(draftSync.synced.get(key));}
function renderDraftStatus(){const node=document.getElementById('draftStatus');if(!node)return;const key=currentComposerKey(),signature=draftSignature(draftWire(key,composerDrafts.get(key)));let text='';if(draftSync.failed)text='草稿暂未保存到本机，稍后自动重试';else if(signature&&draftSync.synced.get(key)===signature)text='草稿已保存'+(draftSync.savedAt?' '+new Date(draftSync.savedAt).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'}):'');else if(signature){if(!node.hidden)return;text='';}node.textContent=text;node.hidden=!text;node.classList.toggle('error',draftSync.failed);}
function attachmentSize(size){if(size<1024)return size+' B';return size>=1024*1024?(size/(1024*1024)).toFixed(1)+' MiB':Math.ceil(size/1024)+' KiB';}
function attachmentImageSupport(model){if(typeof model?.image_input==='boolean')return model.image_input;const cap=model?.capabilities;if(Array.isArray(cap)){if(cap.includes('text_only'))return false;if(cap.includes('image_input')||cap.includes('vision')||cap.includes('multimodal'))return true;}else if(cap&&typeof cap==='object'){if(typeof cap.image_input==='boolean')return cap.image_input;if(cap.text_only===true)return false;if(cap.vision===true||cap.multimodal===true)return true;}return null;}
function draftHasImage(d=composerDraft()){return d.attachments.some(a=>a.kind==='image');}
function draftAttachmentIssue(d=composerDraft()){const provider=globalThis.MWTeam?.selection?.()?globalThis.MWTeam.inputProvider():typeof selectedProvider==='function'?selectedProvider():null;if(provider?.supports_images===false&&(draftHasImage(d)||state.chat?.messages?.some(m=>m.attachments?.some(a=>a.kind==='image'))))return '当前来源的工作台接入尚未实现图片传输（不代表所选模型不支持图片），请移除图片或换用其他来源。';if(d.attachments.some(a=>a.status==='uploading'))return '附件正在保存到本机…';if(d.attachments.some(a=>a.status==='error'))return '有附件未上传成功，请移除后重新选择。';if((typeof composerMode!=='function'||composerMode()!=='team')&&attachmentImageSupport(currentModel())===false){if(draftHasImage(d))return '当前模型明确不支持图片，请换模型或移除图片。';if(state.chat?.messages?.some(m=>m.attachments?.some(a=>a.kind==='image')))return '当前对话包含图片，所选模型不支持图片。请换模型或新建对话。';}return '';}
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
function renderDraftAttachments(){const d=composerDraft(),list=$('attachmentChips'),chipSig=JSON.stringify([state.project?.id,d.attachments.map(a=>[a.localId||a.id,a.id,a.status,a.error,a.warning])]);if(list._sig!==chipSig||list._draft!==d){list._sig=chipSig;list._draft=d;list.replaceChildren();for(const attachment of d.attachments)list.append(attachmentCard(attachment,()=>{d.attachments=d.attachments.filter(a=>a!==attachment);persistComposerDrafts();renderDraftAttachments();updateComposer();}));list.hidden=!d.attachments.length;}const issue=draftAttachmentIssue(d),unknown=draftHasImage(d)&&(attachmentImageSupport(currentModel())===null||(typeof composerMode==='function'&&composerMode()==='team'&&attachmentImageSupport(currentModel())===false));const hint=$('attachmentHint');hint.textContent=issue||(unknown?'此模型的图片理解能力尚未验证，发送后将尝试图片输入。':d.attachments.length?'附件保存在本机，点击发送后才交给模型。':'');hint.classList.toggle('error',Boolean(issue&&!d.attachments.some(a=>a.status==='uploading')));hint.hidden=!hint.textContent;}
function renderMessageAttachments(node,attachments){if(!Array.isArray(attachments)||!attachments.length)return;const list=el('div','message-attachments');for(const attachment of attachments)list.append(attachmentCard({...attachment,status:'ready'}));node.append(list);}
async function addAttachments(files){
  if(!state.project){openProjectDialog();return;}
  const projectId=state.project.id,draft=saveComposerDraft(),queue=[];
  for(const file of Array.from(files||[])){
    const item={localId:crypto.randomUUID(),name:file.name,size:file.size,mime:file.type||'',
      kind:(file.type||'').startsWith('image/')?'image':'text',status:'uploading'};
    draft.attachments.push(item);queue.push({file,item});
  }
  persistComposerDrafts();renderDraftAttachments();updateComposer();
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
