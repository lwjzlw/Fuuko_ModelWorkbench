"use strict";

/* No model text is inserted as HTML. All data and actions stay on this origin. */
const $ = (id) => document.getElementById(id);
const icons = {
  pin:'<path d="m15 3 6 6-3 1-4 5-1 4-8-8 4-1 5-4zM9 15l-6 6"/>',
  check:'<path d="m5 12 4 4L19 6"/>',
  selection_ai:'<path d="M4 7V4h16v3m-8-3v16m-4 0h8"/>',
  snip_ai:'<path d="M8 3H5a2 2 0 0 0-2 2v3m13-5h3a2 2 0 0 1 2 2v3M3 16v3a2 2 0 0 0 2 2h3m8 0h3a2 2 0 0 0 2-2v-3"/><circle cx="12" cy="12" r="4"/>',
  plus:'<path d="M12 5v14M5 12h14"/>',close:'<path d="m6 6 12 12M18 6 6 18"/>',
  folder:'<path d="M3 7V5a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/><path d="M3 9h18"/>',
  chevron:'<path d="m7 10 5 5 5-5"/>',search:'<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4 4"/>',
  settings:'<path d="m9 3-1 3-3 1-2 3 2 2-1 3 2 3 3-1 2 3h3l1-3 3-1 2-3-2-2 1-3-2-3-3 1-2-3Z"/><circle cx="11.5" cy="11.5" r="3"/>',
  refresh:'<path d="M20 11a8 8 0 0 0-14-5L3 9m0-5v5h5M4 13a8 8 0 0 0 14 5l3-3m0 5v-5h-5"/>',
  wallet:'<rect x="3" y="6" width="18" height="13" rx="2"/><path d="M3 10h18"/><circle cx="16.5" cy="14.5" r="1.2"/>',
  sidebar:'<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/>',
  memory:'<path d="M12 3c-3-2-6 1-5 4-4 0-5 5-2 7-2 3 0 6 3 6 1 2 4 2 4-1V5c0-1 0-1 0-2Z"/><path d="M12 3c3-2 6 1 5 4 4 0 5 5 2 7 2 3 0 6-3 6-1 2-4 2-4-1M7 7l2 2m-4 5 3-1m9-6-2 2m4 5-3-1"/>',
  chat:'<path d="M21 11a8 8 0 0 1-8 8H6l-4 3V11a8 8 0 0 1 8-8h3a8 8 0 0 1 8 8Z"/><path d="M7 10h9m-9 4h6"/>',
  arrow:'<path d="M5 12h14m-5-5 5 5-5 5"/>',send:'<path d="M12 19V5m-6 6 6-6 6 6"/>',
  stop:'<rect x="6" y="6" width="12" height="12" rx="1" fill="currentColor" stroke="none"/>',
  lock:'<rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3m-4 5v2"/>',
  share:'<circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><path d="m9 10 6-3m-6 7 6 3"/>',
  info:'<circle cx="12" cy="12" r="9"/><path d="M12 11v6m0-10v1"/>',
  copy:'<rect x="8" y="8" width="12" height="13" rx="2"/><path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h3"/>',
  more:'<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
  edit:'<path d="m15 4 5 5M4 20l5-1L21 7a2 2 0 0 0-4-4L5 15Z"/>',
  archive:'<path d="M4 8v12h16V8M9 12h6"/><rect x="2" y="3" width="20" height="5" rx="1"/>',
  open:'<path d="M14 3h7v7m0-7L10 14M10 4H5a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h13a2 2 0 0 0 2-2v-5"/>',
  file:'<path d="M14 2H5v20h14V7Zm0 0v6h5M8 12h8m-8 4h6"/>',
  image:'<rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8" cy="8" r="1.5"/><path d="m3 16 5-5 4 4 3-3 6 6"/>',
  plugins:'<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><path d="M14 17.5h7m-3.5-3.5v7"/>',
  window:'<rect x="3" y="5" width="14" height="14" rx="2"/><path d="M7 5V3h14v14h-4"/>',
  collapse:'<path d="m7 15 5-5 5 5"/>',
  workitem:'<rect x="4" y="4" width="16" height="16" rx="2"/><path d="m8 12 3 3 5-6"/>',
  chapters:'<path d="M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01"/>',
  palette:'<path d="M12 3a9 9 0 1 0 0 18c1.1 0 1.7-.8 1.7-1.7 0-.4-.2-.8-.4-1.1-.3-.3-.4-.7-.4-1.1 0-.9.7-1.6 1.6-1.6H16a5 5 0 0 0 5-5c0-4.1-4-7.5-9-7.5Z"/><circle cx="7.5" cy="11.5" r="1"/><circle cx="10" cy="7.5" r="1"/><circle cx="14.5" cy="7.5" r="1"/>',terminal:'<path d="m5 7 5 5-5 5m8 0h6"/>',gauge:'<path d="M4.6 16.5a8 8 0 1 1 14.8 0"/><path d="m12 13.5 3.6-4.2"/><circle cx="12" cy="13.5" r="1.1"/>',power:'<path d="M12 2v9M6 5a9 9 0 1 0 12 0"/>'
};
function icon(name) { const e=document.createElement('span'); e.className='inline-icon'; e.innerHTML=`<svg viewBox="0 0 24 24" aria-hidden="true">${icons[name]||icons.chat}</svg>`; return e; }
document.querySelectorAll('[data-icon]').forEach(e=>e.replaceChildren(icon(e.dataset.icon)));
function el(tag, className, text) { const e=document.createElement(tag); if(className)e.className=className; if(text!==undefined)e.textContent=String(text); return e; }
function button(label, iconName, action, className='') {const b=el('button',className); b.type='button'; if(iconName)b.append(icon(iconName)); if(label)b.append(document.createTextNode(label)); b.addEventListener('click',action); return b;}
// A focused button turns a held-down Enter/Space into dozens of clicks a second. Nobody means to
// press a button that way, and on "open" buttons it used to bury the desktop in windows.
document.addEventListener('keydown',e=>{if(e.repeat&&(e.key==='Enter'||e.key===' ')&&e.target instanceof HTMLButtonElement)e.preventDefault();},true);
const state={providers:[],projects:[],allProjects:[],chats:[],project:null,chat:null,provider:'',model:'',memories:{global:'',project:'',model:''},memoryScope:'model',memoryDirty:false,memoryDrafts:new Map(),memoryMutation:Promise.resolve(),chatMutation:Promise.resolve(),files:[],runs:new Map(),receipts:new Map(),chatVersion:0,memoryVersion:0,showArchived:false,connected:false,shuttingDown:false,menu:null,remember:null,renameId:null,projectChats:new Map(),expandedProjects:new Set(),expandedAuxiliary:new Set(),projectLimits:new Map(),catalogs:new Map(),modelFamily:'全部',modelSource:'',defaultProvider:'',defaultModel:'',defaultMode:'full',providerEditingId:null,providerEditVersion:0,projectRenameId:null,memoryHistoryVersion:0};
let token='';
// "#token=..&chat=<id>" opens that chat directly (used by "open in new window").
const startChatId=(()=>{try{const id=location.hash?new URLSearchParams(location.hash.slice(1)).get('chat')||'':history.state?.mwChatId||'';return /^[A-Za-z0-9_-]{1,80}$/.test(id)?id:'';}catch{return '';}})();
// "#token=..&view=map" is the work map in its own tab/window (work_map.js reads startView).
const startView=(()=>{try{return new URLSearchParams(location.hash.slice(1)).get('view')==='map'?'map':'';}catch{return '';}})();
try { const incoming=new URLSearchParams(location.hash.slice(1)).get('token')||(location.pathname.match(/^\/t\/([A-Za-z0-9_-]{20,128})\/$/)||[])[1]; if(incoming)sessionStorage.setItem('workbench-token',incoming); token=incoming||sessionStorage.getItem('workbench-token')||''; if(location.hash)history.replaceState(startChatId?{mwChatId:startChatId}:null,'',location.pathname+location.search); } catch { token=new URLSearchParams(location.hash.slice(1)).get('token')||''; }
function persist(key,value){
  if((key==='chat'||key==='project')&&document.body?.classList.contains('secondary-window')){
    // Only the chat identity belongs to this history entry, never the launch token.
    if(key==='chat'&&startChatId)try{history.replaceState(value?{mwChatId:value}:null,'');}catch{}
    return;
  }
  try{if(value)localStorage.setItem('model-workbench-'+key,value);else localStorage.removeItem('model-workbench-'+key);}catch{}}
function recall(key){try{return localStorage.getItem('model-workbench-'+key)||localStorage.getItem('micu-workbench-'+key)||'';}catch{return '';}}
// A launcher update briefly unbinds the loopback listener. Only retry reads;
// a lost POST response never proves that it is safe to submit the action again.
async function api(path,body,signal){
  if(!token)throw new Error('缺少本机访问凭证。请通过「模型工作台」快捷方式重新打开。');
  const read=body===undefined;
  const options={signal,method:read?'GET':'POST',headers:{'X-Workbench-Token':token,...(read?{}:{'Content-Type':'application/json'})},
    body:read?undefined:JSON.stringify(body),cache:'no-store',credentials:'omit'};
  let response,result;
  for(let attempt=0;;attempt++){
    try{
      response=await fetch(path,options);
      result=await response.json();
      break;
    }catch(error){
      if(error instanceof SyntaxError)throw new Error('本机服务没有返回有效结果，请重新打开工作台。');
      if(!read||signal?.aborted||state.shuttingDown||!(error instanceof TypeError)||attempt>=3)throw error;
      await new Promise(resolve=>setTimeout(resolve,250*2**attempt));
    }
  }
  if(!response.ok){const error=new Error(result.error||'这次操作未完成。');error.status=response.status;error.code=result.code;throw error;}
  return result;
}
function mutateMemory(payload){const task=state.memoryMutation.catch(()=>{}).then(()=>api('/api/memory',payload));state.memoryMutation=task.catch(()=>{});return task;}
function mutateChat(payload){const task=state.chatMutation.catch(()=>{}).then(()=>api('/api/chat/update',payload));state.chatMutation=task.catch(()=>{});return task;}
function report(error){const message=error instanceof Error?error.message:String(error);$('errorText').textContent=message;$('errorBanner').hidden=false;const dialog=document.querySelector('dialog[open]');if(dialog)showDialogError(dialog,message);}
function showDialogError(dialog,message){let note=dialog.querySelector('.dialog-error');if(!note){note=el('p','dialog-error');note.setAttribute('role','alert');const footer=dialog.querySelector('.dialog-footer');if(footer)footer.parentNode.insertBefore(note,footer);else dialog.append(note);}note.textContent=message;}
function toast(text){$('toast').textContent=text;$('toast').hidden=false;clearTimeout(toast.timer);toast.timer=setTimeout(()=>$('toast').hidden=true,3500);}
async function guarded(action){try{return await action();}catch(error){report(error);return null;}}
function setConnection(ok){state.connected=ok;$('connectionState').textContent=ok?'已连接':'本机服务未连接';$('connectionState').parentElement.classList.toggle('connected',ok);$('connectionState').title=ok?'本机保存 · 已连接到本机服务':'本机服务未连接';$('connectionState').parentElement.classList.toggle('error',!ok);updateComposer();}
function selectedProvider(){return state.providers.find(p=>p.id===state.provider);}
function providerLabel(id){const p=state.providers.find(p=>p.id===id);return p?.picker_label||p?.label||id||'模型';}
function providerColor(id){return ({claude:'#b8866f',grok:'#7a7a7a',gemini:'#8297b4'})[id]||'#6b7f99';}
function modelKey(){return [state.project?.id,state.provider,state.model].join('|');}
function scopePayload(){return {project_id:state.project?.id,provider:state.provider,model:state.model};}
function draftKey(){return state.memoryScope==='global'?'global':state.memoryScope==='project'?'project|'+state.project?.id:'model|'+modelKey();}
function dirtyCanLeave(){if(!state.memoryDirty)return true;if(!window.confirm('记忆面板有未保存的修改。放弃这些修改并继续？'))return false;state.memoryDrafts.delete(draftKey());state.memoryDirty=false;return true;}
function closeSidebar(){document.body.classList.remove('sidebar-open');$('sidebarBackdrop').hidden=true;}
function toggleSidebar(){
  if(innerWidth<=760){
    const shown=document.body.classList.toggle('sidebar-open');
    $('sidebarBackdrop').hidden=!shown;
  }else if(innerWidth<=1100&&!$('agentInspector').hidden){
    closeAgentInspector(false);
    document.body.classList.remove('sidebar-collapsed');
  }else document.body.classList.toggle('sidebar-collapsed');
}
function dateText(date){const d=new Date(date);return Number.isNaN(d.getTime())?'':d.toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'});}
function dayLabel(date){const d=new Date(date),now=new Date();if(Number.isNaN(d.getTime()))return '较早';const day=x=>new Date(x.getFullYear(),x.getMonth(),x.getDate()).getTime();const diff=Math.round((day(now)-day(d))/86400000);return diff===0?'今天':diff===1?'昨天':diff<7?'最近七天':d.toLocaleDateString('zh-CN',{month:'long',year:'numeric'});}

async function bootstrap(initial=false){
  const draftsReady=initial&&typeof loadServerDrafts==='function'?loadServerDrafts():null;const data=await api('/api/bootstrap');if(draftsReady)await draftsReady;state.providers=data.providers||[];cliCatalogLoads.clear();catalogRequests.clear();state.catalogs.clear();if(typeof cliCommandCache!=='undefined')cliCommandCache.clear();state.allProjects=data.projects||[];state.projects=state.allProjects.filter(p=>!p.archived);
  state.projectPathEdit=data.project_path_edit===true;
  state.sidebarFeatures=data.sidebar_features===true;
  state.runPreferences=data.run_preferences||null;
  state.laozhangThreshold=data.laozhang_threshold_images;
  state.defaultProvider=data.default_provider??state.defaultProvider;state.defaultModel=data.default_model??state.defaultModel;state.defaultModelSource=data.default_model_source||'auto';state.defaultMode=data.default_mode||'full';
  if($('openCodexDesktop'))$('openCodexDesktop').hidden=data.codex_desktop!==true;
  for(const p of state.providers)if(Array.isArray(p.models))state.catalogs.set(p.id,p.models.map(m=>normalizeModel(m,p)));
  setConnection(true);const select=$('providerSelect');select.replaceChildren();
  for(const p of state.providers){const option=el('option','',p.label+(p.configured?'':' · 未配置'));option.value=p.id;select.append(option);}
  const eligible=state.providers.filter(p=>!excludedFromDefaults(p.id));
  const current=selectedProvider()||eligible.find(p=>p.id===state.defaultProvider)||eligible.find(p=>p.configured)||eligible[0];
  if(!composerDraft().settings?.provider)state.provider=current?.id||'';if(!state.model)state.model=state.provider===state.defaultProvider&&state.defaultModel?state.defaultModel:current?.model||'';
  renderProvider();renderProjects();renderCliSessionsTrigger();
  if(initial){$('modeSelect').value=['full','read','chat','team'].includes(state.defaultMode)?state.defaultMode:'full';renderMode();let opened=false;if(startChatId){
    document.body.classList.add('secondary-window');
    const opening=state.chatVersion+1;
    opened=Boolean(await guarded(async()=>{await loadChat(startChatId);return state.chat?.id===startChatId;}))||state.chatVersion>opening;
  }if(!opened&&startView!=='map'){const project=state.projects.find(p=>p.id===recall('project'))||state.projects[0];if(project)await chooseProject(project.id,{restore:true});else updateView();}else if(!opened)updateView();}
  else if(state.project){state.project=state.projects.find(p=>p.id===state.project.id)||null;renderProjects();}
  await refreshRecentChats();updateComposer();
}

function renderProvider(){const p=selectedProvider();$('providerSelect').value=state.provider;$('providerDot').style.background=providerColor(state.provider);$('modelInput').value=state.model;$('providerGroup').textContent='';$('providerGroup').title='';$('selectedModelName').textContent=modelDisplayName(state.provider,state.model)||'选择模型';$('selectedSourceName').textContent=p?.picker_label||p?.label||(state.provider?state.provider+' · 来源不可用':'连接你的模型来源');$('modelPickerTrigger').title=[modelDisplayName(state.provider,state.model),p?.picker_label||p?.label].filter(Boolean).join(' · ');$('modelOptions').replaceChildren();if(p?.model){const o=el('option');o.value=p.model;$('modelOptions').append(o);}const commandsButton=$('cliCommandsButton');if(commandsButton)commandsButton.hidden=sourceKind(p)==='api';const suggestions=$('cliCommandSuggestions');if(suggestions)suggestions.hidden=true;renderMode();refreshEffort();globalThis.MWTeam?.decorateProvider?.();}

function renderProjects(){$('projectSelect').replaceChildren();for(const project of state.projects){const option=el('option','',project.name);option.value=project.id;$('projectSelect').append(option);}$('projectSelect').value=state.project?.id||'';$('projectPath').textContent=state.project?.path||'';$('currentProjectName').textContent=state.project?.name||'本机工作台';$('currentProjectName').title=state.project?.path||'';$('openProject').disabled=!state.project;renderProjectTree();}

async function chooseProject(id,{restore=false}={}){if(!dirtyCanLeave())return;saveComposerDraft();const version=++state.chatVersion;state.project=state.projects.find(p=>p.id===id)||null;if(state.project?.kind==='auxiliary'){const owner=state.projects.some(p=>p.id===state.project.parent_project_id)?state.project.parent_project_id:'unassigned';state.expandedAuxiliary.add(owner);if(owner!=='unassigned')state.expandedProjects.add(owner);}state.chat=null;globalThis.MWTeam?.newDraft?.();state.chats=[];state.files=[];state.memoryDirty=false;state.expandedProjects.add(id);persist('project',id);persist('chat',restore?recall('chat'):'');renderProjects();restoreComposerDraft();updateView();closeSidebar();if(!state.project)return;await refreshChats(id);if(version!==state.chatVersion||state.project?.id!==id)return;const target=restore?state.chats.find(c=>c.id===recall('chat')&&!c.archived):null;if(target){await loadChat(target.id);return;}const saved=restore?recall('chat'):'';if(saved&&!state.chats.some(c=>c.id===saved)){/* Delegated child chats are not listed in the sidebar; reopen them directly. */try{await loadChat(saved);if(state.chat?.id===saved&&state.chat.origin==='delegation')return;}catch{}if(version!==state.chatVersion)return;}await loadMemories();}

async function refreshChats(projectId=state.project?.id,{recent=true}={}){if(projectId){const data=await api('/api/chats?'+new URLSearchParams({project_id:projectId}));state.projectChats.set(projectId,data.chats||[]);if(state.project?.id===projectId)state.chats=data.chats||[];renderProjectTree();}if(recent)await refreshRecentChats();}

const recentView={chats:[],next:null,key:null,loading:false,error:'',version:0,collapsed:recall('recent-collapsed')==='1'};
function recentKey(){return JSON.stringify([state.showArchived,$('historySearch').value.trim().toLowerCase()]);}
async function refreshRecentChats({append=false}={}){
  const key=recentKey(),version=++recentView.version;
  const offset=append&&recentView.key===key?recentView.next:0;
  if(append&&offset===null)return;
  if(recentView.key!==key){recentView.chats=[];recentView.next=null;}
  recentView.key=key;recentView.loading=true;recentView.error='';renderProjectTree();
  try{
    const data=await api('/api/chats/recent?'+new URLSearchParams({limit:'10',offset:String(offset||0),archived:String(state.showArchived),q:$('historySearch').value.trim()}));
    if(version!==recentView.version||key!==recentKey())return;
    const chats=append?[...recentView.chats,...data.chats]:data.chats;
    recentView.chats=[...new Map(chats.map(c=>[c.id,c])).values()];recentView.next=data.next_offset;
  }catch(error){if(version===recentView.version&&key===recentKey())recentView.error=error.message||'读取失败';}
  finally{if(version===recentView.version){recentView.loading=false;recentView.loadedOnce=true;renderProjectTree();}}
}
function renderRecentGroup(query){
  const section=el('section','recent-group');section.setAttribute('aria-label','最近会话');
  const forced=!query&&sidebarView()==='recent',open=Boolean(query)||forced||!recentView.collapsed,toggle=button('最近会话','chevron',()=>{recentView.collapsed=open;persist('recent-collapsed',recentView.collapsed?'1':'');renderProjectTree();},'recent-toggle'+(open?' expanded':''));
  toggle.setAttribute('aria-expanded',String(open));toggle.hidden=forced;section.append(toggle);if(!open)return section;
  section.append(el('p','recent-hint',state.showArchived?'已归档会话 · 按最近活动排序':'跨项目 · 按最近活动排序'));
  const current=recentView.key===recentKey();
  if(current)for(const chat of recentView.chats){const row=chatRow(chat,chat.match&&query?chat.match.message_id:'');row.dataset.chatId=chat.id;const select=row.querySelector('.chat-select'),project=el('small','recent-project',chat.project_name);project.title=chat.project_name;select.append(project);
    // Found by what was said in it: show the words around the hit; opening the chat scrolls to that message.
    if(chat.match&&query){select.classList.add('has-match');select.append(searchExcerpt(chat.match,query));}
    section.append(row);}
  if(current&&recentView.error){const note=el('p','recent-status recent-error','最近会话读取失败：'+recentView.error);note.setAttribute('role','alert');section.append(note,button('重试',null,()=>refreshRecentChats(),'project-show-more'));}
  else if(!current||recentView.loading&&!recentView.chats.length)section.append(el('p','recent-status','正在读取最近会话…'));
  else if(!recentView.chats.length)section.append(el('p','recent-status',query?'没有匹配的最近会话':state.showArchived?'暂无归档会话':'暂无最近会话'));
  if(current&&!recentView.error&&recentView.next!==null&&(!recentView.loading||recentView.chats.length))section.append(button('显示更多',null,()=>refreshRecentChats({append:true}),'project-show-more recent-more'));
  return section;
}

function searchExcerpt(match,query){
  const line=el('span','chat-match');line.append(el('b','',match.role==='user'?'你：':'模型：'));
  const text=String(match.excerpt||''),at=text.toLowerCase().indexOf(query.toLowerCase());
  if(at<0)line.append(text);else line.append(text.slice(0,at),el('mark','',text.slice(at,at+query.length)),text.slice(at+query.length));
  line.title=text;return line;
}
function revealMessage(chatId,messageId){
  // Run after loadChat finishes its memory/project requests and after any earlier bottom-scroll frame.
  const version=state.chatVersion;
  requestAnimationFrame(()=>{if(version!==state.chatVersion||state.chat?.id!==chatId)return;
    const node=[...$('messageList').children].find(n=>n.dataset.messageId===messageId);if(!node)return;
    follow.on=false;follow.until=0;node.scrollIntoView({block:'center'});paintJump();node.classList.remove('search-hit');void node.offsetWidth;node.classList.add('search-hit');
    setTimeout(()=>node.classList.remove('search-hit'),2600);});
}
function renderChats(){renderProjectTree();}
// Running chats: this window's runs plus any live run reported by the backend (other windows).
const activeRuns={chats:new Map(),timer:0,version:0};
function chatRunState(id){const run=state.runs.get(id);if(run&&run.status==='running')return run.waiting?'waiting':'running';const remote=activeRuns.chats.get(id);return remote?(remote.waiting?'waiting':'running'):'';}
function runningChats(){const ids=new Set([...activeRuns.chats.keys(),...[...state.runs.entries()].filter(([,r])=>r.status==='running').map(([id])=>id)]);const known=new Map([...recentView.chats,...[...state.projectChats.values()].flat()].map(c=>[c.id,c]));return [...ids].map(id=>activeRuns.chats.get(id)||known.get(id)||(state.chat?.id===id?{...state.chat,project_name:state.project?.name}:null)).filter(c=>c&&c.origin!=='delegation'&&!c.subagent&&!isAuxiliaryProject(c.project_id));}
async function refreshActiveRuns(){if(state.shuttingDown||!token)return;const version=++activeRuns.version;try{const data=await api(state.sidebarFeatures?'/api/runs/active?sidebar=1':'/api/runs/active');if(version!==activeRuns.version)return;
  const sidebarChanged=globalThis.MWSidebar?.sync(data.sidebar);const next=new Map((data.runs||[]).map(r=>[r.id,r]));
  const missed=[...activeRuns.chats].some(([id,r])=>!state.runs.has(id)&&next.get(id)?.run_id!==r.run_id);
  const changed=next.size!==activeRuns.chats.size||[...next].some(([id,r])=>activeRuns.chats.get(id)?.waiting!==r.waiting||activeRuns.chats.get(id)?.title!==r.title||activeRuns.chats.get(id)?.run_id!==r.run_id);activeRuns.chats=next;if(changed||sidebarChanged){renderProjectTree();paintRunningHeader();}const current=state.chat?.id,remote=next.get(current);if(remote?.run_id&&!state.runs.has(current))startPolling(remote.run_id,current);
  if(missed)await loadServerDrafts(true);
}catch{}}
function scheduleActiveRuns(){clearTimeout(activeRuns.timer);activeRuns.timer=setTimeout(async()=>{if(!document.hidden)await refreshActiveRuns();scheduleActiveRuns();},activeRuns.chats.size||state.runs.size?2500:6000);}
function paintRunningHeader(){globalThis.MWPets?.sync();const s=state.chat?chatRunState(state.chat.id):'',chip=$('chatRunChip'),win=$('openChatWindow');if(win)win.hidden=!state.chat;if(chip){chip.hidden=!s;chip.className='chat-run-chip '+s;chip.textContent=s==='waiting'?'等你回答':'运行中';}const n=runningChats().length,base=document.body.classList.contains('map-window')?'工作地图':state.chat?.title&&document.body.classList.contains('secondary-window')?state.chat.title+' · 模型工作台':'Model Workbench · 模型工作台';document.title=(n?'('+n+' 运行中) ':'')+base;}
function chatWindowUrl(id){return location.origin+'/#'+new URLSearchParams({token,chat:id});}
function mapWindowUrl(){return location.origin+'/#'+new URLSearchParams({token,view:'map'});}
// Desktop host turns this into a separate native window (window.open then returns null by design).
function openChatWindow(id){if(!id)return;window.open(chatWindowUrl(id),'_blank','noopener');}
function renderRunningGroup(){const chats=runningChats();if(!chats.length)return null;const section=el('section','running-group');section.setAttribute('aria-label','运行中的会话');const head=el('div','running-heading');head.append(el('span','running-heading-dot'),el('span','','运行中'),el('span','running-count',chats.length));section.append(head);for(const chat of chats){const row=chatRow(chat);row.dataset.chatId=chat.id;if(chat.project_name){const project=el('small','recent-project',chat.project_name);project.title=chat.project_name;row.querySelector('.chat-select').append(project);}section.append(row);}return section;}
function chatRow(chat,messageId=''){const run=chatRunState(chat.id);const row=el('div','chat-row'+(state.chat?.id===chat.id?' active':'')+(run?' is-'+run:''));row.dataset.chatId=chat.id;const choose=button('',null,e=>{if(e.ctrlKey||e.metaKey||e.shiftKey){openChatWindow(chat.id);return;}guarded(()=>loadChat(chat.id,{messageId}));},'chat-select');choose.title=chat.title+'\nCtrl+点击：在新窗口打开';choose.addEventListener('auxclick',e=>{if(e.button===1){e.preventDefault();openChatWindow(chat.id);}});const name=el('span','chat-name',chat.title||'新对话');const line=el('span','chat-name-row');if(run){const dot=el('span','chat-run-dot');dot.title=run==='waiting'?'模型在等你回答':'正在运行';line.append(dot);}line.append(name);if(sourceKind(state.providers.find(p=>p.id===chat.provider))!=='api'){const tag=el('span','chat-cli-tag','CLI');tag.title='外部 CLI 对话：'+providerLabel(chat.provider);line.append(tag);}if(state.chat?.id!==chat.id&&typeof hasSavedDraft==='function'&&hasSavedDraft((chat.project_id||state.project?.id)+'|'+chat.id)){const tag=el('span','chat-draft-tag','草稿');tag.title='这个对话有未发送的草稿';line.append(tag);}choose.append(line);if(run)choose.append(el('span','chat-meta '+run,run==='waiting'?'等你回答':'运行中…'));const more=button('','more',e=>{e.stopPropagation();const owner=more.closest('.chat-row')?.dataset.projectId;openChatMenu(owner?{...chat,project_id:owner}:chat,more);},'icon-button small chat-menu');more.title='对话操作';more.setAttribute('aria-label','对话操作：'+chat.title);row.append(choose,more);globalThis.MWSidebar?.decorate(row,chat,run);return row;}
// PROJECT_ORGANIZATION_START: metadata-only grouping; paths and chat ownership stay intact.
function auxiliaryCaption(project){
  if(project.kind!=='auxiliary')return project.name;
  const owner=state.allProjects.find(p=>p.id===project.parent_project_id);
  const path=String(project.path||'').replace(/\\/g,'/'),base=String(owner?.path||'').replace(/\\/g,'/');
  const relative=base&&path.toLowerCase().startsWith(base.toLowerCase()+'/')?path.slice(base.length+1):path;
  return project.name+' · '+relative;
}
function projectMatches(project,query){return !query||auxiliaryCaption(project).toLowerCase().includes(query)||(state.projectChats.get(project.id)||[]).some(c=>Boolean(c.archived)===state.showArchived&&c.title.toLowerCase().includes(query));}
function projectBranch(project,query){
  const matchesName=!query||auxiliaryCaption(project).toLowerCase().includes(query);
  const chats=(state.projectChats.get(project.id)||[]).filter(c=>Boolean(c.archived)===state.showArchived&&(matchesName||c.title.toLowerCase().includes(query)));
  const expanded=state.expandedProjects.has(project.id)||Boolean(query),section=el('section','project-branch'+(project.kind==='auxiliary'?' auxiliary-project':'')+(state.project?.id===project.id?' selected':''));section.dataset.projectId=project.id;
  const head=el('div','project-tree-heading'),expand=button('','chevron',()=>guarded(async()=>{if(state.expandedProjects.has(project.id)){state.expandedProjects.delete(project.id);renderProjectTree();}else{state.expandedProjects.add(project.id);renderProjectTree();await refreshChats(project.id);}}),'icon-button small project-expand'+(expanded?' expanded':''));expand.setAttribute('aria-label',(expanded?'收起':'展开')+project.name);expand.setAttribute('aria-expanded',String(expanded));
  const choose=button('',null,()=>guarded(()=>chooseProject(project.id)),'project-tree-select');choose.append(icon('folder'),el('span','',project.name));choose.title=project.path;
  const more=button('','more',e=>{e.stopPropagation();const current=state.projects.find(p=>p.id===project.id);if(current)openProjectMenu(current,more);},'icon-button small project-more');more.setAttribute('aria-label','项目操作：'+project.name);head.append(expand,choose);if(state.projectChats.has(project.id)){const count=el('span','project-chat-count',chats.length);count.title=(state.showArchived?'已归档':'当前')+'对话：'+chats.length+' 条';head.append(count);}head.append(more);globalThis.MWSidebar?.project(head,project);section.append(head);
  if(project.kind==='auxiliary'){const path=el('div','auxiliary-path',auxiliaryCaption(project).slice(project.name.length+3));path.title=path.textContent;section.append(path);}
  if(expanded){
    const children=el('div','project-chats'),limit=state.projectLimits.get(project.id)||6;
    const visible=chats.slice(0,query?chats.length:limit),selected=chats.find(c=>c.id===state.chat?.id);
    if(!query&&selected&&!visible.includes(selected))visible.push(selected);
    let previous='';for(const chat of visible){const label=dayLabel(chat.updated_at);if(label!==previous){children.append(el('div','chat-date',label));previous=label;}children.append(chatRow(chat));}
    if(!chats.length)children.append(el('p','project-no-chats',state.showArchived?'暂无归档对话':'还没有对话'));
    const remaining=chats.length-visible.length;if(!query&&remaining>0)children.append(button('查看其余 '+remaining+' 条',null,()=>{state.projectLimits.set(project.id,limit+20);renderProjectTree();},'project-show-more'));section.append(children);
  }
  return section;
}
function isAuxiliaryProject(id){return Boolean(id)&&state.allProjects.some(p=>p.id===id&&p.kind==='auxiliary');}
// Reconcile a freshly built tree into the live one: identical nodes (same markup) are kept as they are, so
// hover, focus, open menus and running-dot animations survive; only changed rows are replaced.
function reconcileChildren(live,next){
  const key=n=>n.nodeType===1?n.nodeName+'|'+(n.dataset.chatId||n.dataset.projectId||n.getAttribute('aria-label')||n.className):'#'+n.nodeType;
  const exact=new Map(),byKey=new Map();
  for(const n of [...live.childNodes]){const h=n.nodeType===1?n.outerHTML:n.nodeType+':'+n.data;(exact.get(h)||exact.set(h,[]).get(h)).push(n);(byKey.get(key(n))||byKey.set(key(n),[]).get(key(n))).push(n);}
  const used=new Set(),wanted=[];
  for(const n of [...next.childNodes]){
    const h=n.nodeType===1?n.outerHTML:n.nodeType+':'+n.data,same=(exact.get(h)||[]).find(x=>!used.has(x));
    if(same){used.add(same);wanted.push(same);continue;}
    const container=n.nodeType===1&&n.children.length&&!/^(BUTTON|A|INPUT|SELECT|TEXTAREA|LABEL|DETAILS|SUMMARY|OPTION|FORM)$/.test(n.nodeName)?(byKey.get(key(n))||[]).find(x=>!used.has(x)&&x.nodeType===1&&x.children.length&&x.nodeName===n.nodeName):null;
    if(container){used.add(container);for(const a of [...container.attributes])if(!n.hasAttribute(a.name))container.removeAttribute(a.name);for(const a of [...n.attributes])if(container.getAttribute(a.name)!==a.value)container.setAttribute(a.name,a.value);reconcileChildren(container,n);wanted.push(container);continue;}
    wanted.push(n);
  }
  let cursor=live.firstChild;for(const n of wanted){if(n===cursor){cursor=cursor.nextSibling;continue;}live.insertBefore(n,cursor);}
  while(cursor){const after=cursor.nextSibling;cursor.remove();cursor=after;}
}
// One list at a time (project tree or recent across projects), so a chat is not listed twice; search shows both.
function sidebarView(){if(!state.sidebarView){const saved=getComputedStyle(document.documentElement).getPropertyValue('--sidebar-view').trim();state.sidebarView=saved==='recent'?'recent':'projects';}return state.sidebarView;}
function setSidebarView(view){if(view===sidebarView())return;state.sidebarView=view;renderProjectTree();if(view==='recent'&&!recentView.loading)refreshRecentChats();api('/api/ui-layout',{sidebar_view:view}).catch(()=>{});}
function paintSidebarViews(){for(const [id,view] of [['sidebarViewProjects','projects'],['sidebarViewRecent','recent']]){const b=$(id);if(b){const on=sidebarView()===view;b.setAttribute('aria-selected',String(on));b.classList.toggle('active',on);}}}
function renderProjectTree(){
  const target=$('chatList'),list=el('div');renderProjectTreeInto(list);
  if(list.innerHTML===target.innerHTML)return;
  const scroller=target.closest('.sidebar-scroll')||target,top=scroller.scrollTop;
  reconcileChildren(target,list);scroller.scrollTop=top;
}
function renderProjectTreeInto(list){const query=$('historySearch').value.trim().toLowerCase();const running=query?null:renderRunningGroup();if(running)list.append(running);const view=query?'both':sidebarView();paintSidebarViews();if(view!=='projects'){list.append(renderRecentGroup(query));if(!recentView.loadedOnce&&!query)return;}if(view==='recent')return;
  if(!query&&!state.showArchived)globalThis.MWSidebar?.groups(list);
  const collapse=$('collapseProjects');if(collapse){collapse.disabled=Boolean(query)||(!state.expandedProjects.size&&!state.expandedAuxiliary.size);collapse.title=query?'搜索结果会自动展开，清除搜索后可收起':'收起所有展开的项目和辅助工作';}
  if(!state.projects.length){const empty=el('div','project-empty');empty.append(el('p','','还没有项目。'),button('创建第一个项目','plus',openProjectDialog,'secondary-button'));list.append(empty);return;}
  const primary=state.projects.filter(p=>p.kind!=='auxiliary');let count=0;
  for(const project of primary){if(!projectMatches(project,query))continue;list.append(projectBranch(project,query));count++;}
  if(!count)list.append(el('p','sidebar-empty','没有找到匹配的项目或对话。'));
}
function editProjectOrganization(project){
  closeMenu();state.projectRenameId=project.id;$('projectRenameInput').value=project.name;
  const directory=$('projectEditDirectory');
  directory.defaultValue=directory.value=project.path;
  directory.title=project.path;
  $('projectKind').value=project.kind||'regular';const select=$('projectParent');select.replaceChildren();const empty=el('option','','未指定主项目');empty.value='';select.append(empty);for(const p of state.allProjects.filter(p=>p.id!==project.id&&p.kind!=='auxiliary'&&!p.archived)){const option=el('option','',p.name);option.value=p.id;select.append(option);}if(project.parent_project_id&&!state.allProjects.some(p=>p.id===project.parent_project_id&&!p.archived)){const owner=state.allProjects.find(p=>p.id===project.parent_project_id);const option=el('option','',(owner?.name||project.parent_project_id)+'（已归档）');option.value=project.parent_project_id;select.append(option);}select.value=project.parent_project_id||'';select.disabled=$('projectKind').value!=='auxiliary';
  $('projectRenameDialog').showModal();
  $('projectRenameInput').select();
  directory.scrollLeft=directory.scrollWidth;
}
function renderProjectOrganizer(){
  const list=$('projectOrganizerList'),projects=state.allProjects;
  let input=$('projectOrganizerFind');
  if(!input){
    input=el('input','project-organizer-find');input.type='search';input.id='projectOrganizerFind';
    input.placeholder='搜索项目、主项目或目录';input.setAttribute('aria-label',input.placeholder);
    input.oninput=renderProjectOrganizer;list.before(input);
  }
  const query=input.value.trim().toLowerCase(),open=list._expanded??=new Map();
  const roots=projects.filter(p=>p.kind!=='auxiliary'),known=new Set(roots.map(p=>p.id)),families=new Map();
  const matches=p=>!query||[p.name,p.path].some(x=>x?.toLowerCase().includes(query));
  for(const p of projects.filter(p=>p.kind==='auxiliary')){
    const id=known.has(p.parent_project_id)?p.parent_project_id:'';
    if(!families.has(id))families.set(id,[]);
    families.get(id).push(p);
  }
  function row(project,owner){
    const row=el('div','project-organizer-row'),info=el('div','project-organizer-info');
    const label=project.kind==='auxiliary'?'辅助工作'+(owner?' · '+owner.name:' · 未指定主项目'):'普通项目';
    info.append(el('strong','',project.name),el('span','',project.archived?'已归档 · '+label:label),el('small','',project.path));
    row.append(info,button('设置',null,()=>editProjectOrganization(project),'secondary-button'),
      button(project.archived?'恢复':'归档',null,()=>guarded(async()=>{
        await api('/api/project/update',{id:project.id,archived:!project.archived});
        if(!project.archived&&state.project?.id===project.id){
          saveComposerDraft();state.project=null;state.chat=null;persist('project','');persist('chat','');restoreComposerDraft();
        }
        await bootstrap();updateView();renderProjectOrganizer();
      }),'secondary-button'));
    return row;
  }
  list.replaceChildren();
  for(const owner of [...roots.sort((a,b)=>Number(a.archived)-Number(b.archived)),null]){
    const id=owner?.id||'',showParent=owner&&matches(owner);
    const children=(families.get(id)||[]).filter(p=>showParent||matches(p));
    if(!showParent&&!children.length)continue;
    if(owner)list.append(row(owner));
    if(!children.length)continue;
    const group=el('details','project-family');
    group.append(el('summary','',(owner?'辅助项目':'未指定主项目')+' · '+children.length));
    let expanded=!!query||(open.get(id)??(children.length===1||children.some(p=>p.id===state.project?.id)));
    group.open=expanded;
    group.ontoggle=()=>{
      if(!query&&group.isConnected&&group.open!==expanded){expanded=group.open;open.set(id,expanded);}
    };
    for(const child of children)group.append(row(child,owner));
    list.append(group);
  }
  if(!list.children.length)list.append(el('p','field-hint',query?'没有匹配的项目。':'还没有项目。'));
}
async function openProjectOrganizer(){
  await bootstrap();
  if($('projectOrganizerFind'))$('projectOrganizerFind').value='';
  renderProjectOrganizer();$('projectOrganizerDialog').showModal();
}
// PROJECT_ORGANIZATION_END
function openProjectMenu(project,anchor){closeMenu();const menu=el('div','chat-menu-popover');menu.append(button('新对话','plus',()=>guarded(async()=>{closeMenu();await chooseProject(project.id);if(state.project?.id===project.id)await newChat();})),button('打开文件夹','folder',()=>guarded(async()=>{closeMenu();await api('/api/open',{project_id:project.id,path:project.path,action:'folder'});})),button('项目设置','edit',()=>editProjectOrganization(project)),button('归档项目','archive',()=>guarded(async()=>{closeMenu();if(!window.confirm('归档「'+project.name+'」？对话和文件会保留，项目将从侧栏收起。'))return;await api('/api/project/update',{id:project.id,archived:true});if(state.project?.id===project.id){saveComposerDraft();state.project=null;state.chat=null;state.files=[];restoreComposerDraft();persist('project','');persist('chat','');}await bootstrap();updateView();toast('项目已归档，原文件和对话仍保留。');})));globalThis.MWSidebar?.projectMenu(menu,project);placeListMenu(menu,anchor);}

function placeListMenu(menu,anchor){
  document.body.append(menu);const r=anchor.getBoundingClientRect();
  menu.style.left=Math.max(6,Math.min(r.right+5,innerWidth-menu.offsetWidth-8))+'px';
  menu.style.top=Math.max(6,Math.min(r.top,innerHeight-menu.offsetHeight-8))+'px';state.menu=menu;
}
function closeMenu(){state.menu?.remove();state.menu=null;}
function openChatMenu(chat,anchor){closeMenu();const menu=el('div','chat-menu-popover');menu.append(button('在新窗口打开','window',()=>{closeMenu();openChatWindow(chat.id);}),button('重命名','edit',()=>{closeMenu();openRenameDialog(chat);}),button(chat.archived?'恢复对话':'归档对话','archive',()=>guarded(async()=>{closeMenu();await api('/api/chat/update',{id:chat.id,archived:!chat.archived});if(state.chat?.id===chat.id){saveComposerDraft();state.chat=null;persist('chat','');restoreComposerDraft();updateView();}await refreshChats(chat.project_id);refreshActiveRuns();toast(chat.archived?'对话已恢复':'对话已归档，内容仍保留在本机。');})));globalThis.MWSidebar?.chatMenu(menu,chat);placeListMenu(menu,anchor);}
async function loadChat(id,{messageId=''}={}){if(state.chat?.id!==id&&!dirtyCanLeave())return;const version=++state.chatVersion;const data=await api('/api/chat?'+new URLSearchParams({id}));if(version!==state.chatVersion)return;
  // The gateway may have imported a new chat while this window was open.
  if(data.chat?.transfer&&typeof loadServerDrafts==='function')await loadServerDrafts(true);
  if(version!==state.chatVersion)return;
  const target=state.projects.find(p=>p.id===data.chat?.project_id);
  if(!target)throw new Error('所属项目已归档或不在当前列表。请先刷新项目或恢复归档。');
  saveComposerDraft();state.chat=data.chat;globalThis.MWTeam?.restoreMode?.(state.chat);globalThis.MWOrganization?.invalidateChat?.(id);state.project=target;if(state.project?.kind==='auxiliary'){const owner=state.projects.some(p=>p.id===state.project.parent_project_id)?state.project.parent_project_id:'unassigned';state.expandedAuxiliary.add(owner);if(owner!=='unassigned')state.expandedProjects.add(owner);}state.expandedProjects.add(state.project?.id);state.chats=state.projectChats.get(state.project?.id)||[];state.provider=state.chat.provider;state.model=state.chat.model;state.memoryDirty=false;persist('chat',id);persist('project',state.project?.id);renderProjects();renderProvider();renderChats();restoreComposerDraft();updateView();if(data.active_run_id)startPolling(data.active_run_id,id);await loadMemories();if(version!==state.chatVersion||state.chat?.id!==id)return;if(state.project&&!state.projectChats.has(state.project.id))await refreshChats(state.project.id,{recent:false});if(version!==state.chatVersion||state.chat?.id!==id)return;closeSidebar();if(messageId)revealMessage(id,messageId);else scrollBottom(true);}
function excludedFromDefaults(id){return state.runPreferences?.exclude_auto_sources?.includes(id)===true;}
function userDefaultChoice(){if(state.defaultModelSource!=='user')return null;const p=state.providers.find(p=>p.id===state.defaultProvider);return p?.configured&&state.defaultModel?{provider:p.id,model:state.defaultModel}:null;}
function applyDefaultSelection(){
  let choice=userDefaultChoice();
  if(!choice&&(excludedFromDefaults(state.provider)||!selectedProvider()?.configured)){
    choice={provider:state.defaultProvider||'',model:state.defaultModel||''};
  }
  if(state.providers.some(p=>p.picker_filtered)){
    const models=allModels().filter(m=>!excludedFromDefaults(m.provider)&&modelCanUse(m,'full'));
    const wanted=choice||{provider:state.provider,model:state.model};
    const row=models.find(m=>m.provider===wanted.provider&&matchesModel(m,wanted.model))
      ||models.find(m=>m.provider===state.defaultProvider&&matchesModel(m,state.defaultModel))
      ||models[0];
    choice=row?{provider:row.provider,model:row.provider===wanted.provider&&matchesModel(row,wanted.model)?wanted.model:row.id}:{provider:'',model:''};
  }
  if(!choice)return;
  state.provider=choice.provider;state.model=choice.model;renderProvider();
}
// "New chat" only opens a blank composer; sendMessage creates the stored chat on the first send,
// so unused new chats never leave empty entries in the sidebar.
async function newChat(){if(!dirtyCanLeave())return;if(!state.project){openProjectDialog();return;}saveComposerDraft();state.chatVersion++;state.chat=null;globalThis.MWTeam?.newDraft?.();state.memoryDirty=false;persist('chat','');restoreComposerDraft();state.showArchived=false;$('toggleArchived').classList.remove('active');$('toggleArchived').setAttribute('aria-pressed','false');updateView();await refreshRecentChats();await loadMemories();$('promptInput').focus();}
function updateView(){$('chatTitle').textContent=state.chat?.title||'新对话';const messages=state.chat?.messages||[];$('welcome').hidden=messages.length>0;$('welcomeHint').textContent=state.project?'在 '+state.project.name+' 中开始新对话':'今天需要做什么？';renderMessages();renderChats();renderChatLinks();updateComposer();paintRunningHeader();globalThis.MWOrganization?.contextChanged();globalThis.MWTeam?.contextChanged();}

const FILE_EXTENSIONS=new Set('md txt log py pyw pyi js mjs cjs ts tsx jsx json jsonl html htm css scss yaml yml toml ini cfg conf cs csproj sln ps1 psm1 bat cmd sh csv tsv xlsx xls docx doc pptx pdf png jpg jpeg jfif gif webp svg ico bmp tif tiff avif heic heif jxl xml sql java go rs c cpp h hpp lock tex ipynb wav mp3 mp4 mov zip'.split(' '));
function stripFileUrl(path){if(/^file:/i.test(path)){try{const url=new URL(path),value=decodeURIComponent(url.pathname);return url.hostname&&url.hostname!=='localhost'?'\\\\'+url.hostname+value.replace(/\//g,'\\'):value.replace(/^\/([A-Za-z]:[\\/])/,'$1');}catch{return path.replace(/^file:\/*(?:localhost\/)?/i,'');}}return path;}
function isLocalPath(path){path=stripFileUrl(String(path||'').trim());return /^\/?[A-Za-z]:(?:[\\/]|$)/.test(path)||/^\/mnt\/[A-Za-z](?:\/|$)/.test(path)||/^(?:\\\\|\/\/)[^\\/:]+[\\/][^\\/]+/.test(path);}
// Explicit links can name any local target. For an unlabelled code span, look for path syntax.
function isRelativeFileRef(text){
  const value=String(text||'').trim().replace(/(?::\d+(?::\d+)?|#L\d+(?:-L?\d+)?)$/,'');
  if(!value||/^[a-z][a-z0-9+.-]*:/i.test(value)||/[<>"|*?`\x00-\x1f]/.test(value)||/^[\\/]{2}/.test(value))return false;
  if(/^(?:\.{1,2}[\\/]|[^\s\\/]+[\\/])/.test(value))return true;
  if(/[\\/]/.test(value))return /\.[^ .\\/]+$|[\\/]$/.test(value);
  if(/^\.[\w-]+$|^(?:Dockerfile|Makefile|LICENSE|README)$/i.test(value))return true;
  return FILE_EXTENSIONS.has(value.split('.').at(-1).toLowerCase())&&value.includes('.');
}
function fileLabel(path){const clean=stripFileUrl(path).replace(/[\\/]+$/,'');const line=/(:\d+(?::\d+)?|#L\d+(?:-L?\d+)?)$/.exec(clean);const base=clean.replace(/(:\d+(?::\d+)?|#L\d+(?:-L?\d+)?)$/,'').split(/[\\/]/).pop()||clean;return base+(line?line[1]:'');}
function fileReference(label,path,kind=''){
  const box=el('span','file-reference');box.setAttribute('data-path',path);
  const image=kind==='image'||/\.(png|jpe?g|jfif|gif|webp|bmp|tiff?|avif|svg|ico)(?:#L\d+|:\d+)?$/i.test(path);
  const name=button('',null,()=>guarded(()=>image?previewResource({kind:'image',path,label},name):openPath(path,'open',name)),'file-reference-name');
  name.title=path;
  if(image){
    name.setAttribute('aria-label','预览图片：'+label);
    name.append(imageThumbnail(path),el('span','',label));
  }else{
    box.append(icon('file'));name.textContent=label;
  }
  box.append(name);
  for(const [action,glyph,title] of [['open','open','打开文件（脚本/代码用编辑器打开）'],['folder','folder','打开所在文件夹']]){
    const b=button('',glyph,()=>guarded(()=>openPath(path,action,b)));
    b.title=title;b.setAttribute('aria-label',title+'：'+label);box.append(b);
  }
  return box;
}
function referenceHints(origin){const scope=origin?.closest?.('.message');if(!scope)return [];const found=[...scope.querySelectorAll('.file-reference [title]')].map(n=>n.title).filter(isLocalPath);for(const m of (scope.textContent||'').matchAll(new RegExp(BARE_PATH,'g')))found.push(m[0]);return [...new Set(found)];}
const recentOpens=new Map();
function resourceContext(origin){
  const message=origin?.closest?.('.message');
  const scope=origin?.closest?.('[data-resource-project]')?.dataset;
  const projectId=scope?.resourceProject||state.chat?.project_id||state.project?.id;
  const chatId=scope?scope.resourceChat:state.chat?.id;
  return {...(projectId?{project_id:projectId}:{}),
    ...(chatId&&message?.dataset.messageId?{chat_id:chatId,message_id:message.dataset.messageId}:{}),
    hints:referenceHints(origin)};
}
async function selectReferencePath(path,candidates,reason=''){
  return new Promise(resolve=>{
    const dialog=el('dialog','app-dialog reference-picker');
    const finish=value=>{dialog.close();dialog.remove();resolve(value);};
    const heading=el('div','dialog-heading');
    heading.append(el('h2','','选择要打开的位置'),button('','close',()=>finish(null),'icon-button'));
    const list=el('div','reference-candidates');
    for(const candidate of candidates||[]){
      const row=button('',null,()=>finish(candidate.path),'reference-candidate');
      row.append(icon(candidate.kind==='directory'?'folder':'file'),el('span','',candidate.path));list.append(row);
    }
    const form=el('form','reference-path-form'),input=el('input','text-input');
    input.value=path;input.setAttribute('aria-label','文件或文件夹路径');
    const submit=el('button','secondary-button','打开此路径');submit.type='submit';
    form.append(input,submit);form.addEventListener('submit',event=>{event.preventDefault();if(input.value.trim())finish(input.value.trim());});
    const pickers=el('div','reference-picker-actions');
    for(const [kind,label]of [['file','选择文件…'],['folder','选择文件夹…']]){
      pickers.append(button(label,kind==='file'?'file':'folder',()=>guarded(async()=>{const selected=await api('/api/pick',{kind});if(selected?.path)finish(selected.path);}), 'text-button'));
    }
    dialog.append(heading,el('p','field-hint',reason||path),list,form,pickers);
    dialog.addEventListener('cancel',event=>{event.preventDefault();finish(null);});
    document.body.append(dialog);dialog.showModal();
  });
}
async function resolveReference(path,origin){
  const context=resourceContext(origin);
  let result;
  try{result=await api('/api/open',{...context,path,resolve_only:true});}
  catch(error){
    if(!/找不到|未找到|不存在|尚未.*定位|相对路径/.test(error.message))throw error;
    const selected=await selectReferencePath(path,[],error.message);
    return selected?resolveReference(selected,origin):null;
  }
  if(result?.action==='select'){
    const selected=await selectReferencePath(path,result.candidates);
    return selected?resolveReference(selected,origin):null;
  }
  return result;
}
async function openPath(path,action,origin=null){
  const context=resourceContext(origin);
  const openKey=action+'\n'+path,openNow=Date.now();
  for(const [key,stamp]of recentOpens)if(openNow-stamp>5000)recentOpens.delete(key);
  if(openNow-(recentOpens.get(openKey)||0)<1000)return;
  recentOpens.set(openKey,openNow);
  try{
    const result=await api('/api/open',{...context,path,action});
    if(result?.action==='select'){
      const selected=await selectReferencePath(path,result.candidates);
      if(selected)return openPath(selected,action,origin);
    }
    if(result?.action==='editor')toast('已用编辑器打开');
    return result;
  }catch(error){
    recentOpens.delete(openKey);
    if(!/找不到|未找到|不存在|尚未.*定位|相对路径/.test(error.message))throw error;
    const selected=await selectReferencePath(path,[],error.message);
    if(selected)return openPath(selected,action,origin);
  }
}
async function previewResource(resource,origin){
  const context=resourceContext(origin);
  const resolved=await resolveReference(resource.path,origin);
  if(!resolved?.path)return;
  const {hints,...scope}=context;
  return showImagePreview({
    label:resource.label||fileLabel(resolved.path),path:resolved.path,
    load:async()=>{
      const response=await localBinary('/api/resource?'+new URLSearchParams({...scope,path:resolved.path}));
      return response.blob();
    },
    open:()=>openPath(resolved.path,'open',origin),
    folder:()=>openPath(resolved.path,'folder',origin)
  });
}
async function showImagePreview({label,path='',load,open,folder}){
  const dialog=el('dialog','app-dialog resource-preview');
  const heading=el('div','dialog-heading'),body=el('div','resource-preview-body');
  let objectUrl='';
  const close=()=>{if(objectUrl)URL.revokeObjectURL(objectUrl);dialog.close();dialog.remove();};
  const dismiss=button('','close',close,'icon-button');dismiss.setAttribute('aria-label','关闭图片');
  heading.append(el('h2','',label),dismiss);
  const loading=el('p','field-hint','正在载入图片…');body.append(loading);
  const actions=el('div','resource-preview-actions');
  actions.append(button('打开原图','open',()=>guarded(open),'text-button'),button('所在文件夹','folder',()=>guarded(folder),'text-button'));
  dialog.append(heading,body);
  if(path)dialog.append(el('p','resource-preview-path',path));
  dialog.append(actions);
  dialog.addEventListener('cancel',event=>{event.preventDefault();close();});
  document.body.append(dialog);dialog.showModal();
  try{
    const blob=await load();
    if(!dialog.isConnected)return;
    objectUrl=URL.createObjectURL(blob);const image=el('img');image.alt=label;
    image.addEventListener('error',()=>{body.replaceChildren(el('p','field-hint','浏览器无法解码这张图片，可用下方的“打开原图”查看。'));});
    image.src=objectUrl;body.replaceChildren(image);
  }catch(error){if(dialog.isConnected){loading.textContent=error.message;loading.classList.add('resource-load-error');}}
}
// A visible thumbnail never fetches the original. Limit both decodes in flight
// and the number of short-lived blobs retained across streaming re-renders.
const thumbnailJobs=new Map(),thumbnailCache=new Map();
let thumbnailRequests=0;
function displayThumbnail(slot,blob){
  if(!slot.isConnected)return;
  if(!blob){slot.replaceWith(icon('image'));return;}
  const img=el('img'),url=URL.createObjectURL(blob);
  img.alt='';img.decoding='async';
  img.onload=()=>{URL.revokeObjectURL(url);if(slot.isConnected)slot.replaceChildren(img);};
  img.onerror=()=>{URL.revokeObjectURL(url);slot.replaceWith(icon('image'));};
  img.src=url;
}
function pumpThumbnails(){
  for(const [key,job] of thumbnailJobs){
    if(thumbnailRequests>=2)return;
    if(job.loading)continue;
    if(![...job.slots].some(slot=>slot.isConnected)){
      thumbnailJobs.delete(key);continue;
    }
    job.loading=true;thumbnailRequests++;
    localBinary('/api/resource-thumbnail?'+job.query).then(response=>
      response.status===200&&response.headers.get('Content-Type')==='image/png'?response.blob():null
    ).catch(()=>null).then(blob=>{
      if(blob){
        thumbnailCache.set(key,{blob,time:Date.now()});
        if(thumbnailCache.size>40)thumbnailCache.delete(thumbnailCache.keys().next().value);
      }
      for(const slot of job.slots)displayThumbnail(slot,blob);
    }).finally(()=>{thumbnailJobs.delete(key);thumbnailRequests--;pumpThumbnails();});
  }
}
function imageResourceKey(resource,projectId){
  const owner=state.project?.id===projectId?state.project:state.allProjects?.find(p=>p.id===projectId);
  return messageResourceKey({...resource,cwd:resource.cwd||owner?.path||'.'});
}
function imageThumbnail(path,questionScope=null){
  const fallback=icon('image');
  if(typeof IntersectionObserver==='undefined'||typeof localBinary!=='function')return fallback;
  const target=MWReceipts.resourceTarget(path,'image');
  if(!target||/^[\\/]{2}/.test(target.value)||!/\.(?:png|jpe?g|jfif|gif|webp|bmp|tiff?|avif|ico)$/i.test(target.key))return fallback;
  const slot=el('span','resource-thumbnail');slot.setAttribute('aria-hidden','true');slot.append(fallback);
  const defaultProject=state.chat?.project_id||state.project?.id||'',defaultChat=state.chat?.id||'';
  const observer=new IntersectionObserver(entries=>{
    if(!entries.some(e=>e.isIntersecting)||!slot.isConnected)return;
    observer.disconnect();
    const scope=slot.closest('[data-resource-project]')?.dataset;
    const project=scope?.resourceProject||defaultProject,chat=scope?.resourceChat||defaultChat;
    const key=JSON.stringify([chat,project,imageResourceKey({kind:'image',path},project),questionScope]);
    const cached=thumbnailCache.get(key);
    if(cached&&Date.now()-cached.time<5000){displayThumbnail(slot,cached.blob);return;}
    const job=thumbnailJobs.get(key)||{query:new URLSearchParams(questionScope?{...questionScope,path}:{path:target.value,project_id:project}),slots:new Set()};
    job.slots.add(slot);thumbnailJobs.set(key,job);pumpThumbnails();
  },{rootMargin:'80px 0px'});
  observer.observe(slot);
  return slot;
}
function renderWorkImages(container,tools){
  const scope=container.closest('[data-resource-project]')?.dataset;
  const project=scope?.resourceProject||state.chat?.project_id||state.project?.id;
  const images=new Map();
  for(const tool of tools||[]){
    for(const item of MWReceipts.toolResources(tool)){
      if(item.kind!=='image'||(item.status&&item.status!=='complete'&&!(item.status==='running'&&item.action==='read')))continue;
      const key=imageResourceKey(item,project);
      if(key)images.set(key,item);
    }
  }
  container.hidden=!images.size;
  container.classList.add('work-images');
  const owner=JSON.stringify([scope?.resourceChat||state.chat?.id,project]);
  const signature=JSON.stringify([owner,...images.keys()]);
  if(container._imageSignature===signature)return;
  container._imageSignature=signature;
  if(container._imageOwner!==owner){container._imageOwner=owner;container._imageLimit=4;}
  const items=[...images.values()];
  container.replaceChildren();
  let shown=0;
  const more=button('',null,()=>{more.remove();container._imageLimit+=4;append();},'resource-more');
  function append(){
    for(const item of items.slice(shown,container._imageLimit))container.append(resourceReference(item));
    shown=container._imageLimit;
    if(shown<items.length){
      more.textContent='还有 '+(items.length-shown)+' 张';
      more.setAttribute('aria-label','显示更多图片，剩余 '+(items.length-shown)+' 张');container.append(more);
    }
  }
  append();
}
function resourceReference(resource){
  let target=resource.url||resource.path;
  const label=resource.label||fileLabel(target);
  if(resource.cwd&&isLocalPath(resource.cwd)&&resource.kind!=='url'&&!isLocalPath(target)&&!/^[/\\]/.test(target)){
    target=resource.cwd.replace(/[\\/]+$/,'')+'/'+target;
  }
  if(resource.kind==='url'){
    const link=webLink(label,target);link.classList?.add('resource-link');link.dataset.resourceKey=target;
    return link;
  }
  if(resource.kind==='image'){
    const image=button('',null,()=>guarded(()=>previewResource({...resource,path:target},image)),'resource-image');
    image.dataset.path=target;image.title=target;image.setAttribute('aria-label','预览图片：'+label);
    image.append(imageThumbnail(target),el('span','',label));return image;
  }
  const reference=fileReference(label,target);reference.classList.add('resource-file');
  if(resource.kind==='directory')reference.querySelector('.file-reference-name').setAttribute('aria-label','打开文件夹：'+label);
  return reference;
}
// Bare Windows paths in prose stop at whitespace, quotes and CJK/closing punctuation.
// The lookbehind keeps "https://..." from being read as drive "s:/".
const BARE_PATH=String.raw`(?<![A-Za-z0-9:/])(?:[A-Za-z]:[\\/]|file:\/\/(?:\/[A-Za-z]:\/|[^/\s]+\/)|\\\\[^\\/\s]+[\\/]|\/mnt\/[A-Za-z]\/)[^\s\`<>"'|*?，。；、！？）)\]】]+`;
// Bare http(s) URLs in prose; same stop characters as BARE_PATH.
const BARE_URL=String.raw`https?:\/\/[^\s\`<>"'|，。；、！？）)\]】]+`;
function webLink(label,href){const a=el('a','web-link',label);try{a.href=new URL(href).href;}catch{return document.createTextNode(label);}a.target='_blank';a.rel='noopener noreferrer';a.title=a.href;return a;}
// Inline Markdown: escapes, <br>, images, links, autolinks, code spans, bold/italic/strike, bare paths and URLs.
// Named groups pick the token; emphasis renders its inner text recursively so `**见 `x.py`**` keeps the code span.
const MD_WORD=String.raw`A-Za-z0-9_\u00C0-\u024F\u3040-\u9FFF\uAC00-\uD7AF`;
const MD_INLINE=[
  '(?<path>'+BARE_PATH+')',
  String.raw`\$\$(?<dm>[^$\n]+?)\$\$`,
  String.raw`\\\((?<pm>[^\n]+?)\\\)`,
  String.raw`\\\[(?<bm>[^\n]+?)\\\]`,
  String.raw`(?<!\$)\$(?<m>[^\s$](?:[^$\n]*?[^\s$\\])?)\$(?![\d$])`,
  String.raw`\\(?<esc>[!-\/:-@\[-\`{-~])`,
  String.raw`(?<br><br\s*\/?>)`,
  String.raw`!\[(?<imgAlt>[^\]\n]*)\]\((?<imgHref><[^>\n]+>|[^)\n]+)(?:\s+"[^"\n]*")?\)`,
  String.raw`\[(?<linkLabel>[^\]\n]+)\]\((?<linkHref><[^>\n]+>|[^)\n]+)\)`,
  String.raw`<(?<auto>https?:\/\/[^>\s]+)>`,
  String.raw`\`\`(?<code2>[^\n]+?)\`\``,
  String.raw`\`(?<code>[^\`\n]+)\``,
  String.raw`\*\*\*(?<bi>[^*\n]+)\*\*\*`,
  String.raw`\*\*(?<b>(?=\S)[^\n]*?\S)\*\*`,
  String.raw`(?<![${MD_WORD}])__(?<b2>(?=\S)[^\n]*?\S)__(?![${MD_WORD}])`,
  String.raw`~~(?<s>(?=\S)[^\n]*?\S)~~`,
  String.raw`\*(?<i>(?=[^\s*])[^*\n]*?[^\s*])\*`,
  String.raw`(?<![${MD_WORD}])_(?<i2>(?=[^\s_])[^_\n]*?[^\s_])_(?![${MD_WORD}])`,
  '(?<url>'+BARE_URL+')'
].join('|');
function inlineLink(container,label,href,raw,kind=''){
  let path=href.trim().replace(/\s+"[^"\n]*"$/,'');
  if(path.startsWith('<')&&path.endsWith('>'))path=path.slice(1,-1);
  const relative=path&&!/^(?:[a-z][a-z0-9+.-]*:|[\\/]{2}|#)/i.test(path)&&!/[<>"|*?\u0000-\u001f]/.test(path);
  if(isLocalPath(path)||relative){container.append(fileReference(label,path,kind));return;}
  if(/^https?:\/\//i.test(path)){container.append(webLink(label,path));return;}
  container.append(document.createTextNode(raw));
}
function inlineWrap(container,tag,text){const node=el(tag);inlineText(node,text);container.append(node);}
function inlineTrailing(container,value,make){const tail=/[.,;:!?]+$/.exec(value);if(tail)value=value.slice(0,-tail[0].length);container.append(make(value));if(tail)container.append(document.createTextNode(tail[0]));}
function inlineToken(container,g,raw){
  if(g.dm!==undefined||g.bm!==undefined)mdMath(container,g.dm??g.bm,true,raw,false);
  else if(g.m!==undefined||g.pm!==undefined)mdMath(container,g.m??g.pm,false,raw,false);
  else if(g.esc!==undefined)container.append(document.createTextNode(g.esc));
  else if(g.br!==undefined)container.append(el('br'));
  else if(g.imgHref!==undefined)inlineLink(container,g.imgAlt.trim()||'图片',g.imgHref,raw,'image');
  else if(g.linkHref!==undefined)inlineLink(container,g.linkLabel,g.linkHref,raw);
  else if(g.auto!==undefined)container.append(webLink(g.auto,g.auto));
  else if(g.code2!==undefined||g.code!==undefined){const code=g.code2!==undefined?g.code2.replace(/^ (.*) $/,'$1'):g.code,value=code.trim();if(isLocalPath(value)||isRelativeFileRef(value))container.append(fileReference(fileLabel(value),value));else container.append(el('code','',code));}
  else if(g.bi!==undefined){const strong=el('strong');inlineWrap(strong,'em',g.bi);container.append(strong);}
  else if(g.b!==undefined||g.b2!==undefined)inlineWrap(container,'strong',g.b??g.b2);
  else if(g.s!==undefined)inlineWrap(container,'del',g.s);
  else if(g.i!==undefined||g.i2!==undefined)inlineWrap(container,'em',g.i??g.i2);
  else if(g.path!==undefined)inlineTrailing(container,g.path,path=>fileReference(fileLabel(path),path));
  else inlineTrailing(container,g.url,href=>webLink(href,href));
}
// The token regex stops at the first closing parenthesis. Complete balanced Markdown destinations
// such as reports/(draft)/plot.png before passing the original path to the opener.
function completeLink(text,match,pattern){
  const field=match.groups.imgHref!==undefined?'imgHref':'linkHref',href=match.groups[field];
  if(!href||href.startsWith('<')||!href.includes('('))return match[0];
  let depth=1;
  const start=match.index+match[0].indexOf('](')+2;
  for(let i=start;i<text.length&&text[i]!=='\n';i++){
    if(text[i]==='(')depth++;
    if(text[i]===')'&&--depth===0){
      match.groups[field]=text.slice(start,i);pattern.lastIndex=i+1;return text.slice(match.index,i+1);
    }
  }
  return null;
}
function inlineText(container,text){text=String(text??'');const pattern=new RegExp(MD_INLINE,'g');let from=0,match;while((match=pattern.exec(text))){container.append(document.createTextNode(text.slice(from,match.index)));const raw=completeLink(text,match,pattern);if(raw===null)container.append(document.createTextNode(match[0]));else inlineToken(container,match.groups,raw);from=pattern.lastIndex;}container.append(document.createTextNode(text.slice(from)));}
// GFM pipe tables: split rows on unescaped pipes (outside balanced inline code), read column alignment, render cells inline.
function splitTableRow(line,codeAware=true){let s=String(line||'').trim();if(s.startsWith('|'))s=s.slice(1);if(s.endsWith('|')&&!s.endsWith('\\|'))s=s.slice(0,-1);const cells=[];let cur='',tick=false,math=false;for(let i=0;i<s.length;i++){const ch=s[i];if(ch==='\\'&&s[i+1]==='|'){cur+='|';i++;continue;}if(codeAware&&ch==='`'&&!math)tick=!tick;if(codeAware&&ch==='$'&&!tick&&s[i-1]!=='\\'&&(math?/\S/.test(s[i-1]||''):/[^\s$]/.test(s[i+1]||'')))math=!math;if(ch==='|'&&!tick&&!math){cells.push(cur.trim());cur='';continue;}cur+=ch;}if(tick||math)return splitTableRow(line,false);cells.push(cur.trim());return cells;}
function tableAlign(line){if(typeof line!=='string'||!line.includes('|')||!line.includes('-'))return null;const cells=splitTableRow(line,false);if(!cells.every(c=>/^:?-+:?$/.test(c)))return null;return cells.map(c=>c.startsWith(':')&&c.endsWith(':')?'center':c.endsWith(':')?'right':c.startsWith(':')?'left':'');}
function tableCell(cell,text){String(text||'').split(/<br\s*\/?>/i).forEach((part,i)=>{if(i)cell.append(el('br'));inlineText(cell,part);});}
function emitTable(target,header,align,rows){const wrap=el('div','md-table'),table=el('table'),head=el('thead');const row=(cells,tag)=>{const tr=el('tr');align.forEach((a,i)=>{const cell=el(tag);if(a)cell.style.textAlign=a;tableCell(cell,cells[i]);tr.append(cell);});return tr;};head.append(row(header,'th'));table.append(head);if(rows.length){const body=el('tbody');rows.forEach(r=>body.append(row(r,'td')));table.append(body);}wrap.append(table);target.append(wrap);}
// Block Markdown (CommonMark/GFM subset): fences (``` ~~~), indented code, ATX/setext headings, rules, block quotes
// and GitHub alerts, nested/ordered/task lists, pipe tables, paragraphs with line breaks. Unclosed fences render as code (streaming).
const MD_FENCE=/^ {0,3}(`{3,}|~{3,})[ \t]*([^\s`]*)[^`]*$/,MD_HEADING=/^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$/,MD_SETEXT=/^ {0,3}(=+|-+)[ \t]*$/,MD_HR=/^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$/,MD_QUOTE=/^ {0,3}> ?/,MD_ITEM=/^( *)([-*+]|\d{1,9}[.)])(?:([ \t]+)(.*))?$/,MD_TASK=/^\[([ xX])\][ \t]+/,MD_ALERT=/^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\][ \t]*$/i,MD_ALERTS={note:'注意',tip:'提示',important:'重要',warning:'警告',caution:'小心'},MD_MAX_DEPTH=8;
function mdTabs(line){return line.replace(/^[ \t]+/,m=>{let n=0;for(const ch of m)n=ch==='\t'?n+4-(n%4):n+1;return ' '.repeat(n);});}
function mdIndent(line){return /^ */.exec(line)[0].length;}
function mdItem(line){const m=MD_ITEM.exec(line);return m&&!MD_HR.test(line)?m:null;}
function mdStarts(lines,i){const line=lines[i],item=mdItem(line);return MD_FENCE.test(line)||MD_MATH_OPEN.test(line)||MD_HEADING.test(line)||MD_HR.test(line)||MD_QUOTE.test(line)||!!(item&&item[4]?.trim())||(line.includes('|')&&!!tableAlign(lines[i+1]));}
function mdCode(target,codeText,language){
  const lang=String(language||'').slice(0,30);
  if(lang.toLowerCase()==='svg'){let figure=null;try{figure=svgFigure(codeText);}catch{}if(figure){target.append(figure);return;}}
  const wrapper=el('div','code-block'),header=el('div','code-header'),pre=el('pre'),c=el('code','',codeText);header.append(el('span','',lang||'代码'),button('复制','copy',()=>guarded(()=>copyText(codeText))));pre.append(c);wrapper.append(header,pre);target.append(wrapper);
}
// ```svg fences render as vector figures. DOMParser only builds an inert XML document; the live node is
// rebuilt child by child from the whitelists below, so scripts, foreignObject/iframe/<style>/<image>,
// event handlers, outside hrefs and url(...) references never reach the page (nothing runs or loads).
const SVG_NS='http://www.w3.org/2000/svg',SVG_XLINK_NS='http://www.w3.org/1999/xlink';
// Limits: source 256 000 chars, 4 000 elements, depth 64, viewBox sides <= 100 000, 520px display height.
const SVG_MAX_SOURCE=256000,SVG_MAX_NODES=4000,SVG_MAX_DEPTH=64,SVG_MAX_VIEW=100000,SVG_MAX_ATTR=100000,SVG_MAX_HEIGHT=520;
const SVG_TAG_NAMES=['svg','g','defs','symbol','use','a','title','desc','path','rect','circle','ellipse','line','polyline','polygon','text','tspan','textPath','linearGradient','radialGradient','stop','clipPath','mask','pattern','marker'];
const SVG_TAGS=new Map(SVG_TAG_NAMES.map(name=>[name.toLowerCase(),name]));
const SVG_ATTR_NAMES=['d','x','y','x1','y1','x2','y2','cx','cy','r','rx','ry','width','height','points','viewBox','preserveAspectRatio','transform','pathLength','fill','fill-opacity','fill-rule','stroke','stroke-width','stroke-linecap','stroke-linejoin','stroke-miterlimit','stroke-dasharray','stroke-dashoffset','stroke-opacity','opacity','color','display','visibility','vector-effect','shape-rendering','paint-order','clip-path','clip-rule','clipPathUnits','mask','maskUnits','maskContentUnits','font-family','font-size','font-weight','font-style','font-variant','font-stretch','font-size-adjust','letter-spacing','word-spacing','text-anchor','dominant-baseline','alignment-baseline','baseline-shift','text-decoration','text-rendering','dx','dy','rotate','textLength','lengthAdjust','startOffset','method','spacing','marker-start','marker-mid','marker-end','markerWidth','markerHeight','markerUnits','refX','refY','orient','gradientUnits','gradientTransform','spreadMethod','fx','fy','fr','offset','stop-color','stop-opacity','patternUnits','patternContentUnits','patternTransform','id','href','xlink:href','style'];
const SVG_ATTRS=new Map(SVG_ATTR_NAMES.map(name=>[name.toLowerCase(),name]));
const SVG_STYLE_PROPS=new Set(['fill','fill-opacity','fill-rule','stroke','stroke-width','stroke-linecap','stroke-linejoin','stroke-miterlimit','stroke-dasharray','stroke-dashoffset','stroke-opacity','opacity','color','display','visibility','vector-effect','shape-rendering','paint-order','clip-path','clip-rule','mask','font','font-family','font-size','font-weight','font-style','font-variant','letter-spacing','word-spacing','text-anchor','dominant-baseline','alignment-baseline','baseline-shift','text-decoration','text-rendering','transform','transform-origin','stop-color','stop-opacity','marker-start','marker-mid','marker-end']);
const SVG_URL_REF=/url\(\s*(['"]?)([^'")]*?)\1\s*\)/gi,SVG_BAD_VALUE=/javascript:|vbscript:|data:|https?:|expression\s*\(|@import|behavior:|-moz-binding/i;
let svgSerial=0;
function svgId(value){const id=String(value??'').trim();return /^[A-Za-z_][A-Za-z0-9_.:-]{0,100}$/.test(id)?id:'';}
function svgNumber(value){return String(Number(Number(value).toPrecision(12)));}
function svgLength(value){const m=/^\s*(\d+(?:\.\d+)?(?:e[+-]?\d+)?)\s*(?:px)?\s*$/i.exec(String(value??''));const n=m?Number(m[1]):0;return Number.isFinite(n)&&n>0&&n<=SVG_MAX_VIEW?n:0;}
function svgRefs(value,prefix){
  if(value.length>SVG_MAX_ATTR||/url\s*\(/i.test(value.replace(SVG_URL_REF,'')))return null;
  let bad=false;
  const out=value.replace(SVG_URL_REF,(all,quote,ref)=>{const ref2=ref.trim(),id=ref2.startsWith('#')?svgId(ref2.slice(1)):'';if(!id){bad=true;return all;}return 'url('+quote+'#'+prefix+id+quote+')';});
  return bad?null:out;
}
function svgAttrValue(value,prefix){
  const raw=String(value??'');
  if(raw.length>SVG_MAX_ATTR)return null;
  const compact=raw.replace(/[\x00-\x20\x7f]+/g,'');
  if(SVG_BAD_VALUE.test(compact)||compact.includes('//'))return null;
  return svgRefs(raw,prefix);
}
function svgStyle(out,raw,prefix){
  for(const part of String(raw??'').split(';')){
    const at=part.indexOf(':');if(at<1)continue;
    const prop=part.slice(0,at).trim().toLowerCase(),value=part.slice(at+1).trim();
    if(!SVG_STYLE_PROPS.has(prop)||!value||value.length>500||/[\\<>@]/.test(value))continue;
    const compact=value.replace(/[\x00-\x20\x7f]+/g,'');
    if(SVG_BAD_VALUE.test(compact)||compact.includes('//'))continue;
    const leftover=value.replace(SVG_URL_REF,'');let bad=false;
    const clean=value.replace(SVG_URL_REF,(all,quote,ref)=>{const ref2=ref.trim(),id=ref2.startsWith('#')?svgId(ref2.slice(1)):'';if(!id){bad=true;return all;}return 'url('+quote+'#'+prefix+id+quote+')';});
    if(bad||/url\s*\(/i.test(leftover))continue;
    try{out.style.setProperty(prop,clean);}catch{}
  }
}
function svgClone(node,prefix,budget,depth,isRoot){
  if(node.nodeType===3||node.nodeType===4){const text=node.nodeValue||'';return text?document.createTextNode(text):null;}
  if(node.nodeType!==1)return null;
  if(depth>SVG_MAX_DEPTH)throw new Error('SVG too deep');
  if(++budget.nodes>SVG_MAX_NODES)throw new Error('SVG too many nodes');
  const tag=SVG_TAGS.get(String(node.localName||'').toLowerCase());if(!tag)return null;
  const out=document.createElementNS(SVG_NS,tag);
  for(const attr of [...node.attributes]){
    const name=String(attr.name||'').toLowerCase();
    if(name.startsWith('on'))continue;
    if(name==='id'){const id=svgId(attr.value);if(id)out.setAttribute('id',prefix+id);continue;}
    if(name==='href'||name==='xlink:href'){const m=/^#([A-Za-z_][A-Za-z0-9_.:-]{0,100})$/.exec(String(attr.value||'').trim());if(m){const href='#'+prefix+m[1];out.setAttribute('href',href);out.setAttributeNS(SVG_XLINK_NS,'xlink:href',href);}continue;}
    if(name==='style'){svgStyle(out,attr.value,prefix);continue;}
    const canonical=SVG_ATTRS.get(name);if(!canonical)continue;
    if(name==='viewbox'){const view=isRoot?null:svgViewBoxValue(attr.value);if(view)out.setAttribute(canonical,view);continue;}
    if(isRoot&&(name==='width'||name==='height'))continue;
    const value=svgAttrValue(attr.value,prefix);if(value!==null)out.setAttribute(canonical,value);
  }
  for(const child of [...node.childNodes]){const clean=svgClone(child,prefix,budget,depth+1,false);if(clean)out.append(clean);}
  return out;
}
function svgViewBoxValue(raw){
  const text=String(raw??'').trim();if(!text)return null;
  const nums=text.split(/[\s,]+/).filter(Boolean).map(Number);
  if(nums.length!==4||nums.some(n=>!Number.isFinite(n)||Math.abs(n)>SVG_MAX_VIEW)||nums[2]<=0||nums[3]<=0)return null;
  return nums.map(svgNumber).join(' ');
}
function svgRootView(root){
  const view=svgViewBoxValue(root.getAttribute('viewBox')||root.getAttribute('viewbox'));
  if(view)return view;
  const w=svgLength(root.getAttribute('width')),h=svgLength(root.getAttribute('height'));
  return w&&h?'0 0 '+svgNumber(w)+' '+svgNumber(h):null;
}
function svgParse(text){
  if(typeof DOMParser!=='function')return null;
  const source=String(text??'');
  if(!source.trim()||source.length>SVG_MAX_SOURCE||/<!DOCTYPE|<!ENTITY|<\?xml-stylesheet/i.test(source))return null;
  let doc;try{doc=new DOMParser().parseFromString(source,'image/svg+xml');}catch{return null;}
  const root=doc&&doc.documentElement;
  if(!root||String(root.localName||'').toLowerCase()!=='svg')return null;
  if(doc.querySelector&&doc.querySelector('parsererror'))return null;
  const rootW=svgLength(root.getAttribute('width')),rootH=svgLength(root.getAttribute('height')),view=svgRootView(root);if(!view)return null;
  const prefix='mwsvg'+(++svgSerial)+'-',budget={nodes:0};
  let svg;try{svg=svgClone(root,prefix,budget,0,true);}catch{return null;}
  if(!svg)return null;
  svg.setAttribute('viewBox',view);svg.setAttribute('focusable','false');
  // Explicit pixel sizes keep icons small; viewBox-only drawings still use the full message width.
  if(rootW&&rootH){svg.setAttribute('width',svgNumber(rootW));svg.setAttribute('height',svgNumber(rootH));}
  return {svg,prefix};
}
function svgTitle(svg){const title=[...svg.children].find(node=>node.localName==='title');return title?(title.textContent||'').trim():'';}
function svgSource(parsed){
  if(typeof XMLSerializer!=='function')return '';
  let source='';try{source=new XMLSerializer().serializeToString(parsed.svg);}catch{return '';}
  return parsed.prefix?source.split(parsed.prefix).join(''):source;
}
function svgFileName(title){
  let base=String(title||'').replace(/[\\/:*?"<>|\u0000-\u001f]+/g,' ').replace(/\s+/g,'-').replace(/^[.\-\s]+|[.\-\s]+$/g,'').slice(0,60).replace(/[.\-\s]+$/,'');
  if(!base||/^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?$/i.test(base))base='vector';
  return /\.svg$/i.test(base)?base:base+'.svg';
}
function svgDownload(parsed,title){
  const source=svgSource(parsed);if(!source)throw new Error('无法生成 SVG 文件。');
  const name=svgFileName(title),blob=new Blob(['<?xml version="1.0" encoding="UTF-8"?>\n'+source],{type:'image/svg+xml;charset=utf-8'}),url=URL.createObjectURL(blob),a=el('a');
  a.href=url;a.download=name;a.hidden=true;document.body.append(a);a.click();a.remove();
  setTimeout(()=>URL.revokeObjectURL(url),2000);toast('已下载 '+name);
}
function svgFigure(codeText){
  const parsed=svgParse(codeText);if(!parsed)return null;
  const title=svgTitle(parsed.svg),wrapper=el('div','code-block svg-block'),header=el('div','code-header'),actions=el('div','svg-actions'),figure=el('div','svg-figure');
  header.append(el('span','svg-caption',title?'矢量图 · '+title:'矢量图'),actions);
  figure.setAttribute('role','img');figure.setAttribute('aria-label','矢量图'+(title?'：'+title:''));
  figure.style.maxHeight=(SVG_MAX_HEIGHT+28)+'px';
  figure.append(parsed.svg);
  actions.append(button('复制 SVG','copy',()=>guarded(()=>{const source=svgSource(parsed);if(!source)throw new Error('无法生成 SVG 源码。');return copyText(source);})),button('下载','file',()=>guarded(()=>svgDownload(parsed,title))));
  wrapper.append(header,figure);
  return wrapper;
}
// LaTeX math via vendored KaTeX (static/vendor/katex). Untrusted input: trust off, size/expansion capped; parse errors
// show the source text. KaTeX's own setAttribute('style') on SVG is blocked by CSP, so widths are re-applied via CSSOM.
const MD_MATH_OPEN=/^ {0,3}(\$\$|\\\[|\\begin\{[a-zA-Z]+\*?\})/,MD_MATH_OPTIONS={throwOnError:true,strict:'ignore',trust:false,maxSize:40,maxExpand:500,output:'htmlAndMathml'};
function mdMath(container,tex,display,raw,block){const host=el(block?'div':'span',display?'md-math md-math-display':'md-math');tex=String(tex||'').trim();try{if(typeof katex==='undefined'||!tex)throw new Error('KaTeX unavailable');katex.render(tex,host,{...MD_MATH_OPTIONS,displayMode:display});host.querySelectorAll?.('svg[width]').forEach(svg=>{if(!svg.style.width)svg.style.width=svg.getAttribute('width');});}catch{host.replaceChildren();host.className+=' md-math-error';host.title='公式无法解析，显示原文';host.append(document.createTextNode(raw));}container.append(host);}
function mdMathBlock(lines,start){const first=lines[start].trim(),env=/^\\begin\{([a-zA-Z]+\*?)\}/.exec(first),[open,close]=env?['','\\end{'+env[1]+'}']:first.startsWith('$$')?['$$','$$']:['\\[','\\]'];const parts=[];let i=start,rest=first.slice(open.length),tail='';for(;;){const at=rest.indexOf(close);if(at>=0){tail=rest.slice(at+close.length).trim();if(tail&&i===start&&!env)return null;parts.push(env?rest.slice(0,at+close.length):rest.slice(0,at));break;}parts.push(rest);if(i+1>=lines.length)break;rest=lines[++i];}return {end:i,tex:parts.join('\n'),raw:lines.slice(start,i+1).join('\n'),tail};}
function mdParagraph(target,lines){lines.forEach((line,i)=>{if(i)target.append(el('br'));inlineText(target,line.trim().replace(/\\$/,''));});}
function mdQuote(target,lines,start,depth){const inner=[];let i=start;while(i<lines.length&&lines[i].trim()){if(MD_QUOTE.test(lines[i]))inner.push(lines[i].replace(MD_QUOTE,''));else if(inner.at(-1)?.trim()&&!mdStarts(lines,i))inner.push(lines[i]);else break;i++;}const alert=MD_ALERT.exec(inner[0]||''),quote=el('blockquote',alert?'md-alert md-alert-'+alert[1].toLowerCase():'');if(alert){quote.append(el('p','md-alert-title',MD_ALERTS[alert[1].toLowerCase()]));inner.shift();}mdBlocks(quote,inner,depth+1,false);target.append(quote);return i;}
function mdList(target,lines,start,depth){
  const head=mdItem(lines[start]),ordered=/\d/.test(head[2]),base=head[1].length,list=el(ordered?'ol':'ul'),bodies=[];
  if(ordered&&parseInt(head[2],10)!==1)list.setAttribute('start',String(parseInt(head[2],10)));
  const sibling=m=>m&&/\d/.test(m[2])===ordered&&m[1].length<=base+1;
  let i=start,loose=false;
  while(i<lines.length){
    const m=mdItem(lines[i]);if(!sibling(m))break;
    const indent=m[1].length,offset=indent+m[2].length+(m[3]&&m[3].length<=4?m[3].length:1),body=[m[4]||''];let j=i+1;
    while(j<lines.length){
      const line=lines[j];
      if(!line.trim()){let k=j;while(k<lines.length&&!lines[k].trim())k++;if(k<lines.length&&mdIndent(lines[k])>indent){while(j<k){body.push('');j++;}loose=true;continue;}break;}
      if(mdIndent(line)>indent){body.push(line.slice(Math.min(mdIndent(line),offset)));j++;continue;}
      if(body.at(-1).trim()&&!mdStarts(lines,j)){body.push(line.trim());j++;continue;}
      break;
    }
    bodies.push(body);i=j;
    if(i<lines.length&&!lines[i].trim()){let k=i;while(k<lines.length&&!lines[k].trim())k++;if(k<lines.length&&sibling(mdItem(lines[k]))){loose=true;i=k;continue;}break;}
  }
  for(const body of bodies){const li=el('li'),task=MD_TASK.exec(body[0]);if(task){const box=el('input','md-task');box.type='checkbox';box.disabled=true;box.checked=task[1]!==' ';box.setAttribute('aria-label',box.checked?'已完成':'未完成');li.className='md-task-item';li.append(box);body[0]=body[0].slice(task[0].length);}if(depth>=MD_MAX_DEPTH)inlineText(li,body.join(' '));else mdBlocks(li,body,depth+1,!loose);list.append(li);}
  target.append(list);return i;
}
function mdBlocks(target,lines,depth,tight){
  let paragraph=[],inlined=false;
  const flush=()=>{if(!paragraph.length)return;if(tight&&!inlined){mdParagraph(target,paragraph);inlined=true;}else{const p=el('p');mdParagraph(p,paragraph);target.append(p);}paragraph=[];};
  for(let i=0;i<lines.length;i++){
    const line=lines[i];
    if(!line.trim()){flush();continue;}
    if(mdIndent(line)>=4){if(paragraph.length){paragraph.push(line);continue;}const code=[];let j=i;while(j<lines.length&&(mdIndent(lines[j])>=4||!lines[j].trim())){code.push(lines[j].slice(4));j++;}while(code.length&&!code.at(-1).trim())code.pop();mdCode(target,code.join('\n'),'');i=j-1;continue;}
    const fence=MD_FENCE.exec(line);
    if(fence){flush();const mathFence=/^(math|latex-math|katex)$/i.test(fence[2]);const close=new RegExp('^ {0,3}\\'+fence[1][0]+'{'+fence[1].length+',}[ \\t]*$'),strip=new RegExp('^ {0,'+mdIndent(line)+'}'),code=[];let j=i+1;while(j<lines.length&&!close.test(lines[j])){code.push(lines[j].replace(strip,''));j++;}if(mathFence)mdMath(target,code.join('\n'),true,lines.slice(i,j+1).join('\n'),true);else mdCode(target,code.join('\n'),fence[2]);i=j;continue;}
    const math=MD_MATH_OPEN.test(line)&&mdMathBlock(lines,i);
    if(math){flush();mdMath(target,math.tex,true,math.raw,true);if(math.tail){const p=el('p');inlineText(p,math.tail);target.append(p);}i=math.end;continue;}
    const align=line.includes('|')?tableAlign(lines[i+1]):null;
    if(align&&splitTableRow(line).length===align.length){flush();const rows=[];let j=i+2;while(j<lines.length&&lines[j].trim()&&lines[j].includes('|')&&!MD_FENCE.test(lines[j])){rows.push(splitTableRow(lines[j]));j++;}emitTable(target,splitTableRow(line),align,rows);i=j-1;continue;}
    const setext=paragraph.length&&MD_SETEXT.exec(line);
    if(setext){const h=el(setext[1][0]==='='?'h2':'h3');mdParagraph(h,paragraph);paragraph=[];target.append(h);continue;}
    const heading=MD_HEADING.exec(line);
    if(heading){flush();const h=el('h'+Math.min(heading[1].length+1,5));inlineText(h,(heading[2]||'').replace(/(^|[ \t]+)#+$/,''));target.append(h);continue;}
    if(MD_HR.test(line)){flush();target.append(el('hr'));continue;}
    if(MD_QUOTE.test(line)&&depth<MD_MAX_DEPTH){flush();i=mdQuote(target,lines,i,depth)-1;continue;}
    const item=mdItem(line);
    if(item&&(!paragraph.length||(item[4]?.trim()&&(!/\d/.test(item[2])||parseInt(item[2],10)===1)))){flush();i=mdList(target,lines,i,depth)-1;continue;}
    paragraph.push(line);
  }
  flush();
}
function renderMarkdown(target,text){target.replaceChildren();const lines=String(text||'').replace(/\r\n?/g,'\n').split('\n').map(mdTabs);mdBlocks(target,lines,0,false);}
// Clipboard API first; execCommand fallback for hosts that refuse clipboard-write.
function legacyCopy(text){const area=el('textarea');area.value=text;area.setAttribute('readonly','');area.style.cssText='position:fixed;left:-9999px;top:0;opacity:0';document.body.append(area);area.select();let ok=false;try{ok=document.execCommand('copy');}catch{ok=false;}area.remove();return ok;}
async function copyText(text){text=String(text??'');try{await navigator.clipboard.writeText(text);}catch{if(!legacyCopy(text))throw new Error('无法访问剪贴板，请手动选中文字后复制。');}toast('已复制');}
function selectionIn(node){const s=window.getSelection();return !!(s&&!s.isCollapsed&&node&&(node.contains(s.anchorNode)||node.contains(s.focusNode)));}
function isEditable(target){return !!target?.closest?.('input,textarea,select,[contenteditable=""],[contenteditable="true"]');}
// Ctrl+C on selected reply text: copy explicitly so it works even when the host swallows the shortcut.
document.addEventListener('keydown',e=>{if(!(e.ctrlKey||e.metaKey)||e.altKey||e.shiftKey||e.key.toLowerCase()!=='c'||isEditable(e.target))return;const s=window.getSelection();const text=s&&!s.isCollapsed?s.toString():'';if(!text)return;e.preventDefault();guarded(()=>copyText(text));},true);
const USAGE_FIELDS=[['input_tokens','输入合计'],['uncached_input_tokens','普通输入'],['cache_write_tokens','缓存写入'],['cache_read_tokens','缓存读取'],['output_tokens','输出']];
function usageCount(value){return typeof value==='number'&&Number.isFinite(value)&&value>=0?value:null;}
function usageValue(usage,key){const value=usageCount(usage?.[key]);if(value!==null)return value.toLocaleString('zh-CN');const known=usageCount(usage?.known_totals?.[key]),reported=usageCount(usage?.reported_requests?.[key]),requests=usageCount(usage?.requests);return known!==null&&reported!==null&&reported>0&&requests!==null&&reported<requests?known.toLocaleString('zh-CN')+'（已报告部分）':'未报告';}
function usagePartial(usage){const requests=usageCount(usage.requests),reported=usageCount(usage.usage_reported_requests),cached=usageCount(usage.cache_reported_requests);return requests!==null&&((reported!==null&&reported>0&&reported<requests)||(cached!==null&&cached>0&&cached<requests)||USAGE_FIELDS.some(([key])=>{const count=usageCount(usage.reported_requests?.[key]);return count!==null&&count>0&&count<requests;}));}
function usageSummary(usage){const text='Token · 输入 '+usageValue(usage,'input_tokens')+' · 输出 '+usageValue(usage,'output_tokens')+' · 缓存读取 '+usageValue(usage,'cache_read_tokens');return text+(usagePartial(usage)&&!text.includes('已报告部分')?' · 已报告部分':'');}
function applyUsageEvent(run,event){if(event.usage&&typeof event.usage==='object'&&!Array.isArray(event.usage))run.usage=event.usage;}
// Live text events carry the segment metadata the worker persisted first. Non-final
// segments are collected for the folded 工作过程 view; the final answer stays in run.output.
// R15: streamed draft of the current step (local models). Replaced by the
// authoritative 'text' event when the step completes; never saved.
function applyDeltaEvent(run,event){
  if(event.reset){run.draft='';return;}
  run.draft=(run.draft||'')+(event.text||'');
}
function applyTextEvent(run,event){
  const s=event.segment;
  const origin={};
  for(const key of ['agent_id','agent_label','parent_call_id'])if(s?.[key]||event[key])origin[key]=s?.[key]||event[key];
  if((!s||s.final!==false)&&!Object.keys(origin).length)run.output+=event.text||'';
  if(!s||s.final||!Number.isInteger(s.seq)||s.seq<1)return;
  const text=(event.text||'').replace(/^\n+/,'');
  if(!text.trim())return;
  const existing=run.process.find(item=>item.seq===s.seq);
  if(existing){Object.assign(existing,origin);if(s.saved===false)existing.saved=false;return;}
  const item={seq:s.seq,step:s.step,text,saved:s.saved!==false,...origin};
  if(s.kind==='thought'){item.kind='thought';if(Number.isInteger(s.elapsed_ms))item.elapsed_ms=s.elapsed_ms;}
  run.process.push(item);
  run.process.sort((a,b)=>a.seq-b.seq);
}
// R04: where the request characters went (local character counts, not tokens).
const CONTEXT_LABELS=[['system','系统提示'],['tool_schemas','工具定义'],['user_text','用户消息'],['user_notes','执行中补充'],['checkpoint','续接摘要'],['assistant_text','助手文字'],['reasoning','推理记录'],['tool_calls','工具调用'],['tool_results','工具结果'],['media','图片'],['overhead','格式开销']];
function contextView(context){const last=context?.last,total=usageCount(last?.request_chars);if(!last||!total)return null;
  const parts=CONTEXT_LABELS.map(([key,label])=>[label,usageCount(last.categories?.[key])]).filter(([,value])=>value).sort((a,b)=>b[1]-a[1]);
  const requests=usageCount(context.requests),peak=usageCount(context.peak_request_chars),checkpoints=usageCount(context.checkpoints);
  let tail=(requests?'共 '+requests+' 次请求':'')+(peak?' · 峰值 '+peak.toLocaleString('zh-CN')+' 字符':'');if(checkpoints)tail+=' · 续接 '+checkpoints+' 次';
  const tokens=usageCount(last.input_token_estimate),limit=usageCount(last.input_token_limit),soft=usageCount(last.soft_input_token_limit),output=usageCount(last.reserved_output_tokens),tokenMode=last.budget_mode==='tokens';
  const head='最近一次请求 '+(tokenMode&&tokens!==null?'约 '+tokens.toLocaleString('zh-CN')+' token · ':'')+total.toLocaleString('zh-CN')+' 字符';
  const budget=tokenMode&&limit!==null?'可用输入 '+limit.toLocaleString('zh-CN')+' token'+(soft!==null?' · 接续参考 '+soft.toLocaleString('zh-CN'):'')+(output!==null?' · 输出预留 '+output.toLocaleString('zh-CN'):''):'';
  const note=tokenMode?'接续按所选模型的 token 预算判断，无统一字符上限。计数优先用上游已返回用量校准；其余部分为本机估计。下方构成按字符统计，不是 token 占比。':'本机按发送前请求统计的字符数（不是 token），只记大小，不记内容。';
  return {head,budget,note,parts:parts.map(([label,value])=>label+' '+Math.max(1,Math.round(value*100/total))+'%').join(' · '),tail};}
// Replayed polls carry the same request number; keep one entry per request.
function applyContextEvent(run,event){const m=event.metrics;if(!m||typeof m!=='object'||!Number.isInteger(m.request)||m.request<1||!usageCount(m.request_chars))return;
  run.contextSeen=run.contextSeen||new Map();run.contextSeen.set(m.request,m);const rows=[...run.contextSeen.entries()].sort((a,b)=>a[0]-b[0]).map(([,row])=>row);
  run.context={requests:rows.length,last:rows.at(-1),peak_request_chars:Math.max(...rows.map(row=>row.request_chars)),checkpoints:rows.filter(row=>row.checkpoint===true).length};}
function renderUsage(node,usage,context){
  let details=node.querySelector('.message-usage');const hasUsage=!!usage&&typeof usage==='object'&&!Array.isArray(usage),view=contextView(context);if(!hasUsage&&!view){details?.remove();return;}
  const usageSig=JSON.stringify([usage,context]);if(details&&details._sig===usageSig)return;
  if(!details){details=el('details','message-usage');const meta=messageMeta(node);meta.insertBefore(details,meta.children?.[0]||null);}details._sig=usageSig;
  const summary=el('summary','',hasUsage?usageSummary(usage):'上下文 · '+view.head),body=el('div','usage-details');
  if(hasUsage){const counts=el('dl','usage-counts');
  for(const [key,label]of USAGE_FIELDS)counts.append(el('dt','',label),el('dd','',usageValue(usage,key)));
  const requests=usageCount(usage.requests),reported=usageCount(usage.usage_reported_requests),cached=usageCount(usage.cache_reported_requests);let coverage=requests===null?'按来源回传累计':'已记录 '+requests+' 次响应';if(reported!==null)coverage+=' · '+reported+' 次返回用量';if(cached!==null)coverage+=' · '+cached+' 次返回缓存数据';
  body.append(counts,el('p','usage-note',coverage),el('p','usage-note','单位为 token；未报告不等于 0。仅统计上游已回传用量，断线或中止前未回传的用量不在其中；不估算费用。'));}
  if(view){body.append(el('p','usage-note context-head','上下文构成 · '+view.head+(view.tail?' · '+view.tail:'')));if(view.budget)body.append(el('p','usage-note context-budget',view.budget));body.append(el('p','usage-note context-parts',view.parts),el('p','usage-note',view.note));}
  const compact=context?.last?.checkpoint_details;if(compact){const tokens=usageCount(compact.input_tokens_before)!==null&&usageCount(compact.input_tokens_after)!==null;body.append(el('p','usage-note','本次续接：'+(tokens?compact.input_tokens_before+' → '+compact.input_tokens_after+' 估计 token；减少 '+compact.gain_tokens+' token。':compact.request_chars_before+' → '+compact.request_chars_after+' 字符；减少 '+compact.gain_chars+' 字符。')));}
  details.replaceChildren(summary,body);
}
// Request attempts are separate from model steps and provider usage responses.
function applyRequestEvent(run,raw){const e=raw.event;if(!e||!Number.isInteger(e.seq)||e.seq<1||!['start','complete','error','retry'].includes(e.stage))return;
  run.requestSeen=run.requestSeen||new Map();run.requestSeen.set(e.seq,e);const rows=[...run.requestSeen.values()].sort((a,b)=>a.seq-b.seq),attempts=new Map();for(const row of rows)attempts.set(row.request_seq+':'+row.attempt,row);
  run.requests={requests:new Set(rows.map(row=>row.request_seq)).size,attempts:attempts.size,elapsed_ms:[...attempts.values()].reduce((n,row)=>n+(row.elapsed_ms||0),0),errors:rows.filter(row=>row.stage==='error').length,last:rows.at(-1),recent:rows.slice(-20),events:rows.length};
  if(e.stage==='start')run.statusText='步骤 '+e.step+' · 请求 '+e.request_seq+' · 尝试 '+e.attempt+'，等待模型响应';
}
function requestStatusText(run,now=Date.now()){const last=run.requests?.last;if(last?.stage!=='start')return run.statusText||'正在处理…';const stamp=Date.parse(last.timestamp),seconds=Number.isFinite(stamp)?Math.max(0,Math.floor((now-stamp)/1000)):0;return '步骤 '+last.step+' · 请求 '+last.request_seq+' · 尝试 '+last.attempt+'，等待模型响应 '+seconds+' 秒';}
function requestDetails(event){const p=event.performance||{},d=event.diagnostics||{},parts=[];
  for(const [key,label]of [['prepare_ms','本机准备'],['checkpoint_ms','压缩'],['headers_ms','响应头'],['first_body_ms','首正文'],['http_ms','HTTP'],['gateway_route_ms','网关选择'],['gateway_prepare_ms','资源准备']])if(Number.isInteger(p[key]))parts.push(label+' '+(p[key]/1000).toFixed(3)+' 秒');
  if(d.reason)parts.push('原因类别 '+d.reason);if(d.param)parts.push('参数 '+d.param);if(d.request_id)parts.push('Request ID '+d.request_id);return parts.join(' · ');}
function messageMeta(node){let box=node.querySelector('.message-meta');if(!box){box=el('div','message-meta');node.insertBefore(box,node.querySelector('.message-actions')||null);}return box;}
function renderRequests(node,requests){let details=node.querySelector('.message-requests:not(.message-activity)');if(!requests){details?.remove();return;}const requestSig=JSON.stringify(requests);if(details&&details._sig===requestSig)return;if(!details){details=el('details','message-requests');const meta=messageMeta(node);meta.insertBefore(details,meta.querySelector('.message-activity'));}details._sig=requestSig;details.replaceChildren();
  details.append(el('summary','','请求记录 · '+requests.requests+' 次请求 · '+requests.attempts+' 次尝试'));
  const body=el('div','usage-body');body.append(el('p','usage-note','请求等待累计 '+((requests.elapsed_ms||0)/1000).toFixed(1)+' 秒 · '+(requests.errors||0)+' 次失败；与工具执行时间、用量响应数分别记录。'));
  const labels={start:'开始',complete:'响应完成',error:'失败',retry:'准备重试'};for(const e of requests.recent||[]){body.append(el('p','usage-note','步骤 '+e.step+' / 请求 '+e.request_seq+' / 尝试 '+e.attempt+' · '+labels[e.stage]+' · '+(e.elapsed_ms/1000).toFixed(1)+' 秒'+(e.http_status?' · HTTP '+e.http_status:'')+(e.error_code?' · '+e.error_code:'')));const detail=requestDetails(e);if(detail)body.append(el('p','usage-note',detail));}
  if(requests.events>20)body.append(el('p','usage-note','仅显示最近 20 条事件，完整时间线已保存在本机历史。'));details.append(body);
}
function applyActivityEvent(run,raw){const e=raw.event;if(!e||!Number.isInteger(e.seq)||e.seq<1||!['model_step','tool_batch','user_wait'].includes(e.kind))return;
  run.activitySeen=run.activitySeen||new Map();run.activitySeen.set(e.seq,e);const rows=[...run.activitySeen.values()].sort((a,b)=>a.seq-b.seq);
  run.activity={events:rows.length,elapsed_ms:Object.fromEntries(['model_step','tool_batch','user_wait'].map(k=>[k,rows.filter(r=>r.kind===k).reduce((n,r)=>n+r.elapsed_ms,0)])),readback_calls:rows.reduce((n,r)=>n+(r.readback_calls||0),0),readback_chars:rows.reduce((n,r)=>n+(r.readback_chars||0),0)};}
function activityView(activity){if(!activity)return '';const t=activity.elapsed_ms||{};return [['model_step','模型步骤'],['tool_batch','工具执行'],['user_wait','等你答复']].map(([k,l])=>l+' '+((t[k]||0)/1000).toFixed(1)+' 秒').join(' · ');}
function renderActivity(node,activity){let details=node.querySelector('.message-activity');if(!activity){details?.remove();return;}const activitySig=JSON.stringify(activity);if(details&&details._sig===activitySig)return;if(!details){details=el('details','message-requests message-activity');messageMeta(node).append(details);}details._sig=activitySig;details.replaceChildren(el('summary','','执行耗时'),el('p','usage-note',activityView(activity)),el('p','usage-note','模型步骤包含组包、HTTP 和重试等待；请求记录是其内部明细，不重复相加。工具并行按批次墙钟计时。'));
  if(activity.readback_calls)details.append(el('p','usage-note','续接后证据回读 '+activity.readback_calls+' 次，传回 '+activity.readback_chars+' 字符。'));}
function messageNode(message){const node=el('article','message '+message.role);node.dataset.messageId=message.id;const header=el('div','message-header'),isUser=message.role==='user'; 
  const history=message.transfer,kind=history?.role;
  const label=isUser?'你':kind==='notice'?'迁移提示':kind==='children'?'子代理活动':history?.tool_only?'历史工具':history?.review?'复核':history?.source||providerLabel(message.provider);
  header.append(el('span','message-avatar',isUser?'我':label.slice(0,1)),el('span','message-label',isUser?'你':label));
  if(!isUser&&history?.review)header.append(el('span','message-model',history.source||message.model||''));
  else if(!isUser&&(!history||(!history.source&&kind==='assistant'&&!history.tool_only)))header.append(el('span','message-model',message.model||''));
  header.append(el('time','message-time',dateText(message.created_at)));const content=el('div','message-content');if(kind==='children'){
    try{for(const child of JSON.parse(message.content))content.append(el('p','',[child.name,child.status,...child.steps].join(' · ')));}
    catch{content.textContent=message.content;}
  }else if(kind==='notice')content.textContent=message.content;
  else renderMarkdown(content,message.content);
  if(!message.content&&message.status==='pending')content.append(el('p','pending-text','正在准备回应…'));node.append(header,content);renderMessageAttachments(node,message.attachments);if(!isUser&&message.status!=='pending'){const actions=el('div','message-actions');actions.append(button('复制','copy',()=>guarded(()=>copyText(message.content))),button('记住选文','memory',()=>rememberMessage(message,node),'remember-selection'));node.append(actions);if(message.status==='error'||message.status==='cancelled'){if(message.status==='error'||!String(message.content||'').trim().endsWith('已停止生成。'))node.insertBefore(el('div','message-status '+message.status,message.status==='error'?'本次调用未完成':'本次生成已停止'),actions);if(!history&&message.id===state.chat?.messages?.at(-1)?.id&&!state.runs.has(state.chat?.id))actions.prepend(button('重试','refresh',()=>guarded(retryLastRun),'retry-button'),el('span','action-divider'));}}if(!isUser){renderUsage(node,message.usage,message.context);renderRequests(node,message.requests);renderActivity(node,message.activity);}return node;}
// Manual retry: same as typing "重试" — the unfinished run's tool history is replayed, so the model resumes instead of restarting. Leaves the composer draft alone.
async function retryLastRun(){const chat=state.chat;if(!chat||state.runs.has(chat.id)||state.retrying||globalThis.MWTeam?.selectionBusy?.())return;const team=Boolean(globalThis.MWTeam?.selection?.()),route=globalThis.MWTeam?.requestRoute?.()||{provider:state.provider,model:state.model};if(!team&&!selectedProvider()?.configured)throw new Error('请先连接所选模型来源。');const mode=composerMode();if(!team&&!modelCanUse(currentModel(),mode))throw new Error('此模型不支持当前模式。');state.retrying=true;document.querySelectorAll('.retry-button').forEach(b=>b.disabled=true);try{const teamConfig=globalThis.MWTeam?.sendField?.()||{};const data=await api('/api/send',{chat_id:chat.id,expected_project_id:chat.project_id,provider:route.provider,model:route.model,text:'重试',mode,...effortField(),...teamConfig,attachment_ids:[]});globalThis.MWTeam?.sent?.(teamConfig);await loadChat(chat.id);startPolling(data.run_id,chat.id);await refreshChats();scrollBottom(true);}finally{state.retrying=false;document.querySelectorAll('.retry-button').forEach(b=>b.disabled=false);}}
function messageSig(m){const tools=m.tools||state.receipts.get(m.id)||[],content=m.content||'';
  return [m.status,content.length,content.slice(-120),tools.length,tools.map(t=>t.status||'').join(''),JSON.stringify(m.process||[]),(m.attachments||[]).length,
    JSON.stringify(m.usage||null).length,JSON.stringify(m.context||null).length,m.requests?.requests||0,m.requests?.attempts||0,JSON.stringify(m.activity||null).length,
    m.id===state.chat?.messages?.at(-1)?.id&&!state.runs.has(state.chat?.id),m.model||''].join('|');}
function graftMessageParts(prev,node,done){
  const content=node.querySelector(':scope>.message-content');
  const work=prev.querySelector(':scope>.message-work');
  const fresh=node.querySelector(':scope>.message-meta');
  if(work){
    node.insertBefore(work,content);
    const meta=work.querySelector('.message-meta');
    if(meta)fresh?.remove();
    else if(fresh)work.querySelector('.message-work-body').append(fresh);
    if(done&&!work._userToggled&&!selectionIn(work)&&work.open){
      const focused=work.contains(document.activeElement);work.open=false;
      if(focused)work.querySelector('.message-work-summary')?.focus({preventScroll:true}); // keep keyboard users on the folded section
    }
  }else{
    for(const selector of ['.work-flow','.message-meta']){
      const part=prev.querySelector(':scope>'+selector);
      if(!part)continue;
      if(selector==='.message-meta'&&fresh)fresh.replaceWith(part);
      else node.insertBefore(part,content);
    }
  }
  const agents=prev.querySelector(':scope>.agent-groups');
  if(agents)node.insertBefore(agents,content);
  const ask=prev.querySelector(':scope>.ask-card');
  if(ask&&!done)node.insertBefore(ask,content);
  const resources=prev.querySelector(':scope>.message-resources');
  if(resources)node.insertBefore(resources,node.querySelector('.message-actions')||null);
}
function renderMessages(){
  const list=$('messageList'),chatId=state.chat?.id||'',same=list._chatId===chatId;list._chatId=chatId;
  if(state.chat&&same&&list._auxRows&&!state.chat.auxiliary_chats)state.chat.auxiliary_chats=list._auxRows;
  if(!same)delete list._auxRows;
  const old=same?(list._nodes||new Map()):new Map(),next=new Map(),wanted=[];
  if(state.chat?.parent_delegation){const parent=state.chat.parent_delegation;let back=list._back;if(!back||back._target!==parent.parent_chat_id){back=button('返回父对话',null,()=>guarded(()=>loadChat(parent.parent_chat_id)),'delegation-open');back._target=parent.parent_chat_id;list._back=back;}wanted.push(back);}
  for(const message of state.chat?.messages||[]){
    const sig=messageSig(message),prev=old.get(message.id);let node=prev;
    if(!prev||prev._sig!==sig){
      node=messageNode(message);const tools=message.tools||state.receipts.get(message.id);
      if(prev){graftMessageParts(prev,node,message.status!=='pending');renderUsage(node,message.usage,message.context);renderRequests(node,message.requests);renderActivity(node,message.activity);}
      if(message.role==='assistant'){
        const live=message.status==='pending'&&state.runs.get(chatId);
        renderActivityParts(node,live?.tools?.length?live.tools:tools,live?.process?.length?live.process:message.process,Boolean(live));
      }else if(tools?.length){renderTools(node,tools);renderProgress(node,tools);}
      node._sig=sig;if(same&&!prev)node.classList.add('arrive');
    }else renderDelegations(node,message);
    renderMessageWork(node,message,state.runs.get(chatId));
    next.set(message.id,node);wanted.push(node);
  }
  list._nodes=next;globalThis.MWSidebar?.checkVisible();let cursor=list.firstChild;
  for(const node of wanted){if(node===cursor){cursor=cursor.nextSibling;continue;}list.insertBefore(node,cursor);}
  while(cursor){const after=cursor.nextSibling;cursor.remove();cursor=after;}
  if(agentView.panel&&!agentView.panel.isConnected)closeAgentInspector(false);
  ensureAuxiliaryChats(state.chat);
  renderRail();renderDelegationPanel();const run=state.runs.get(state.chat?.id);if(run)paintRun(run);
}
// Delegated child tasks live inside the parent conversation: one collapsible card per child under the
// parent reply. Expanding a card loads the child's public archive inline; the parent model never sees it.
const DELEGATION_LABELS={queued:'待启动',running:'执行中',stopping:'停止中',returned:'已返回，待核验',failed:'失败',cancelled:'已停止',interrupted:'已中断',needs_input:'需要补充',budget_exhausted:'预算耗尽'};
const DELEGATION_ACTIVE=new Set(['queued','running','stopping']);
const REVIEW_LABELS={accepted:'父已验收',rejected:'父已拒绝',needs_revision:'父要求修改'};
function delegationLabel(row){const base=DELEGATION_LABELS[row.status]||row.status,review=row.review;if(!review||!REVIEW_LABELS[review.verdict])return base;return (row.status==='returned'?'已返回':base)+' · '+REVIEW_LABELS[review.verdict]+(review.current===false?'（结果已变）':'');}
const openDelegations=new Set();
let delegationRefreshSerial=0;
function delegationVersion(row){return [row.child_chat_id||'',row.child_message_id||'',row.status,row.updated_at||'',row.parent_acceptance||'',JSON.stringify(row.attempts||[])].join('|');}
function reconcileDelegationNodes(parent,nodes){
  for(let i=0;i<nodes.length;i++)if(parent.children[i]!==nodes[i])parent.insertBefore(nodes[i],parent.children[i]||null);
  while(parent.children.length>nodes.length)parent.lastElementChild.remove();
}
// The turn owns one agent list, including standalone MW chats and API tasks.
// Only durable parent-message links can put an external chat into this list.
function addLinkedAgents(groups,messageId){
  for(const record of state.chat?.delegations||[]){
    if(record.parent_message_id!==messageId)continue;
    const key='delegation:'+record.id;
    groups.set(key,{key,record,kind:'delegation'});
  }
  for(const record of state.chat?.auxiliary_chats||[]){
    if(record.parent_message_id!==messageId||record.parent_chat_id!==state.chat.id)continue;
    const key='auxiliary:'+record.child_chat_id;
    groups.set(key,{key,record,kind:'auxiliary'});
  }
}
function linkedAgentInfo(data){
  const row=data.record,aux=data.kind==='auxiliary';
  const name=aux?(row.title||row.model||'辅助会话'):(row.task||'委派任务');
  const status=DELEGATION_ACTIVE.has(row.status)?'running':({
    needs_input:'waiting',returned:row.review?.verdict==='accepted'&&row.review.current!==false?'complete':'returned',
    complete:'complete',failed:'error',error:'error',
    budget_exhausted:'error',cancelled:'stopped',interrupted:'stopped'
  })[row.status]||'record';
  const label=aux?(row.status==='created'?'已创建':agentStates[status]):delegationLabel(row);
  const metrics=aux?['辅助会话',row.attempts?.length>1?row.attempts.length+' 稿 · 最新':'',row.model||row.provider,row.archived?'已归档':''].filter(Boolean).join(' · '):
    ['委派任务',row.mode,row.steps!=null?row.steps+' 步':''].filter(Boolean).join(' · ');
  return {name,fullName:name,status,label,metrics,preview:metrics,description:''};
}
function renderDelegations(node,message){
  if(message.role==='assistant')renderAgentGroups(node);
}
async function refreshAuxiliaryChats(chat){
  if(!chat?.id||state.chat!==chat||chat._auxLoading)return;
  const version=state.chatVersion;
  chat._auxLoading=true;
  try{
    const data=await api('/api/auxiliary-chats?'+new URLSearchParams({chat_id:chat.id}));
    if(state.chat!==chat||state.chatVersion!==version)return;
    const rows=data.rows||[],previous=chat.auxiliary_chats||[];
    const ids=new Set([...previous,...rows].map(r=>r.parent_message_id));
    chat.auxiliary_chats=$('messageList')._auxRows=rows;
    for(const id of ids){
      const node=$('messageList')._nodes?.get(id);
      if(node)renderAgentGroups(node);
    }
    if(rows.some(r=>r.status==='running'||r.attempts?.some(a=>a.status==='running')))scheduleAuxiliaryRefresh(chat);
  }catch(error){
    // Older services may not expose these links. Leave the project archive usable.
    if(error.status!==404&&state.chat===chat)console.warn('本轮辅助会话暂时无法读取',error.status||'');
  }finally{chat._auxLoading=false;}
}
function scheduleAuxiliaryRefresh(chat){
  if(!chat||chat._auxTimer)return;
  chat._auxTimer=setTimeout(()=>{delete chat._auxTimer;refreshAuxiliaryChats(chat);},3000);
}
function ensureAuxiliaryChats(chat){
  if(!chat?.id||chat._auxChecked||!chat.messages?.some(m=>m.role==='assistant'))return;
  chat._auxChecked=true;
  refreshAuxiliaryChats(chat);
}
function delegationPanelOpen(){return !$('delegationPanel').hidden;}
function openDelegationPanel(id){
  if(!$('memoryPanel').hidden){closeMemories();if(!$('memoryPanel').hidden)return;}
  $('delegationPanel').hidden=false;document.body.classList.add('delegations-open');renderDelegationPanel();
  const card=id?[...$('delegationPanelList').children].find(n=>n.dataset.delegationId===id):null;
  if(!card)return;
  if(!card.open)card.open=true;
  card.scrollIntoView({block:'nearest'});card.classList.remove('delegation-flash');void card.offsetWidth;card.classList.add('delegation-flash');
  card.querySelector('summary')?.focus({preventScroll:true});
}
function closeDelegationPanel(){$('delegationPanel').hidden=true;document.body.classList.remove('delegations-open');$('openDelegations').classList.remove('active');}
function renderDelegationPanel(){
  const rows=state.chat?.delegations||[],list=$('delegationPanelList'),trigger=$('openDelegations');
  const active=rows.filter(r=>DELEGATION_ACTIVE.has(r.status)).length;
  trigger.hidden=!rows.length;$('delegationCount').textContent=rows.length?String(rows.length):'';trigger.classList.toggle('busy',active>0);
  $('delegationPanelSummary').textContent=rows.length?rows.length+' 个'+(active?' · '+active+' 个进行中':''):'';
  if(!rows.length&&delegationPanelOpen())closeDelegationPanel();
  trigger.classList.toggle('active',delegationPanelOpen());
  const cards=new Map([...list.children].filter(n=>n.dataset.delegationId).map(n=>[n.dataset.delegationId,n]));
  const nodes=[];
  for(const row of rows){
    let card=cards.get(row.id);
    if(!card){
      card=el('details','delegation-card');card.dataset.delegationId=row.id;
      const summary=el('summary','delegation-row');summary.append(el('span','delegation-dot'),el('span','delegation-title'),el('span','delegation-meta'),el('span','delegation-status'));
      card.append(summary,el('div','delegation-body'));card.open=openDelegations.has(row.id);card._restoredOpen=card.open;
      card.addEventListener('toggle',()=>{const restored=card._restoredOpen;card._restoredOpen=false;if(!card.isConnected)return;if(card.open){openDelegations.add(row.id);if(!restored)guarded(()=>loadDelegationBody(card._row,card.querySelector('.delegation-body')));}else openDelegations.delete(row.id);});
    }
    card._row=row;card._chat=state.chat;card.className='delegation-card status-'+row.status;
    card.querySelector('.delegation-title').textContent=row.task||'子任务';
    const meta=[row.mode,row.steps!=null?row.steps+' 步':'',row.scope?.length?'范围 '+row.scope.length+' 项':''].filter(Boolean).join(' · ');
    card.querySelector('.delegation-meta').textContent=meta;card.querySelector('.delegation-meta').hidden=!meta;
    card.querySelector('.delegation-status').textContent=delegationLabel(row);card.querySelector('.delegation-status').title=row.review?.note||'';
    nodes.push(card);
  }
  reconcileDelegationNodes(list,nodes);
  if(delegationPanelOpen())for(const card of nodes)if(card.open)guarded(()=>loadDelegationBody(card._row,card.querySelector('.delegation-body')));
}
async function loadDelegationBody(row,body){
  const version=delegationVersion(row),chat=state.chat,chatVersion=state.chatVersion,card=body.parentElement;
  if(body.dataset.version===version&&(!DELEGATION_ACTIVE.has(row.status)||(body.classList.contains('agent-archive')&&Date.now()-body._lastRead<1500)))return;
  const previous=body._loadRequest;
  if(previous?.version===version&&previous.chat===chat&&previous.chatVersion===chatVersion)return;
  const request={version,chat,chatVersion};body._loadRequest=request;
  if(!row.child_chat_id){body.replaceChildren(el('p','delegation-empty','子任务排队中，还没有开始。'));body.dataset.version=version;body._loadRequest=null;return;}
  if(row.source&&!row.child_message_id){
    renderDelegationArchive(body,row,[]);body.dataset.version=version;body._loadRequest=null;return;
  }
  if(!body.childElementCount)body.append(el('p','delegation-empty','正在读取子任务记录…'));
  const current=()=>body._loadRequest===request&&state.chat===chat&&state.chatVersion===chatVersion&&body.isConnected&&card._chat===chat&&delegationVersion(card._row)===version;
  try{
    const data=await api('/api/chat?'+new URLSearchParams({id:row.child_chat_id}));
    if(!current())return;
    body.dataset.resourceProject=data.chat?.project_id||'';
    body.dataset.resourceChat=row.child_chat_id;
    let messages=data.chat?.messages||[];
    if(row.source){
      // The picker retains only bound pairs, never the whole auxiliary transcript.
      const bound=new Set([row.child_message_id,...(row.attempts||[]).map(d=>d.child_message_id)]);
      const pairs=[];
      for(const [i,message] of messages.entries()){
        if(message.role!=='assistant'||!message.id||!bound.has(message.id))continue;
        if(messages[i-1]?.role==='user')pairs.push(messages[i-1]);
        pairs.push(message);
      }
      messages=pairs;
    }
    renderDelegationArchive(body,card._row,messages);body.dataset.version=version;body._lastRead=Date.now();
  }catch(error){
    if(current()){
      body.replaceChildren(el('p','delegation-empty','暂时无法读取会话。'),button('重试',null,()=>{
        delete body.dataset.version;guarded(()=>loadDelegationBody(card._row,body));
      },'secondary-button'));
      body._lastRead=Date.now();body.dataset.version=version;
    }
  }
  finally{if(body._loadRequest===request)body._loadRequest=null;}
}
function renderDelegationArchive(body,row,messages){
  // Preserve message and tool nodes so a live sibling cannot collapse the evidence being read.
  if(body._childId!==row.child_chat_id){body.replaceChildren();body._childId=row.child_chat_id;}
  const previous=new Map([...body.children].filter(n=>n.dataset.childMessageId).map(n=>[n.dataset.childMessageId,n])),nodes=[];
  if(row.source){
    // One card per auxiliary chat. Only show replies explicitly bound to this parent turn.
    const drafts=row.attempts||[];
    let target=row.child_message_id;
    if(target&&drafts.length>1&&drafts.some(d=>d.child_message_id===target)){
      const picker=body.querySelector(':scope > .aux-draft')||el('select','aux-draft');
      picker.setAttribute('aria-label','查看本轮稿次');
      if(picker._pinned&&drafts.some(d=>d.child_message_id===picker._pinned))target=picker._pinned;
      picker.replaceChildren(...drafts.map((d,i)=>{
        const option=el('option','',['第 '+(i+1)+' 稿',d.model||d.provider,linkedAgentInfo({kind:'auxiliary',record:d}).label].filter(Boolean).join(' · '));
        option.value=d.child_message_id;
        return option;
      }));
      picker.value=target;
      const history=messages;
      picker.onchange=()=>{
        picker._pinned=picker.value===row.child_message_id?'':picker.value;
        renderDelegationArchive(body,row,history);
      };
      nodes.push(picker);
    }
    const index=target?messages.findIndex(m=>m.id===target&&m.role==='assistant'):-1;
    messages=index<0?[]:messages.slice(messages[index-1]?.role==='user'?index-1:index,index+1);
    if(!messages.length)nodes.push(el('p','delegation-empty',target?'本稿回复暂时不可用。':'已创建辅助会话，本轮暂无可显示的回复。'));
  }
  if(row.scope?.length){const scope=body.querySelector(':scope > .delegation-scope')||el('p','delegation-scope');scope.textContent='预计修改：'+row.scope.join('，');nodes.push(scope);}
  if(row.review?.verdict){const review=body.querySelector(':scope > .delegation-review')||el('p','delegation-review');review.textContent='父审阅：'+(REVIEW_LABELS[row.review.verdict]||row.review.verdict)+(row.review.current===false?'（针对旧结果）':'')+(row.review.note?' · '+row.review.note:'')+(row.review.evidence?.length?' · 证据 '+row.review.evidence.map(e=>e.name||e.call_id).join('，'):' · 无验证回执');nodes.push(review);}
  for(const [index,message] of messages.entries()){
    const isTask=message.role==='user';
    const key=String(message.id||message.role+':'+index);
    let item=previous.get(key);
    if(!item||item.classList.contains('task')!==isTask){item=el(isTask?'details':'article','delegation-message '+(isTask?'task':'reply'));item.dataset.childMessageId=key;item.append(el(isTask?'summary':'div','delegation-message-label'),el('div','message-content'));}
    item.querySelector('.delegation-message-label').textContent=isTask?'委派内容':'子代理 · '+(message.model||'')+(message.status==='pending'?' · 进行中':'');
    const contentKey=JSON.stringify([message.content,message.status]);
    if(item._contentKey!==contentKey){const content=item.querySelector('.message-content');renderMarkdown(content,message.content);if(!isTask&&!message.content&&message.status==='pending')content.append(el('p','pending-text','正在工作…'));item._contentKey=contentKey;}
    const toolsKey=JSON.stringify([message.tools,message.process]);
    if(!isTask&&item._toolsKey!==toolsKey){
      renderWorkStream(item,message.tools||[],message.process||[]);
      item._toolsKey=toolsKey;
    }
    nodes.push(item);
  }
  let open=body.querySelector(':scope > .delegation-open');
  if(!open){
    const aux=Boolean(row.source);
    open=button(aux?'在新窗口打开':'单独打开',aux?'window':null,()=>aux?openChatWindow(row.child_chat_id):guarded(()=>loadChat(row.child_chat_id)),'delegation-open');
    open.title='打开这个会话的完整记录';
  }
  body.classList.toggle('single-aux-reply',Boolean(row.source)&&messages.filter(m=>m.role!=='user').length===1);
  nodes.push(open);reconcileDelegationNodes(body,nodes);
}
async function refreshDelegations(chatId){
  if(state.chat?.id!==chatId)return;
  const chat=state.chat,version=state.chatVersion,request=++delegationRefreshSerial;
  const data=await api('/api/delegations?'+new URLSearchParams({chat_id:chatId}));
  if(state.chat!==chat||state.chatVersion!==version||request!==delegationRefreshSerial)return;
  state.chat.delegations=data.delegations||[];
  for(const node of $('messageList').children){const message=(state.chat.messages||[]).find(m=>m.id===node.dataset.messageId);if(message)renderDelegations(node,message);}
  renderDelegationPanel();
}
function delegationsActive(){return (state.chat?.delegations||[]).some(r=>DELEGATION_ACTIVE.has(r.status));}
/* Conversation rail: one tick per user turn on the right edge; click jumps there, the turn in view is highlighted. */
function railPreview(message){const text=String(message?.content||'').replace(/\s+/g,' ').trim();if(!text)return message?.attachments?.length?'（附件）':'（空消息）';return text.length>48?text.slice(0,48)+'…':text;}
function railNode(id){return [...$('messageList').children].find(n=>n.dataset.messageId===id)||null;}
function renderRail(){const rail=$('chatRail');if(!rail)return;const turns=(state.chat?.messages||[]).filter(m=>m.role==='user');const railSig=turns.map(m=>m.id+':'+railPreview(m)).join('|');if(rail._sig===railSig){updateRail();return;}rail._sig=railSig;rail.replaceChildren();hideRailTip();rail.hidden=turns.length<2;if(rail.hidden)return;turns.forEach((message,i)=>{const tick=el('button','rail-tick');tick.type='button';tick.dataset.target=message.id;const label=(i+1)+' · '+railPreview(message);tick.dataset.tip=label;tick.setAttribute('aria-label','跳到第 '+(i+1)+' 轮：'+railPreview(message));tick.append(el('span','rail-mark'));tick.addEventListener('click',()=>jumpToTurn(message.id));tick.addEventListener('mouseenter',()=>showRailTip(tick));tick.addEventListener('focus',()=>showRailTip(tick));tick.addEventListener('mouseleave',hideRailTip);tick.addEventListener('blur',hideRailTip);rail.append(tick);});updateRail();}
function jumpToTurn(id){const node=railNode(id),area=$('messagesScroll');if(!node)return;follow.on=false;follow.until=0;paintJump();area.scrollTop=Math.max(0,area.scrollTop+node.getBoundingClientRect().top-area.getBoundingClientRect().top-14);node.classList.remove('rail-flash');void node.offsetWidth;node.classList.add('rail-flash');}
function updateRail(){const rail=$('chatRail');if(!rail||rail.hidden)return;const area=$('messagesScroll'),edge=area.getBoundingClientRect().top+area.clientHeight/3;let active=null;for(const tick of rail.children){const node=railNode(tick.dataset.target);if(node&&node.getBoundingClientRect().top<=edge)active=tick;}active=active||rail.firstElementChild;for(const tick of rail.children){const on=tick===active;tick.classList.toggle('active',on);if(on)tick.setAttribute('aria-current','true');else tick.removeAttribute('aria-current');}if(active&&rail.scrollHeight>rail.clientHeight){const top=active.offsetTop,bottom=top+active.offsetHeight;if(top<rail.scrollTop)rail.scrollTop=top;else if(bottom>rail.scrollTop+rail.clientHeight)rail.scrollTop=bottom-rail.clientHeight;}}
function showRailTip(tick){const tip=$('chatRailTip');if(!tip)return;tip.textContent=tick.dataset.tip||'';tip.hidden=false;const wrap=tip.parentElement.getBoundingClientRect(),box=tick.getBoundingClientRect();tip.style.top=Math.round(box.top-wrap.top+box.height/2)+'px';}
function hideRailTip(){const tip=$('chatRailTip');if(tip)tip.hidden=true;}
{let railFrame=0;$('messagesScroll').addEventListener('scroll',()=>{if(railFrame)return;railFrame=requestAnimationFrame(()=>{railFrame=0;updateRail();});},{passive:true});}
const {toolStatusText,mergeToolUpdate,cliAgentOwner,runNotes}=MWReceipts;
function renderTools(node,tools){
  MWReceipts.renderTools(node,tools,child=>{
    const id=child.delegation_id;
    if(id&&(state.chat?.delegations||[]).some(row=>row.id===id))openDelegationPanel(id);
    else guarded(()=>loadChat(child.child_chat_id));
  },{renderResource:resource=>resourceReference(resource)});
}
function interactionNote(n){
  const item=el('div','interaction-note '+n.kind);
  if(n.kind==='ask'){
    item.append(el('p','interaction-label',n.permission?'工具权限申请':'模型提问'),el('p','interaction-text',n.question));
    if(n.question_files?.length)appendQuestionFiles(item,n);
    item.append(el('p','interaction-label','你的回答'),n.skipped?el('p','interaction-text muted','已跳过'):n.answer?el('p','interaction-text answer',n.answer):el('p','interaction-text muted',n.status==='error'?'提问失败，没有收到回答':'没有回答'));
  }else{const label=n.status==='queued'?(n.sendNow?'你的补充 · 正在发送':'你的补充 · 等待送达'):n.status==='cancelled'?'你的补充 · 未送达':n.status==='complete'?'你的补充 · 已送达':'你的补充';item.append(el('p','interaction-label',label));if(n.text)item.append(el('p','interaction-text answer',n.text));if(n.files?.length&&typeof attachmentCard==='function'){const row=el('div','attachment-chips followup-attachments');for(const file of n.files)row.append(attachmentCard({...file,status:'ready'}));item.append(row);}if(n.status==='queued'&&!n.sendNow&&runningProvider()?.supports_send_now){const send=button('Send now',null,()=>guarded(()=>sendQueuedInput(n.inputId)),'secondary-button');send.title='立即发送已排队的补充';send.disabled=Boolean(state.runs.get(state.chat?.id)?.waiting);item.append(send);}}
  return item;
}
function mainPart(node,selector){
  return node.querySelector(':scope>'+selector+',:scope>.message-work>.message-work-body>'+selector);
}
function renderProgress(node,tools){
  const notes=runNotes(tools);
  let box=mainPart(node,'.progress-notes');if(!notes.length){box?.remove();return;}
  if(!box){box=el('div','progress-notes');box.setAttribute('aria-label','进度与交互记录');box.setAttribute('aria-live','polite');node.insertBefore(box,node.querySelector(':scope>.message-work')||node.querySelector(':scope>.tool-details')||node.querySelector('.message-content'));}
  const sig=JSON.stringify(notes);if(box._sig===sig)return;box._sig=sig;
  let last=-1;notes.forEach((n,i)=>{if(n.kind==='progress')last=i;});
  box.replaceChildren(...notes.map((n,i)=>{if(n.kind!=='progress')return interactionNote(n);const a=n.args,item=el('div','progress-note'+(i===last?' latest':'')),head=el('p','progress-summary',a.summary.trim());if(Number.isInteger(a.percent))head.append(el('span','progress-percent',' · '+a.percent+'%'));item.append(head);if(typeof a.next==='string'&&a.next.trim())item.append(el('p','progress-next','下一步：'+a.next.trim()));return item;}));
}
// A tool keeps the position at which it started. A filtered segment (empty
// thought, different agent) is still a valid boundary in the original stream.
function workBlocks(tools,segments){
  const blocks=[],buckets=new Map(),items=segments.filter(s=>s?.text?.trim());
  for(const tool of tools){
    const anchor=Number.isSafeInteger(tool.after_segment)?tool.after_segment:0;
    let left=0,right=items.length;
    while(left<right){
      const mid=(left+right)>>1;
      if((items[mid].seq??mid+1)<=anchor)left=mid+1;else right=mid;
    }
    if(!buckets.has(left))buckets.set(left,[]);
    buckets.get(left).push(tool);
  }
  for(let i=0;i<=items.length;i++){
    const boundary=i?(items[i-1].seq??i):0;
    let batch=null,offset=0;
    for(const tool of buckets.get(i)||[]){
      if(['report_progress','user_followup','ask_user'].includes(tool.name)&&runNotes([tool]).length){
        blocks.push({key:'note:'+boundary+':'+offset++,note:tool});batch=null;continue;
      }
      if(tool.name==='ask_user'&&['waiting','running'].includes(tool.status))continue;
      if(!batch){batch={key:'batch:'+boundary+':'+offset++,tools:[]};blocks.push(batch);}
      batch.tools.push(tool);
    }
    if(i<items.length)blocks.push({key:'text:'+(items[i].seq??i+1),segment:items[i]});
  }
  return blocks;
}
function processSegment(s){
  const thought=s.kind==='thought',body=el('div','process-text');
  const item=el(thought?'details':'div','process-segment'+(thought?' process-thought':''));
  item.dataset.seq=String(s.seq);
  if(thought)item.append(el('summary','process-thought-summary',Number.isInteger(s.elapsed_ms)&&s.elapsed_ms>0?'思考了 '+durationText(s.elapsed_ms):'思考过程'));
  renderMarkdown(body,s.text);item.append(body);
  if(!thought){
    const foot=el('div','process-actions');
    if(s.saved===false)item.append(el('span','process-unsaved','未写入历史'));
    const copy=button('','copy',()=>guarded(()=>copyText(s.text)),'process-copy');
    copy.title='复制这段工作过程';copy.setAttribute('aria-label',copy.title);
    foot.append(copy);
    item.append(foot);
  }
  return item;
}
function renderWorkBatch(batch,tools,hasText){
  renderTools(batch,tools);
  const details=batch.firstElementChild,summary=details.firstElementChild;
  if(!batch._images){
    details.classList.add('compact-log');
    summary.firstChild.remove();
    summary.append(el('span','batch-activity'));
    batch._images=el('div');batch.append(batch._images);
  }
  // Old archives kept separate lists without cross-order information.
  const legacy=hasText&&tools.some(t=>!Number.isSafeInteger(t.after_segment));
  const current=tools.findLast(t=>t.status==='running')||tools.at(-1);
  const action=t=>MWReceipts.TOOL_LABELS[t.name]||MWReceipts.toolView(t)?.action||t.name||'工具';
  const label=action(current);
  const preview=MWReceipts.oneLine(MWReceipts.toolPreview(current)||'',100);
  let text=[label,preview&&preview!==label&&preview!=='终端任务'?preview:''].filter(Boolean).join(' · ');
  if(tools.length>1&&current.status!=='running'){
    const counts=new Map();
    for(const t of tools){const name=action(t);counts.set(name,(counts.get(name)||0)+1);}
    text=[...counts].map(([name,n])=>name+(n>1?' × '+n:'')).join('、');
    if(counts.size===1&&tools.length<=3){
      const names=tools.map(t=>MWReceipts.toolPreview(t)).filter(v=>v&&v!=='终端任务'&&v!==label);
      if(names.length===tools.length)text=label+' · '+names.join('、');
    }
  }
  agentText(summary.querySelector('.batch-activity'),text);
  summary.title=(legacy?'旧记录未保留工具与文字的先后顺序，集中列在前面。\n':'')+'工具记录 · '+tools.length+' 条 · '+text;
  summary.setAttribute('aria-label',summary.title+' '+summary.querySelector('.tool-live-count').textContent+' '+summary.querySelector('.tool-failures').textContent);
  renderWorkImages(batch._images,tools);
}
function renderWorkStream(node,tools=[],segments=[]){
  const blocks=workBlocks(tools,segments);
  let box=mainPart(node,'.work-flow');
  if(!blocks.length){box?.remove();return;}
  if(!box){
    box=el('details','work-flow');box.open=true;
    const summary=el('summary');summary.append(document.createTextNode('工作过程'),el('span','process-count'));
    box.append(summary,el('div','process-log'));
    node.insertBefore(box,node.querySelector(':scope>.message-work')||node.querySelector(':scope>.message-content'));
  }
  box.classList.toggle('process-details',Boolean(segments.length));
  agentText(box.querySelector('.process-count'),' · '+segments.length+' 段'+(segments.some(s=>s.saved===false)?' · 部分未保存':''));
  const log=box.lastElementChild,old=log._blocks||new Map(),next=new Map();
  for(const block of blocks){
    let item=old.get(block.key);
    if(block.segment){
      const sig=JSON.stringify(block.segment);
      if(item?._sig!==sig){
        const open=item?.open;
        item=processSegment(block.segment);item._sig=sig;
        if(open)item.open=true;
      }
    }else if(block.note){
      item??=el('div','work-note');renderProgress(item,[block.note]);
    }else{
      item??=el('div','work-batch');renderWorkBatch(item,block.tools,segments.length);
    }
    next.set(block.key,item);
  }
  reconcileDelegationNodes(log,[...next.values()]);log._blocks=next;
}
// Keep the original receipts intact. Bind children to a launch before looking
// at labels, which can repeat (including within the same assistant reply).
function agentLaunch(tool){
  const kind=MWReceipts.toolKind(tool);
  if(kind==='subAgentActivity')return MWReceipts.toolArgs(tool)?.activity==='started';
  if(kind==='collabAgentToolCall')return MWReceipts.toolArgs(tool)?.tool==='spawnAgent';
  return ['Agent','Task','subagent','subagent_fork'].includes(kind)||Boolean(tool.target_agent_id&&!tool.agent_id&&kind!=='delegate_task');
}
function splitAgentWork(tools,segments){
  const main={tools:[],segments:[]},groups=new Map(),launches=new Map(),byId=new Map(),byLabel=new Map();
  const remember=(map,name,key)=>{if(name)map.set(name,map.has(name)&&map.get(name)!==key?null:key);};
  const group=(key,label)=>{
    if(!groups.has(key))groups.set(key,{key,label,tools:[],segments:[]});
    const row=groups.get(key);if(!row.label&&label)row.label=label;
    return row;
  };
  for(const tool of tools){
    if(!tool.call_id||!agentLaunch(tool))continue;
    const label=tool.target_agent_label||MWReceipts.toolArgs(tool)?.agent;
    // Some versions expose both spawnAgent and a started event for the same thread.
    const key=byId.get(tool.target_agent_id)||'call:'+tool.call_id;
    launches.set(tool.call_id,key);remember(byId,tool.target_agent_id,key);remember(byLabel,label,key);
    group(key,label);
  }
  for(const item of [...tools,...segments]){
    if(!item)continue;
    const key=launches.get(item.parent_call_id)||byId.get(item.agent_id);
    if(key){remember(byId,item.agent_id,key);remember(byLabel,item.agent_label,key);}
  }
  function owner(item,label=item.agent_label){
    const key=launches.get(item.parent_call_id)||byId.get(item.agent_id)
      ||(item.agent_id?'agent:'+item.agent_id:byLabel.get(label))
      ||(item.parent_call_id?'parent:'+item.parent_call_id:'legacy:'+label);
    return group(key,label);
  }
  for(const tool of tools){
    const launch=launches.get(tool.call_id);
    const activity=MWReceipts.toolKind(tool)==='subAgentActivity';
    let row=main;
    if(launch)row=groups.get(launch);
    else if(activity&&(MWReceipts.toolArgs(tool)?.activity!=='interacted'||!(tool.agent_id||tool.agent_label||launches.has(tool.parent_call_id)))){
      const label=tool.target_agent_label||MWReceipts.toolArgs(tool)?.agent;
      row=owner({agent_id:tool.target_agent_id||null},label);
    }else if(tool.agent_id||tool.agent_label||launches.has(tool.parent_call_id))row=owner(tool);
    row.tools.push(tool);
  }
  for(const segment of segments){
    if(typeof segment?.text!=='string'||!segment.text.trim())continue;
    // Earlier workers persisted only the visible CLI attribution line.
    const prefix=/^子代理 ([^\r\n]{1,240})\r?\n\r?\n/.exec(segment.text||'');
    const label=segment.agent_label||prefix?.[1];
    if(!label&&!segment.agent_id&&!segment.parent_call_id){main.segments.push(segment);continue;}
    const text=prefix?segment.text.slice(prefix[0].length):segment.text;
    if(text.trim())owner(segment,label).segments.push(prefix?{...segment,text}:segment);
  }
  return {main,groups};
}
const agentView={panel:null,row:null};
const agentStates={waiting:'等你处理',running:'进行中',returned:'已返回',complete:'已完成',error:'失败',stopped:'已中断',record:'有记录'};
function agentInfo(data,index,live){
  const {tools,segments}=data;
  const launch=tools.find(agentLaunch),kind=launch&&MWReceipts.toolKind(launch);
  const input=launch&&MWReceipts.toolView(launch)?.input;
  const task=typeof input?.description==='string'?input.description.trim():'';
  const fullName=String(data.label||input?.name||task||input?.subagent_type||'子代理 '+index);
  const name=fullName.replace(/^\/root\//,'');
  const activity=[],calls=[];
  for(const t of tools){
    if(MWReceipts.toolKind(t)==='subAgentActivity')activity.push(t);
    else if(!['ask_user','user_followup','report_progress'].includes(t.name))calls.push(t);
  }
  const events=activity.map(t=>MWReceipts.toolArgs(t)?.activity);
  const terminal=events.findLast(a=>['completed','failed','interrupted','cancelled'].includes(a));
  const failed=calls.filter(t=>t.status==='error').length;
  const waiting=tools.findLast(t=>t.status==='waiting');
  const active=calls.findLast(t=>t.status==='running');
  // A successful spawn confirms dispatch only. A failed child tool does not
  // establish that the agent failed, and old archives can lack an end event.
  let status='record';
  if(live&&waiting)status='waiting';
  else if(terminal)status=terminal==='completed'?'complete':terminal==='failed'?'error':'stopped';
  else if(launch?.status==='error')status='error';
  else if(['interrupted','cancelled'].includes(launch?.status))status='stopped';
  else if(live&&active)status='running';
  else if(['Agent','Task'].includes(kind)&&launch?.status==='complete'&&!input?.run_in_background)status='complete';
  else if(live&&launch)status='running';
  const latest=segments.findLast(s=>s.kind!=='thought');
  const progress=tools.findLast(t=>t.name==='report_progress');
  const action=active&&MWReceipts.toolView(active);
  const actionText=active&&!agentLaunch(active)&&[action?.action,MWReceipts.toolPreview(active)].filter(v=>v&&v!=='终端任务').join(' · ');
  const description=task!==name?task:'';
  const preview=MWReceipts.oneLine((status==='waiting'&&MWReceipts.toolArgs(waiting)?.question)||
    (status==='running'&&actionText)||latest?.text||(progress&&MWReceipts.toolArgs(progress)?.summary)||description||'',120);
  const metrics=[calls.length&&calls.length+' 次调用',segments.length&&segments.length+' 段过程',failed&&failed+' 次调用失败'].filter(Boolean).join(' · ');
  return {name,fullName,description,status,preview,metrics,calls,activity,failed};
}
function agentText(node,text){if(node.textContent!==text)node.textContent=text;}
function keepAgentPosition(panel){
  if(innerWidth<=1100||!panel.isConnected)return;
  const area=$('messagesScroll'),top=panel.getBoundingClientRect().top;
  if(top<area.getBoundingClientRect().top||top>area.getBoundingClientRect().bottom)return;
  requestAnimationFrame(()=>{
    if(!panel.isConnected)return;
    const delta=panel.getBoundingClientRect().top-top;
    if(Math.abs(delta)>1)area.scrollBy({top:delta,behavior:'instant'});
  });
}
function closeAgentInspector(restore=true){
  const {panel,row}=agentView;
  if(!panel)return;
  if(restore)keepAgentPosition(panel);
  row.setAttribute('aria-pressed','false');
  row._scroll=$('agentScroll').scrollTop;
  $('agentInspector').hidden=true;
  $('agentScroll').replaceChildren();$('agentPicker').replaceChildren();
  agentView.panel=agentView.row=null;
  if(restore&&panel.isConnected)(panel.open&&!row.hidden?row:panel.firstChild).focus({preventScroll:true});
}
function openAgentInspector(panel,row){
  if(!$('memoryPanel').hidden){closeMemories();if(!$('memoryPanel').hidden)return;}
  if(agentView.row===row){closeAgentInspector();return;}
  const opened=Boolean(agentView.panel);
  if(opened){
    agentView.row.setAttribute('aria-pressed','false');
    agentView.row._scroll=$('agentScroll').scrollTop;
  }
  follow.on=false;follow.until=0;paintJump();
  if(!opened)keepAgentPosition(panel);
  agentView.panel=panel;agentView.row=row;row.setAttribute('aria-pressed','true');
  limitAgentRows(panel);
  $('agentInspector').hidden=false;paintAgentInspector();
  if(!opened)$('agentPicker').focus({preventScroll:true});
}
function paintAgentInspector(){
  const {panel,row}=agentView;
  if(!row)return;
  const info=row._info,{tools,segments}=row._data;
  const picker=$('agentPicker'),scroll=$('agentScroll');
  // Maintain the native keyboard picker and the user's position inside each
  // inspector. Unvisited agents never instantiate a tool or markdown view.
  const choices=[...panel._rows.values()];
  const signature=JSON.stringify(choices.map(r=>[r._data.key,r._info.name]));
  if(picker._signature!==signature||!picker.options.length){
    picker._signature=signature;
    picker.replaceChildren(...choices.map(r=>new Option(r._info.name,r._data.key)));
  }
  picker.value=row._data.key;picker.title=info.fullName;
  const overview=$('agentOverview');overview.dataset.state=info.status;
  agentText(overview.querySelector('.agent-status'),info.label||agentStates[info.status]);
  agentText(overview.querySelector('.agent-metrics'),info.metrics);
  $('agentReturn').hidden=info.status!=='waiting'||Boolean(row._data.record);
  if(row._data.record){
    const pane=row._pane??=el('div','agent-pane');
    if(!pane.firstChild)pane.append(el('div','agent-archive'));
    pane._row=row._data.record;pane._chat=state.chat;
    if(scroll.firstChild!==pane){scroll.replaceChildren(pane);scroll.scrollTop=row._scroll||0;}
    if(!selectionIn(pane))guarded(()=>loadDelegationBody(pane._row,pane.firstChild));
    return;
  }
  if(!row._pane){
    const pane=row._pane=el('div','agent-pane');
    pane.append(el('p','agent-task'),el('div','agent-public'),el('div','agent-events'));
  }
  const pane=row._pane,changing=scroll.firstChild!==pane;
  if(!changing&&selectionIn(pane))return;
  agentText(pane.querySelector('.agent-task'),info.description);
  const notes=pane.querySelector('.agent-public');
  // The selected agent already supplies the ownership context. Keep the
  // original receipts unchanged and remove the redundant nesting in this view.
  const actions=tools.filter(t=>MWReceipts.toolKind(t)!=='subAgentActivity');
  renderWorkStream(notes,actions.map(t=>({...t,agent_id:null,agent_label:null,parent_call_id:null,target_agent_id:null,target_agent_label:null})),segments);
  const events=pane.querySelector('.agent-events');
  if(info.activity.length){
    let log=events.firstChild;
    if(!log){
      log=el('details');log.append(el('summary'),el('div','agent-event-list'));events.append(log);
      log.addEventListener('toggle',()=>{if(log.open)paintAgentEvents(log,row._info.activity);});
    }
    agentText(log.firstChild,'协作记录 · '+info.activity.length);
    if(log.open)paintAgentEvents(log,info.activity);
  }else events.replaceChildren();
  if(changing){scroll.replaceChildren(pane);scroll.scrollTop=row._scroll||0;}
}
function paintAgentEvents(log,activity){
  const labels={started:'启动',completed:'完成',interacted:'交互',interrupted:'中断',failed:'失败',cancelled:'取消'};
  const list=log.lastChild;
  const entries=list._entries||new Map(),next=new Map();
  const items=activity.map((t,i)=>{
    const args=MWReceipts.toolArgs(t),kind=args?.activity;
    const key=MWReceipts.toolKey(t,i),item=entries.get(key)||el('details');
    if(!item.firstChild){
      item.append(el('summary'));
      item.addEventListener('toggle',()=>{if(item.open&&!item.querySelector('pre'))item.append(el('pre','',MWReceipts.toolText(item._receipt)));});
    }
    item._receipt=t;
    agentText(item.firstChild,[labels[kind]||kind||'活动',args?.agent].filter(Boolean).join(' · '));
    if(item.children.length>1)agentText(item.lastChild,MWReceipts.toolText(t));
    next.set(key,item);
    return item;
  });
  list._entries=next;reconcileDelegationNodes(list,items);
}
$('closeAgentInspector').addEventListener('click',()=>closeAgentInspector());
$('agentPicker').addEventListener('change',event=>{
  const row=agentView.panel?._rows.get(event.target.value);
  if(row&&row!==agentView.row)openAgentInspector(agentView.panel,row);
});
$('agentReturn').addEventListener('click',()=>{
  const ask=agentView.panel?.closest('.message')?.querySelector('.ask-card');
  closeAgentInspector(false);
  ask?.scrollIntoView({block:'center'});(ask?.querySelector('button')||$('promptInput')).focus({preventScroll:true});
});
document.addEventListener('keydown',event=>{
  if(event.key==='Escape'&&agentView.panel&&!event.defaultPrevented&&!document.querySelector('dialog[open],.mw-menu:not([hidden])')){
    event.preventDefault();closeAgentInspector();
  }
});
function limitAgentRows(panel){
  const rows=[...panel._rows.values()],more=panel.lastElementChild;
  // A fifth member takes about the same space as a button hiding just that row.
  const limit=rows.length===5?5:4;
  const visible=new Set(rows.filter(r=>r===agentView.row||r._info.status==='waiting'||r.contains(document.activeElement)));
  for(const r of rows.filter(r=>r._info.status==='running').concat(rows)){
    if(visible.size>=limit)break;
    visible.add(r);
  }
  for(const row of rows)row.hidden=!panel._all&&!visible.has(row);
  more.hidden=visible.size===rows.length;
  more.textContent=panel._all?'收起列表':'另有 '+(rows.length-visible.size)+' 个子代理';
  more.setAttribute('aria-expanded',String(Boolean(panel._all)));
}
function renderActivityParts(node,tools=[],segments=[],live){
  const {main,groups}=splitAgentWork(tools||[],segments||[]);
  node._mainTools=main.tools;
  renderWorkStream(node,main.tools,main.segments);
  node._cliAgents=groups;node._liveAgents=live;
  renderAgentGroups(node);
}
function renderAgentGroups(node){
  const groups=new Map(node._cliAgents),live=node._liveAgents;
  addLinkedAgents(groups,node.dataset.messageId);
  let panel=node.querySelector(':scope>.agent-groups');
  if(!groups.size){
    if(panel&&agentView.panel===panel)closeAgentInspector(false);
    panel?.remove();return;
  }
  if(!panel){
    panel=el('details','agent-groups');panel._rows=new Map();
    const heading=el('summary','agent-heading');
    heading.append(icon('share'),el('strong','','子代理'),el('span','agent-total'),el('span','agent-tally'),icon('chevron'));
    const more=button('',null,()=>{panel._all=!panel._all;follow.on=false;paintJump();limitAgentRows(panel);},'agent-more');
    panel.append(heading,more);
    panel.open=Boolean(live);
    heading.addEventListener('click',()=>{panel._chosen=true;});
    node.insertBefore(panel,node.querySelector('.message-content'));
  }
  if(!panel._chosen&&panel!==agentView.panel)panel.open=Boolean(live)||[...groups.values()].some(g=>DELEGATION_ACTIVE.has(g.record?.status));
  for(const [key,row] of panel._rows)if(!groups.has(key)){
    if(agentView.row===row)closeAgentInspector(false);
    row.remove();panel._rows.delete(key);
  }
  const counts={};let n=0;
  for(const [key,data] of groups){
    let row=panel._rows.get(key);
    if(!row){
      row=button('',null,()=>openAgentInspector(panel,row),'agent-row');
      row.setAttribute('aria-controls','agentInspector');row.setAttribute('aria-pressed','false');
      row.append(el('span','agent-mark'),el('span','agent-name'),el('span','agent-preview'),el('span','agent-status'),icon('chevron'));
      panel.insertBefore(row,panel.lastChild);panel._rows.set(key,row);
    }
    row._data=data;
    n++;
    const info=row._info=data.record?linkedAgentInfo(data):agentInfo(data,n,live);
    row.dataset.kind=data.kind||'native';
    counts[info.status]=(counts[info.status]||0)+1;
    row.dataset.state=info.status;
    agentText(row.querySelector('.agent-name'),info.name);
    agentText(row.querySelector('.agent-preview'),info.preview||info.metrics);
    agentText(row.querySelector('.agent-status'),info.label||agentStates[info.status]);
    row.title=[info.fullName,info.description,info.preview,info.metrics].filter(Boolean).join('\n');
    row.setAttribute('aria-label',[info.name,info.label||agentStates[info.status],info.preview,info.metrics!==info.preview?info.metrics:'','查看详情'].filter(Boolean).join('，'));
  }
  const tally=['waiting','running','returned','error','stopped','complete'].filter(s=>counts[s]).map(s=>counts[s]+' 个'+agentStates[s]);
  agentText(panel.querySelector('.agent-total'),String(n));
  agentText(panel.querySelector('.agent-tally'),tally.join(' · '));
  limitAgentRows(panel);
  if(agentView.panel===panel)paintAgentInspector();
}
function renderMessageWork(node,message,run){
  if(message.role!=='assistant')return;
  const pending=message.status==='pending';
  const live=pending&&run?.chatId===state.chat?.id?run:null;
  const parts=['.work-flow','.message-meta'].map(selector=>mainPart(node,selector)).filter(Boolean);
  let work=node.querySelector(':scope>.message-work');
  if(!pending&&!parts.length){work?.remove();node.querySelector(':scope>.message-resources')?.remove();return;}
  if(!work){
    work=el('details','message-work');
    // Live work is shown open, like the CLI apps; it folds once the reply is done unless the user chose otherwise.
    work.open=pending;
    const summary=el('summary','message-work-summary');
    const mark=el('span','message-work-icon');mark.setAttribute('aria-hidden','true');
    summary.append(mark,el('span','message-work-heading'),el('span','message-work-count'),el('span','message-work-latest'));
    work.append(summary,el('div','message-work-body'));
    node.insertBefore(work,node.querySelector(':scope>.agent-groups')||node.querySelector('.message-content'));
    summary.addEventListener('click',()=>{work._userToggled=true;});
  }
  const body=work.querySelector('.message-work-body');
  let cursor=body.firstChild;
  for(const part of parts){if(part!==cursor)body.insertBefore(part,cursor);else cursor=cursor.nextSibling;}
  const status=pending?(live?.waiting?'waiting':'running'):message.status||'complete';
  work.dataset.state=status;node.dataset.status=message.status||'complete';
  const tools=node._mainTools||live?.tools||message.tools||state.receipts.get(message.id)||[];
  const calls=tools.filter(tool=>!['report_progress','user_followup','ask_user','cli_plan'].includes(tool.name));
  const counts=[];
  if(pending){const plan=workPlanProgress(tools);if(plan)counts.push(plan);}
  const failed=calls.filter(tool=>tool.status==='error').length;
  if(failed)counts.push(failed+' 次失败');
  const activity=live?.activity||message.activity;
  const elapsed=Object.values(activity?.elapsed_ms||{}).reduce((total,value)=>total+(usageCount(value)||0),0);
  // Live runs count wall time from the reply's start and tick every second; saved replies keep the recorded step time.
  const start=pending?workStartTime(message,live):0;
  if(start)work.dataset.liveStart=String(start);else delete work.dataset.liveStart;
  // CLI runs keep no step timing; a finished reply then shows its own start-to-finish time.
  const wall=!start&&!elapsed&&!pending?Date.parse(message.updated_at||'')-Date.parse(message.created_at||''):0;
  work._counts=counts;work._time=start?'':durationText(elapsed||(Number.isFinite(wall)&&wall>0?wall:0));
  paintWorkCount(work);
  if(start&&!workClock)workClock=setInterval(tickWorkClock,1000);
  const active=calls.findLast(tool=>tool.status==='running');
  const action=active?MWReceipts.toolView(active)?.action:'';
  const answering=Boolean(live?.output||live?.draft);
  const thinking=Boolean(live?.thinking&&!action&&!answering);
  const questionVisible=live?.waiting&&node.querySelector(':scope>.ask-card');
  const heading=questionVisible?'工作过程':pending?(live?.waiting?(live.waiting.permission?'等你审批':'等你回答'):action?'正在'+action:answering?'正在回复':thinking?'正在思考':live?.lastError?'正在重新连接':'正在处理')
    :status==='error'?'未完成':status==='cancelled'?'已停止':work._time?'已处理':'处理过程';
  const title=work.querySelector('.message-work-heading');
  if(title.textContent!==heading){title.textContent=heading;title.title=heading;}
  work.querySelector('.message-work-icon').textContent=status==='complete'?'✓':status==='error'?'!':'';
  deduplicateMessageDisplay(node);
  const process=[...body.querySelectorAll(':scope>.process-details .process-segment:not(.process-thought)')].filter(item=>!item.hidden);
  const notes=[...body.querySelectorAll('.progress-notes .progress-note')].filter(item=>!item.hidden);
  const latest=(thinking&&live.thinking.preview)||process.at(-1)?.querySelector('.process-text')?.textContent||notes.at(-1)?.querySelector('.progress-summary')?.textContent||'';
  const preview=work.querySelector('.message-work-latest');
  // Once the answer itself is streaming, the last progress line is stale; the answer speaks for itself.
  preview.textContent=pending&&!answering&&!questionVisible?latest.replace(/\s+/g,' ').trim():'';
  const content=node.querySelector('.message-content');
  if(pending&&!live?.output&&!live?.draft&&content.querySelector('.pending-text'))content.replaceChildren();
  // Order while running: activity → referenced resources → waiting question → answer, so the question sits next to the composer.
  const ask=node.querySelector(':scope>.ask-card');
  if(ask&&ask.nextElementSibling!==content)node.insertBefore(ask,content);
  renderMessageResources(node,tools,pending);
}
function durationText(ms,live=false){
  if(!(ms>0))return '';
  const seconds=ms/1000;
  if(seconds<10&&!live)return seconds.toFixed(1)+' 秒';
  const s=Math.floor(seconds);if(s<60)return s+' 秒';
  const m=Math.floor(s/60);if(m<60)return m+' 分 '+(s%60)+' 秒';
  return Math.floor(m/60)+' 小时 '+(m%60)+' 分';
}
function workStartTime(message,live){
  const created=Date.parse(message.created_at||'');
  if(Number.isFinite(created)&&created<=Date.now()+5000)return created;
  if(live&&!live.startedAt)live.startedAt=Date.now();
  return live?.startedAt||0;
}
function workPlanProgress(tools){
  for(let i=tools.length-1;i>=0;i--){
    const tool=tools[i];if(!/todo|plan/i.test(String(tool.name||'')+' '+String(MWReceipts.toolKind(tool)||'')))continue;
    const view=MWReceipts.toolView(tool);if(!['TodoWrite','todo_write'].includes(view?.kind))continue;
    const todos=Array.isArray(view.input?.todos)?view.input.todos:[];
    return todos.length?'计划 '+todos.filter(item=>item?.status==='completed').length+'/'+todos.length:'';
  }
  return '';
}
let workClock=0;
function paintWorkCount(work){
  const start=Number(work.dataset.liveStart||0);
  const text=[...(work._counts||[]),start?durationText(Date.now()-start,true):work._time].filter(Boolean).join(' · ');
  const count=work.querySelector('.message-work-count');if(count.textContent!==text)count.textContent=text;
}
function tickWorkClock(){
  const live=[...document.querySelectorAll('.message-work[data-live-start]')];
  if(!live.length){clearInterval(workClock);workClock=0;return;}
  for(const work of live)if(!selectionIn(work))paintWorkCount(work);
}
function deduplicateMessageDisplay(node){
  const normal=text=>String(text||'').replace(/\s+/g,' ').trim();
  const final=normal(node.querySelector('.message-content')?.textContent);
  const seen=new Set(final?[final]:[]);
  for(const block of node.querySelectorAll('.message-content p,.message-content li')){
    const text=normal(block.textContent);if(text)seen.add(text);
  }
  const process=mainPart(node,'.work-flow');
  for(const item of process?.querySelectorAll('.process-segment:not(.process-thought)')||[]){
    const text=normal(item.querySelector('.process-text')?.textContent);
    item.hidden=Boolean(text&&seen.has(text));
    if(text)seen.add(text);
    for(const paragraph of item.querySelectorAll('.process-text p')){
      const paragraphText=normal(paragraph.textContent);if(paragraphText)seen.add(paragraphText);
    }
  }
  for(const item of process?.querySelectorAll('.progress-note')||[]){
    const text=normal(item.querySelector('.progress-summary')?.firstChild?.textContent);
    item.hidden=Boolean(text&&seen.has(text));
    if(text)seen.add(text);
  }
  for(const note of process?.querySelectorAll('.work-note')||[])note.hidden=!note.querySelector('.progress-notes>:not([hidden])');
  if(process)process.hidden=!process.querySelector('.process-log>:not([hidden])');
}
function messageResourceKey(resource){
  const target=MWReceipts.resourceTarget(resource.url||resource.path,resource.kind);
  if(!target)return '';
  if(resource.kind==='url')return target.key;
  let path=target.key;
  if(!/^(?:[A-Za-z]:|[\\/])/.test(path)){
    const project=state.allProjects?.find(project=>project.id===state.chat?.project_id)||state.project;
    const base=resource.cwd||project?.path||'';
    path=base.replace(/\\/g,'/').replace(/\/$/,'')+'/'+path.replace(/^\.\//,'');
  }
  return /^[A-Za-z]:/.test(path)?path.toLowerCase():path;
}
function renderMessageResources(node,tools,pending){
  const found=new Map();
  for(const tool of tools){
    for(const resource of MWReceipts.toolResources(tool)){
      const key=messageResourceKey(resource);if(!key)continue;
      const previous=found.get(key);
      const changed=['change','create'].includes(resource.action);
      if(!previous||changed||!['change','create'].includes(previous.action))found.set(key,resource);
    }
  }
  const linked=new Set([...node.querySelectorAll('.message-content [data-path],.message-content a.web-link')].map(element=>{
    const path=element.dataset.path;return messageResourceKey(path?{kind:'file',path}:{kind:'url',url:element.href});
  }));
  const resources=[...found].filter(([key,resource])=>resource.kind!=='image'&&!linked.has(key)).map(([,resource])=>resource);
  let shelf=node.querySelector(':scope>.message-resources');
  if(!resources.length){shelf?.remove();return;}
  if(!shelf){shelf=el('div','message-resources');shelf.setAttribute('aria-label','本次涉及的文件与来源');}
  const signature=JSON.stringify(resources);
  if(shelf._sig!==signature){
    const focused=shelf.contains(document.activeElement)?document.activeElement:null;
    const previous=shelf._items||new Map(),next=new Map();
    const reference=resource=>{
      const key=messageResourceKey(resource),node=previous.get(key)||resourceReference(resource);
      next.set(key,node);return node;
    };
    shelf._sig=signature;
    const rows=[];
    const groups=new Map();
    for(const resource of resources){
      const running=['change','create'].includes(resource.action)?'正在修改':resource.action==='search'?'正在搜索':'正在查看';
      const label=resource.status==='error'?'未完成':['cancelled','interrupted'].includes(resource.status)?'已停止':resource.status==='running'?running:
        resource.status!=='complete'?'涉及':['change','create'].includes(resource.action)?'改动':resource.kind==='url'?'来源':'文件';
      if(!groups.has(label))groups.set(label,[]);groups.get(label).push(resource);
    }
    for(const [label,items]of groups){
      const row=el('div','message-resource-row');row.append(el('span','message-resource-label',label));
      const list=el('div','message-resource-items');
      const visible=shelf._expanded?items:items.slice(0,6);for(const resource of visible)list.append(reference(resource));
      if(!shelf._expanded&&items.length>6){
        const more=button('还有 '+(items.length-6)+' 项',null,()=>{
          shelf._expanded=true;more.remove();for(const resource of items.slice(6))list.append(reference(resource));
        },'resource-more');list.append(more);
      }
      row.append(list);rows.push(row);
    }
    shelf.replaceChildren(...rows);shelf._items=next;
    if(focused&&shelf.contains(focused))focused.focus({preventScroll:true});
  }
  const anchor=pending?(node.querySelector(':scope>.ask-card')||node.querySelector('.message-content')):(node.querySelector(':scope>.message-status')||node.querySelector('.message-actions'));
  if(shelf.parentElement!==node||shelf.nextElementSibling!==anchor)node.insertBefore(shelf,anchor||null);
}
const follow={on:true,until:0,touched:0};
function scrollBottom(force=false){const area=$('messagesScroll');if(force)follow.on=true;if(!follow.on){paintJump();return;}requestAnimationFrame(()=>{follow.until=performance.now()+150;area.scrollTop=area.scrollHeight;paintJump();});}
function paintJump(){const area=$('messagesScroll');let b=$('jumpLatest');if(!b){b=button('↓ 最新',null,()=>scrollBottom(true),'jump-latest');b.id='jumpLatest';b.title='回到最新内容，并继续跟随输出';b.hidden=true;area.parentElement.append(b);}
  const away=area.scrollHeight-area.scrollTop-area.clientHeight>48;b.hidden=follow.on||!away;b.classList.toggle('live',state.runs.has(state.chat?.id));}
function paintRun(run){
  if(state.chat?.id!==run.chatId)return;
  globalThis.MWPets?.sync();
  const messages=state.chat.messages||[];
  const pending=[...messages].reverse().find(m=>m.role==='assistant'&&m.status==='pending');
  if(!pending)return;
  run.messageId=pending.id;
  const node=[...$('messageList').children].find(n=>n.dataset.messageId===pending.id);
  if(!node)return;
  // Do not disturb selected progress text. A question may be the last event
  // until the user answers, so keep the separate card and controls current.
  run.paintDeferred=selectionIn(node);
  if(run.paintDeferred){
    renderAsk(node,run);syncSteer();
    $('runStatusText').textContent=requestStatusText(run);
    return;
  }
  const content=node.querySelector('.message-content');
  const shown=run.output+(run.draft?(run.output?'\n\n':'')+run.draft:'');
  if(shown){
    if(content._src!==shown){content._src=shown;renderMarkdown(content,shown);}
  }else if((run.process?.length||content._src)&&content._src!==''){
    content._src='';content.replaceChildren();
  }
  if(run.tools.length)state.receipts.set(pending.id,run.tools);else state.receipts.delete(pending.id);
  renderActivityParts(node,run.tools,run.process,true);renderAsk(node,run);
  if(run.usage||run.context)renderUsage(node,run.usage,run.context);
  renderRequests(node,run.requests);renderActivity(node,run.activity);renderMessageWork(node,pending,run);
  syncSteer();$('runStatusText').textContent=requestStatusText(run);scrollBottom();
}

function updateComposer(){globalThis.MWPets?.sync();const run=state.runs.get(state.chat?.id),running=Boolean(run&&run.status==='running'),draft=composerDraft(),busy=running||draft.sending||Boolean(globalThis.MWTeam?.selectionBusy?.());const route=globalThis.MWTeam?.requestRoute?.()||{provider:state.provider,model:state.model},p=state.providers.find(item=>item.id===route.provider);$('sendMessage').hidden=running;$('stopRun').hidden=!running;$('runStatus').classList.toggle('waiting',Boolean(running&&run.waiting));$('runStatus').hidden=!running;$('sendMessage').disabled=draft.sending||Boolean(globalThis.MWTeam?.selectionBusy?.())||Boolean(draftAttachmentIssue(draft))||!state.connected||!(globalThis.MWTeam?.requestRoute?.().provider||state.provider)||!String(globalThis.MWTeam?.requestRoute?.().model||state.model||'').trim()||(!globalThis.MWTeam?.selection?.()&&(!p?.configured||!modelCanUse(currentModel(),composerMode())))||(!$('promptInput').value.trim()&&!state.files.length&&!draft.attachments.length);renderDraftAttachments();$('providerSelect').disabled=busy;$('modelInput').disabled=busy;$('modeSelect').disabled=busy;$('effortSelect').disabled=busy;$('refreshModels').disabled=busy;$('modelPickerTrigger').disabled=busy;globalThis.MWTeam?.renderAssist?.(busy);$('openMemories').disabled=!state.project;$('contextHint').disabled=!state.project;if(!p?.configured&&state.providers.length)$('promptInput').placeholder='请先在「设置 → 模型与来源」中连接此来源…';else $('promptInput').placeholder=state.project?'输入消息…':'先创建一个项目，然后开始对话…';if(running){$('runStatusText').textContent=run.statusText||'正在生成…';$('promptInput').placeholder=!cliSupportsInput(p)?'CLI 运行中暂不接收补充；可先写好下一条消息…':run.waiting?'输入你的回答…':runInputHint(p);}syncSteer();if(state.chat?.origin==='delegation'){$('sendMessage').disabled=true;$('steerRun').disabled=true;$('promptInput').disabled=true;$('promptInput').placeholder='子任务记录；请回父对话继续。';}else $('promptInput').disabled=false;}
function resizePrompt(){const input=$('promptInput');input.style.height='auto';input.style.height=Math.min(input.scrollHeight,210)+'px';saveComposerDraft();updateComposer();}
const EFFORT_LABELS={'':'默认',none:'关闭',minimal:'最低',low:'低',medium:'中',high:'高',xhigh:'超高',max:'极限',ultra:'Ultra'};
function effortKey(provider,model){return provider+'\n'+String(model||'').trim();}
async function refreshEffort(){if(globalThis.MWTeam?.selection?.()){renderEffort();return;}const provider=state.provider,model=String(state.model||'').trim(),key=effortKey(provider,model);if(!selectedProvider()?.configured||!model){state.effortCap=null;renderEffort();return;}state.effortCache=state.effortCache||new Map();if(state.effortCache.has(key)){state.effortCap=state.effortCache.get(key);renderEffort();return;}
  // Re-reading the same source/model (e.g. after a run) keeps the current control until the answer arrives; only a new selection clears it.
  const same=Boolean(state.effortCap)&&effortKey(state.effortCap.provider,state.effortCap.model)===key;if(!same){state.effortCap=null;renderEffort();}
  try{const cap=await api('/api/effort?'+new URLSearchParams({provider,model}));state.effortCache.set(key,cap);if(effortKey(state.provider,state.model)===key){state.effortCap=cap;renderEffort();}}catch{if(effortKey(state.provider,state.model)===key&&!same){state.effortCap=null;renderEffort();}}}
function effortField(){
  if(globalThis.MWTeam?.selection?.())return {};
  // A restored explicit choice must also reach the server when capability
  // discovery is slow. Unsupported levels are rejected by the send endpoint.
  const chosen=state.chat?state.chat.effort:state.effortDraft;
  if(chosen)return {effort:chosen};
  return state.effortCap&&effortKey(state.effortCap.provider,state.effortCap.model)===effortKey(state.provider,state.model)&&state.effortCap.mode==='level'?{effort:currentEffort()}:{};}
function currentEffort(){const cap=state.effortCap;if(!cap||cap.mode!=='level')return '';const value=state.chat?(state.chat.effort||''):(state.effortDraft||'');return cap.options.some(o=>o.value===value)?value:'';}
function renderEffort(){
  renderEffortOptions();
  const value=unavailableDraftEffort(composerDraft()),select=$('effortSelect');
  if(!value||!select)return;
  if(!select.options.length)select.append(new Option('推理 · 来源默认',''));
  const stale=new Option('推理 · '+(EFFORT_LABELS[value]||value)+'（不可用）',value);
  stale.disabled=true;select.append(stale);select.value=value;select._sig=null;
  select.title=$('effortWrap').title='重新选择推理强度';
  $('effortWrap').hidden=false;updateComposer();
}
function renderEffortOptions(){const wrap=$('effortWrap'),select=$('effortSelect');if(!wrap||!select)return;if(globalThis.MWTeam?.selection?.()){globalThis.MWTeam.renderTeamEffort(wrap,select);return;}select.setAttribute('aria-label','推理强度');const cap=state.effortCap;if(!cap||cap.mode==='none'||!cap.options?.length){wrap.hidden=true;if(select._sig!==''){select._sig='';select.replaceChildren();}return;}const options=[];if(cap.mode==='level'){const o=el('option','', '推理 · 默认'+(cap.default_label?'（'+cap.default_label+'）':''));o.value='';options.push(o);}for(const item of cap.options){const o=el('option','', '推理 · '+(EFFORT_LABELS[item.value]||item.value)+(item.status==='declared'?' · CLI 声明':item.status==='unverified'?' · 未实测':item.status==='doubtful'?' · 可能无效':''));o.value=item.value;if(item.model)o.dataset.model=item.model;options.push(o);}const optionSig=options.map(o=>o.value+''+o.textContent+''+(o.dataset.model||'')).join('');if(select._sig!==optionSig){select._sig=optionSig;const current=[...select.options];if(current.length===options.length&&current.every((o,i)=>o.value===options[i].value&&(o.dataset.model||'')===(options[i].dataset.model||'')))current.forEach((o,i)=>{if(o.textContent!==options[i].textContent)o.textContent=options[i].textContent;});else select.replaceChildren(...options);}const wanted=cap.mode==='variant'?cap.current:currentEffort();if(select.value!==wanted)select.value=wanted;const tip=(cap.executor_label?cap.executor_label+'：':'')+(cap.note||'');wrap.title=tip;select.title=tip;wrap.hidden=false;wrap.classList.toggle('is-set',cap.mode==='level'&&Boolean(select.value));}
async function changeEffort(){if(globalThis.MWTeam?.selection?.())return globalThis.MWTeam.changeTeamEffort();const select=$('effortSelect'),cap=state.effortCap;if(!cap)return;if(cap.mode==='variant'){const target=select.selectedOptions[0]?.dataset.model;if(target&&target!==state.model){try{await changeModel(state.provider,target);}finally{renderEffort();}}return;}const value=select.value;if(state.chat){const chat=state.chat,previous=chat.effort||'';chat.effort=value;renderEffort();try{const data=await mutateChat({id:chat.id,effort:value});if(data?.chat&&state.chat?.id===data.chat.id)state.chat.effort=data.chat.effort||'';}catch(error){chat.effort=previous;renderEffort();throw error;}}else state.effortDraft=value;
  renderEffort();if(cap===state.effortCap)draftSettingsChanged();}
function renderMode(){const mode=composerMode();const notes={team:'项目托管',chat:'纯聊天',read:'只读项目',full:'完全访问',elevated:'完全访问 + 扩展权限'};$('modeHint').textContent=notes[mode]||notes.full;$('modeSelect').parentElement.title=notes[mode]||notes.full;$('modeHint').closest('.composer-caption')?.classList.toggle('show-mode-hint',mode==='chat');{const glyph={team:'share',chat:'chat',read:'folder',full:'terminal',elevated:'terminal'}[mode]||'terminal',modeIcon=$('modeIcon');if(modeIcon._glyph!==glyph){modeIcon._glyph=glyph;modeIcon.replaceChildren(icon(glyph));}}$('modeSelect').parentElement.classList.toggle('has-tools',mode!=='chat');updateComposer();}

async function sendMessage(options={}){
  if(globalThis.MWTeam?.selectionBusy?.())return;
  const d=saveComposerDraft(),key=currentComposerKey();if(d.sending)return;
  const text=d.text.trim(),editId=d.editId,files=[...d.files],attachments=[...d.attachments];if(!text&&!files.length&&!attachments.length)return;
  if(!options.skipCliCommand&&isMwMemoryCommand(text))return executeCliCommand(text,{fromComposer:true});
  if(!options.skipCliCommand&&composerMode()!=='team'&&sourceKind(selectedProvider())!=='api'&&parseCliCommand(text)&&!files.length&&!attachments.length)return executeCliCommand(text,{fromComposer:true});
  if(state.runs.has(state.chat?.id))return;
  if(!state.project){openProjectDialog();return;}if(!globalThis.MWTeam?.selection?.()&&!selectedProvider()?.configured)throw new Error('请先连接所选模型来源。');const issue=draftAttachmentIssue(d);if(issue)throw new Error(issue);if(!globalThis.MWTeam?.selection?.()&&!modelCanUse(currentModel(),composerMode()))throw new Error('此模型不支持当前模式。');
  const route=globalThis.MWTeam?.requestRoute?.()||{provider:state.provider,model:state.model};const projectId=state.project.id,provider=route.provider,model=route.model,mode=composerMode(),effort=effortField(),teamConfig=globalThis.MWTeam?.sendField?.()||{};let chat=state.chat;d.sending=true;updateComposer();
  try{
    if(!chat){const created=await api('/api/chats',{project_id:projectId,provider,model});chat=created.chat;await globalThis.MWOrganization?.chatCreated(chat);}
    const outgoing=[options.commandPrompt||text,...(files.length?['\n本机文件路径：',...files.map(f=>'- '+f)]:[])].filter(Boolean).join('\n');
    const data=await api('/api/send',{chat_id:chat.id,expected_project_id:projectId,provider,model,text:outgoing,mode,...effort,...teamConfig,attachment_ids:attachments.map(a=>a.id),...(options.cliCommand?{cli_command:options.cliCommand}:{})});
    globalThis.MWTeam?.sent?.(teamConfig,key===projectId+'|new'?projectId:null);
    recordModelSubmission(provider,model,data.run_id); // Count acceptance once, before any subsequent UI refresh can fail.
    if(currentComposerKey()===key)saveComposerDraft();if(d.editId===editId&&d.text.trim()===text)d.text='';d.files=d.files.filter(f=>!files.includes(f));d.attachments=d.attachments.filter(a=>!attachments.includes(a));
    const targetKey=projectId+'|'+chat.id;if(targetKey!==key){composerDrafts.set(targetKey,d);if(composerDrafts.get(key)===d)composerDrafts.delete(key);}
    d.sending=false;persistComposerDrafts();if(currentComposerKey()===key){state.chat=chat;persist('chat',chat.id);restoreComposerDraft();await loadChat(chat.id);}
    startPolling(data.run_id,chat.id,projectId);await refreshChats(projectId);if(data.omitted_messages)toast('较早的 '+data.omitted_messages+' 条消息未带入本次上下文，完整历史仍保存在本机。');if(state.chat?.id===chat.id)scrollBottom(true);
  }finally{d.sending=false;persistComposerDrafts();updateComposer();}
}
// Background hints: the desktop host shows a numbered taskbar badge and a short Windows notification
// only while its window is not in front (it decides; the page just reports). Plain browsers get nothing.
const ATTENTION_TITLE={complete:'回复已完成',error:'调用出现问题',waiting:'模型在等你回答'};
function attentionChatTitle(chatId){if(state.chat?.id===chatId)return state.chat.title||'新对话';for(const list of state.projectChats.values()){const chat=(list||[]).find(c=>c.id===chatId);if(chat)return chat.title||'新对话';}return '新对话';}
function attentionMessage(kind,chatId,detail=''){const title=ATTENTION_TITLE[kind];if(!title)return null;const name=attentionChatTitle(chatId);const reason=String(detail||'').replace(/\s+/g,' ').trim().slice(0,120);const body=kind==='complete'?`「${name}」已有结果`:(reason?`「${name}」：${reason}`:`「${name}」`);return {type:'attention',kind,title:'模型工作台 · '+title,body,chat_id:chatId||''};}
function notifyAttention(kind,chatId,detail=''){if(state.runs.get(chatId)?.subagent)return false;globalThis.MWPets?.finish(chatId,kind);const host=window.chrome?.webview;const message=attentionMessage(kind,chatId,detail);if(!host||!message)return false;try{host.postMessage(message);return true;}catch{return false;}}
async function openChatFromNotice(chatId){if(!chatId)return;if(state.chat?.id===chatId)return;for(const [projectId,list] of state.projectChats.entries()){if(!(list||[]).some(c=>c.id===chatId))continue;if(state.project?.id!==projectId)await chooseProject(projectId);await loadChat(chatId);return;}}
window.chrome?.webview?.addEventListener('message',event=>{const data=event.data||{};if(data.type==='open-chat')guarded(()=>openChatFromNotice(String(data.chat_id||'')));});

function pollingState(){
  return {after:0,status:'running',output:'',draft:'',process:[],tools:[],statusText:'正在准备回应…',errors:0};
}
function startPolling(runId,chatId,projectId=state.chat?.id===chatId?state.chat.project_id:activeRuns.chats.get(chatId)?.project_id){
  const existing=state.runs.get(chatId);
  if(existing?.id===runId){paintRun(existing);updateComposer();return;}
  const run={id:runId,chatId,draftKey:projectId?projectId+'|'+chatId:null,...pollingState()};
  run.subagent=state.chat?.id===chatId&&(state.chat.subagent||state.chat.origin==='delegation'||isAuxiliaryProject(state.chat.project_id));
  if(state.chat?.id===chatId)run.messageId=state.chat.messages?.findLast(m=>m.role==='assistant'&&m.status==='pending')?.id;
  state.runs.set(chatId,run);
  updateComposer();renderChats();paintRunningHeader();pollRun(run);refreshActiveRuns();
}
function applyPollEvent(run,event,rebuilding){
  const child=Boolean(event.agent_id||event.agent_label||event.segment?.agent_id||event.segment?.agent_label||
    event.segment?.parent_call_id||(event.parent_call_id&&event.type!=='tool')||
    (event.type==='tool'&&(agentLaunch(event)||event.name==='codex_subAgentActivity')));
  if(child&&['status','delta','result'].includes(event.type))return;
  if(event.type==='delta'){
    applyDeltaEvent(run,event);run.statusText='正在生成…';run.thinking=null;
  }else if(event.type==='text'){
    applyTextEvent(run,event);
    if(!child){
      if(event.segment?.kind!=='thought'){run.draft='';run.statusText='正在生成…';}
      run.thinking=null;
    }
  }else if(event.type==='result'){
    run.draft='';run.output=event.text||'';run.statusText='正在保存对话…';
  }else if(event.type==='tool'){
    if(!child)run.thinking=null;
    const update={};
    for(const key of ['name','arguments','result','status','call_id','parent_call_id','agent_id','agent_label','related_call_id','target_agent_id','target_agent_label']){
      if(Object.hasOwn(event,key))update[key]=event[key];
    }
    const existing=event.call_id?run.tools.find(tool=>tool.call_id===event.call_id):null;
    if(!existing)update.after_segment=Number.isSafeInteger(event.after_segment)?event.after_segment:(run.process?.at(-1)?.seq||0);
    if(existing)mergeToolUpdate(existing,update);else run.tools.push(update);
    if(event.status==='waiting'){
      const args=event.arguments||{};
      run.waiting={call_id:event.call_id,question:args.question||'',options:Array.isArray(args.options)?args.options:[],
        multi_select:args.multi_select===true,allow_custom:args.allow_custom!==false,required:args.required!==false,
        option_details:args.option_details,question_files:args.question_files,
        agent:cliAgentOwner(event),permission:event.arguments?.interaction_kind==='permission',
        submitted:run.waiting?.call_id===event.call_id&&run.waiting.submitted};
    }else if(run.waiting?.call_id===event.call_id){
      discardAnswerDraft(run,event.call_id);run.waiting=null;run.statusText='正在处理…';
    }
    if(!child||event.status==='waiting')run.statusText=toolStatusText(event,run);
    if(!child){applyRunMetadata(run,event);applyWorkTree(run,event);}
  }else if(event.type==='status'){
    run.statusText=event.text||'正在处理…';
    run.thinking=event.thinking===true?{preview:typeof event.preview==='string'?event.preview:(run.thinking?.preview||'')}:null;
    if(event.returned_inputs?.length||event.returned_attachments?.length)restoreRunInputs(run,event);
  }else if(event.type==='request')applyRequestEvent(run,event);
  else if(event.type==='activity')applyActivityEvent(run,event);
  else if(event.type==='usage')applyUsageEvent(run,event);
  else if(event.type==='context'){
    applyContextEvent(run,event);
    if(event.handoff_id)run.statusText='已带入接续包与最近原文';
    else if(event.omitted_messages)run.statusText='已带入最近的对话；较早 '+event.omitted_messages+' 条保留在历史中。';
  }else if(event.type==='input')applyRunInput(run,event);
  else if(event.type==='input_ack')ackRunInputs(run,event);
  else if(event.type==='error'){run.statusText=event.text||'调用未完成';run.lastError=run.statusText;}
  else if(event.type==='memory'){
    run.memoryEvents=run.memoryEvents||[];run.memoryEvents.push(event);
    run.statusText=(event.operation==='note'?(event.requires_confirmation?'共享记忆待你确认 · ':event.lifecycle_status==='candidate'?'记忆暂缓生效，等待复核 · ':'已保存记忆：'):'已记住：')+(event.summary||({model:'模型私有重点',project:'项目共用重点',global:'长期偏好'}[event.scope])||'重要信息');
    if(!rebuilding&&state.chat?.id===run.chatId){
      toast(run.statusText);
      if(!state.memoryDirty)guarded(loadMemories);else $('memorySaveState').textContent='模型更新了记忆；你的草稿仍保留';
    }
  }
}
async function finishPolling(run,data){
  // A completed turn can disappear from the in-memory index during a restart.
  // Read the durable reply before dropping the poller, including on run_missing.
  const version=state.chatVersion,missing=!data;
  const saved=(!data||state.chat?.id===run.chatId)?await api('/api/chat?'+new URLSearchParams({id:run.chatId})):null;
  if(state.shuttingDown||state.runs.get(run.chatId)!==run)return;
  if(!data){
    const message=run.messageId&&saved?.chat?.messages?.find(m=>m.id===run.messageId);
    data={status:message?.status||'closed'};
  }
  if(!run.subagent&&typeof loadServerDrafts==='function'&&(missing||run.errors))await loadServerDrafts(true);
  if(state.shuttingDown||state.runs.get(run.chatId)!==run)return;
  run.status=data.status;
  state.runs.delete(run.chatId);activeRuns.chats.delete(run.chatId);
  paintRunningHeader();refreshActiveRuns();
  if(!run.subagent){
    if(data.status==='complete')notifyAttention('complete',run.chatId);else if(data.status==='error')notifyAttention('error',run.chatId,run.lastError||'调用未完成');
  }
  if(saved&&state.chatVersion===version&&state.chat?.id===run.chatId){
    state.chat=saved.chat;state.effortCache?.delete(effortKey(state.provider,state.model));updateView();
    if(saved.active_run_id&&!state.runs.has(run.chatId))startPolling(saved.active_run_id,run.chatId);
    await refreshEffort();scrollBottom();
  }
  workTreeChanged(run.chatId,true);await refreshChats();updateComposer();
}
async function pollRun(run){
  const current=()=>!state.shuttingDown&&state.runs.get(run.chatId)===run;
  if(!current())return;
  const read=after=>api('/api/run?'+new URLSearchParams({id:run.id,after:String(after)}));
  try{
    let data;
    try{
      data=await read(run.after);
      // Cursors only apply to one server's event list. A successor rebuilds
      // that list from the worker journal, with different event offsets.
      if(data.instance_id&&data.instance_id!==run.instanceId&&run.after>0&&!data.replaying&&current())data=await read(0);
    }catch(error){
      if(error.code!=='run_missing')throw error;
      if(current())await finishPolling(run,null);
      return;
    }
    if(!current())return;
    if(data.replaying){
      if(state.chat?.id===run.chatId)$('runStatusText').textContent='正在恢复任务进度…';
      setTimeout(()=>pollRun(run),400);return;
    }
    const previous=run.waiting;
    const rebuilding=Boolean(data.instance_id&&run.after>0&&data.instance_id!==run.instanceId);
    if(rebuilding){
      // Preserve user input and in-flight UI state. Only rebuild event-derived
      // fields; the composer, attachments and opened detail nodes stay in place.
      Object.assign(run,pollingState(),{waiting:null,thinking:null,lastError:'',memoryEvents:[],
        requests:null,requestSeen:null,activity:null,activitySeen:null,context:null,contextSeen:null,usage:null});
      for(const note of run.inputs?.values()||[])if(note.kind==='note')applyRunInput(run,note);
    }
    run.instanceId=data.instance_id;
    if(!state.connected)setConnection(true);
    if(data.question_draft&&!run.answerDraft)run.answerDraft=data.question_draft;
    for(const event of data.events||[])applyPollEvent(run,event,rebuilding);
    run.after=data.next;
    if(run.waiting&&data.status==='running'){
      if([...run.inputs?.values()||[]].some(i=>i.kind==='answer'&&i.question_id===run.waiting.call_id))run.waiting.submitted=true;
      if(!run.waiting.submitted&&previous?.call_id!==run.waiting.call_id)notifyAttention('waiting',run.chatId,run.waiting.question);
    }
    if(rebuilding||data.events?.length)paintRun(run);
    else if(state.chat?.id===run.chatId){
      $('runStatusText').textContent=requestStatusText(run);
      const pending=state.chat.messages?.find(m=>m.status==='pending'&&m.role==='assistant');
      const node=pending&&$('messageList')._nodes?.get(pending.id);
      if(node)renderMessageWork(node,pending,run);
    }
    if(Boolean(run.waiting)!==Boolean(previous)||rebuilding){renderChats();paintRunningHeader();updateComposer();}
    if(data.status!=='running'){await finishPolling(run,data);return;}
    if(state.chat?.id===run.chatId)scheduleAuxiliaryRefresh(state.chat);
    if(state.chat?.id===run.chatId&&(data.events?.some(e=>e.delegation_id)||delegationsActive()||run.tools.some(t=>t.name==='delegate_task'&&t.status==='running'))&&Date.now()-(run.delegationRefreshed||0)>1500){
      run.delegationRefreshed=Date.now();refreshDelegations(run.chatId).catch(()=>{});
    }
    run.errors=0;
    setTimeout(()=>pollRun(run),500);
  }catch(error){
    if(!current())return;
    run.errors=(run.errors||0)+1;
    if(run.errors<6&&!error.status){
      if(state.chat?.id===run.chatId)$('runStatusText').textContent='连接暂时中断，正在重新连接…';
      setTimeout(()=>pollRun(run),Math.min(1500*run.errors,6000));
    }else{
      state.runs.delete(run.chatId);updateComposer();
      notifyAttention('error',run.chatId,'与后台的连接中断');
      if(state.chat?.id===run.chatId)report(error);
    }
  }
}
// Mid-run interaction: the composer sends follow-ups (or answers to ask_user) to the running task.
function runInputHint(provider){const images=sourceKind(provider)!=='api'&&provider?.supports_images!==false?'，可附带图片':'';if(provider?.supports_send_now&&provider.default_send_now===false)return '补充默认排队，可在发送方式里选择立即发送'+images+'…';if(provider?.supports_send_now&&provider.send_now_mode==='steer')return '补充会立即提交，CLI 在当前轮的下一步接收'+images+'…';if(provider?.supports_send_now&&provider?.send_now_mode==='interrupt')return '补充会立即打断当前轮次并马上发送，已完成的步骤保留'+images+'…';return provider?.supports_send_now?'补充会立即交给正在运行的 CLI'+images+'…':provider?.supports_steer===false?'补充会在当前 CLI 轮次结束后送达'+images+'…':'补充或调整要求，模型会在下一步前收到'+images+'…';}
function applyRunInput(run,event){
  run.inputs=run.inputs||new Map();const previous=run.inputs.get(event.id);
  if(event.edit_id&&event.receipt_seq&&run.draftKey)
    reconcileDraft(run.draftKey,{...event,action:'accept',seq:event.receipt_seq});
  const note={...previous,...event,consumed:Boolean(previous?.consumed||event.consumed),send_now:Boolean(previous?.send_now||event.send_now)};
  run.inputs.set(event.id,note);
  if(event.kind==='answer'){discardAnswerDraft(run,event.question_id);if(run.waiting?.call_id&&event.question_id===run.waiting.call_id)run.waiting.submitted=true;run.statusText=note.consumed?'模型已收到你的回答':'回答已提交，等待模型接收…';return;}
  const call_id='note-'+event.id;
  const existing=run.tools.find(t=>t.call_id===call_id);
  if(existing){existing.send_now=note.send_now;if(note.consumed)existing.status='complete';}
  else run.tools.push({name:'user_followup',call_id,after_segment:run.process?.at(-1)?.seq||0,arguments:{text:event.text||'',...(event.attachments?.length?{attachments:event.attachments}:{})},status:note.consumed?'complete':'queued',send_now:note.send_now});
  run.statusText=note.consumed?'模型已收到你的补充':note.send_now?'正在把补充交给模型…':'补充已排队，等待 CLI 接收';
}
function ackRunInputs(run,event){
  run.inputs=run.inputs||new Map();let answer=false;
  for(const id of event.ids||[]){const row=run.inputs.get(id)||{id};row.consumed=true;run.inputs.set(id,row);answer=answer||row.kind==='answer';const tool=run.tools.find(t=>t.call_id==='note-'+id);if(tool)tool.status='complete';}
  run.statusText=answer?'模型已收到你的回答':'模型已收到你的补充';
}
// What a run writes to the work tree (plans, closeouts) reaches the chat's work chip and an open work map without
// switching chats: after each session_organize / session_closeout result (native runs wrap it in toolbox_call;
// replayed events are coalesced), and once more when the run ends, whichever chat is shown by then.
const workTreeTimers=new Map();
function workTreeChanged(chatId,now){clearTimeout(workTreeTimers.get(chatId));const fire=()=>{workTreeTimers.delete(chatId);globalThis.MWOrganization?.invalidateChat?.(chatId);};if(now)fire();else workTreeTimers.set(chatId,setTimeout(fire,300));}
function applyWorkTree(run,event){const name=event.name==='toolbox_call'?event.arguments?.tool:event.name;const synced=name==='todo_write'&&(event.result?.work_revision||event.result?.result?.work_revision);if((synced||name==='session_organize'||name==='session_closeout')&&event.status==='complete'&&event.result?.ok!==false)workTreeChanged(run.chatId);}
function applyRunMetadata(run,event){
  if(event.name!=='session_organize'||event.status!=='complete'||event.result?.ok===false)return;
  const result=event.result?.result||event.result;if(!Array.isArray(result?.changed)||!result.changed.includes('title')||typeof result.title!=='string')return;
  const update=chat=>{
    if(chat?.id!==run.chatId||chat.title_locked||chat.title_revision>result.title_revision)return;
    for(const key of ['title','title_source','title_revision','title_source_message_id'])if(result[key]!==undefined)chat[key]=result[key];
  };
  update(state.chat);for(const chat of state.chats||[])update(chat);for(const chats of state.projectChats?.values()||[])for(const chat of chats)update(chat);for(const chat of recentView.chats||[])update(chat);
  update(activeRuns.chats.get(run.chatId));
  if(state.chat?.id===run.chatId)$('chatTitle').textContent=state.chat.title;
  renderChats();paintRunningHeader();
}
function runningProvider(){return state.providers.find(p=>p.id===globalThis.MWTeam?.requestRoute?.()?.provider)||selectedProvider();}
function syncSteer(){
  const run=state.runs.get(state.chat?.id),running=Boolean(run&&run.status==='running'),provider=runningProvider(),b=$('steerRun');
  b.hidden=!running||!cliSupportsInput(provider);
  const menu=$('runDeliveryMenu'),alternate=$('alternateDelivery');menu.hidden=!running||Boolean(run?.waiting)||!provider?.supports_send_now;if(menu.hidden)menu.open=false;alternate.textContent=provider?.default_send_now===false?'立即发送':'本轮结束后发送';
  if(!running||!cliSupportsInput(provider))return;
  const draft=composerDraft(),files=runInputAttachments(draft),blocked=run.inputSending||run.waiting?.submitted||(!$('promptInput').value.trim()&&!files.length)||(files.length&&run.waiting)||draft.attachments.some(a=>a.status==='uploading')||state.chat?.origin==='delegation';
  const stale=Boolean($('promptInput').value.trim() && (draft.questionId||null)!==(run.waiting?.call_id||null));
  if(run.waiting){
    b.textContent=run.waiting.submitted?'已回答':run.waiting.permission?'提交决定':'回答';
    b.title='把输入框内容作为回答发给模型';
  }else if(provider?.supports_send_now){
    b.textContent=provider.default_send_now===false?'排队':provider.send_now_mode==='interrupt'?'打断并发送':'立即补充';
    b.title=runInputHint(provider)+'（Send now 快捷键 Ctrl+Enter）';
  }else{
    b.textContent='补充';
    b.title=runInputHint(provider);
  }
  if(hasAnswerForm(run.waiting)||run.waiting?.allow_custom===false){
    b.disabled=true;alternate.disabled=true;b.title='请在问题卡中作答';
    if(!run.waiting.submitted)b.textContent='请在卡片作答';
    $('promptInput').placeholder='请在问题卡中作答，下方可以暂存下一条消息…';return;
  }
  if(stale)b.title='草稿对应的提问已变化，请核对并编辑内容，或选择当前提问的选项。';
  b.disabled=Boolean(blocked||stale);alternate.disabled=b.disabled;
}
function runInputAttachments(d=composerDraft()){return d.attachments.filter(a=>a.id&&a.status==='ready');}
async function sendRunInput(text,sendNow,expectedQuestion,detail){
  const run=state.runs.get(state.chat?.id);if(!run||run.status!=='running'||run.inputSending||run.waiting?.submitted)return;
  if(expectedQuestion!==undefined&&run.waiting?.call_id!==expectedQuestion)throw new Error('提问已变化，请查看当前问题。');
  const fromPrompt=text===undefined,value=(fromPrompt?$('promptInput').value:text).trim(),draft=composerDraft(),files=fromPrompt&&!run.waiting?runInputAttachments(draft):[];if(!value&&!files.length&&!detail?.skipped)return;
  if(fromPrompt&&(hasAnswerForm(run.waiting)||run.waiting?.allow_custom===false))throw new Error('请在问题卡中作答。');
  if(!run.waiting&&value&&(isMwMemoryCommand(value)||(composerMode()!=='team'&&sourceKind(selectedProvider())!=='api'&&parseCliCommand(value))))return executeCliCommand(value,{fromComposer:fromPrompt});
  if(!cliSupportsInput(runningProvider()))throw new Error('此 CLI 暂不支持运行中补充，请等本轮结束或先停止。');
  const issue=files.length?draftAttachmentIssue(draft):'';if(issue)throw new Error(issue);
  const waiting=run.waiting?.call_id||null;
  if(fromPrompt&&value&&(draft.questionId||null)!==waiting)throw new Error('提问已变化，请核对并编辑草稿后再提交。');
  if(fromPrompt&&!waiting&&sendNow===undefined&&runningProvider()?.supports_send_now)sendNow=runningProvider().default_send_now!==false;
  const key=currentComposerKey();
  const editId=fromPrompt?(draft.editId||=draftIdentity()):null;
  const attempt=JSON.stringify([run.id,editId,waiting,files.map(a=>a.id),sendNow]);
  const submission=fromPrompt?{submission_id:draft.retry?.attempt===attempt?draft.retry.id:draftIdentity(),edit_id:editId}:{};
  run.draftKey=key;
  run.pendingInput=fromPrompt?{...submission,attachments:files,text:value}:null;
  run.inputSending=true;syncSteer();
  try{
    // Publish the editing identity before acceptance, including sends faster
    // than the debounce timer. An ambiguous network retry reuses this ID.
    if(fromPrompt){
      draft.retry={attempt,id:submission.submission_id};
      const snapshot=draftSignature(draftWire(key,draft));
      let saved=await syncOneDraft(key,false);
      // Retry only the idempotent draft write, and only for an unchanged edit.
      // A later edit or a receipt arriving during a failed write needs review.
      if(!saved&&draftSync.failed.has(key)&&snapshot===draftSignature(draftWire(key,composerDrafts.get(key))))
        saved=await syncOneDraft(key,false);
      if(!saved){
        renderDraftStatus();
        throw new Error('未能确认草稿已保存，本次未提交。请核对文字和附件后重试。');
      }
    }
    const data=await api('/api/run/input',{run_id:run.id,text:value,expected_waiting:waiting,...submission,...detail,...(files.length?{attachment_ids:files.map(a=>a.id)}:{}),...(sendNow===undefined?{}:{send_now:sendNow})});
    if(fromPrompt)delete draft.retry;
    if(fromPrompt&&!data.receipt_seq&&!run.pendingInput.restored)reconcileDraft(key,{...run.pendingInput,action:'accept'});
    applyRunInput(run,{...data,type:'input',text:value});
    if(state.runs.get(run.chatId)!==run||currentComposerKey()!==key)return;
    paintRun(run);toast(data.kind==='answer'?'回答已提交':data.send_now?'补充已提交，等待 CLI 接收':'补充已排队，当前步骤结束后送达');
  }finally{run.pendingInput=null;run.inputSending=false;syncSteer();}
}
async function sendQueuedInput(id){const run=state.runs.get(state.chat?.id),note=run?.inputs?.get(id);if(!run||!note||run.waiting||note.consumed||note.send_now||run.queuedSending)return;run.queuedSending=true;try{const data=await api('/api/run/input',{run_id:run.id,input_id:id,send_now:true,expected_waiting:null});applyRunInput(run,{...data,text:note.text});paintRun(run);toast('正在立即发送已排队的补充');}finally{run.queuedSending=false;}}
function restoreRunInputs(run,event){
  const key=run.draftKey;
  if(!key||run.inputsReturned)return;
  const pending=run.pendingInput;
  const changes=event.draft_changes||[];
  if(pending&&(!event.returned_items||event.returned_items.some(i=>i.id===pending.submission_id))){
    pending.restored=true;
    if(!changes.length)reconcileDraft(key,{...pending,action:'accept'},true);
  }
  let changed=false;
  for(const change of changes)changed=reconcileDraft(key,change)||changed;
  // Older hosts provide one flattened terminal event, without per-input identities.
  const items=event.returned_items||[{text:(event.returned_inputs||[]).join('\n\n'),attachments:event.returned_attachments}];
  for(const item of items){
    if(item.edit_id&&(event.draft_committed||changes.some(c=>c.id===item.id&&c.action==='return')))continue;
    changed=reconcileDraft(key,{...item,action:'return',id:item.id||draftIdentity()})||changed;
  }
  run.inputsReturned=true;
  if(changed&&key===currentComposerKey())toast('有补充在任务结束前未送达，已放回输入框');
}
function appendQuestionFiles(node,q,run,optionIndex){
  const files=(q.question_files||[]).filter(f=>f?.path&&(!run||f.option_index===optionIndex));
  if(!files.length)return;
  const row=el('div','ask-files');
  for(const f of files){
    const scope={chat_id:run?.chatId||state.chat?.id,question_id:q.call_id,...(run?{run_id:run.id}:{})};
    const open=action=>api('/api/open',{...scope,path:f.path,action});
    const link=button('',null,()=>guarded(()=>f.image?showImagePreview({
      label:f.name,path:f.path,open:()=>open('open'),folder:()=>open('folder'),
      load:async()=>(await localBinary('/api/resource?'+new URLSearchParams({...scope,path:f.path}))).blob()
    }):open('open')),'ask-file');
    link.title=f.path;
    link.append(f.image?imageThumbnail(f.path,scope):icon('file'),el('span','',f.name));
    row.append(link);
  }
  node.append(row);
}
function hasAnswerForm(q){
  return q&&!q.permission&&(q.multi_select||q.options.length&&q.question_files?.length);
}
function answerDraftKey(run,id){return 'mw-answer:'+run.id+':'+id;}
function discardAnswerDraft(run,id){
  if(!id)return;
  try{sessionStorage.removeItem(answerDraftKey(run,id));}catch{}
  if(run.answerDraft?.question_id===id)run.answerDraft=null;
}
function restoreAnswerDraft(run,q){
  let d=run.answerDraft;
  try{d=JSON.parse(sessionStorage.getItem(answerDraftKey(run,q.call_id)))||d;}catch{}
  if(!d||d.question_id!==q.call_id)return {selections:[],custom:''};
  return {selections:q.options.filter(option=>d.selections?.includes(option)),custom:q.allow_custom===false?'':d.custom||''};
}
function storeAnswerDraft(run,id,selections,custom){
  const draft={question_id:id,selections,custom};
  run.answerDraft=draft;
  try{sessionStorage.setItem(answerDraftKey(run,id),JSON.stringify(draft));}catch{}
  // Serialize quick edits and coalesce queued changes. Saving never submits an answer.
  run.saveAnswer=(run.saveAnswer||Promise.resolve()).then(async()=>{
    if(run.answerDraft!==draft||run.waiting?.call_id!==id||run.waiting.submitted)return;
    await api('/api/question/draft',{run_id:run.id,...draft});
    run.draftWarning=false;
  }).catch(()=>{
    if(!run.draftWarning&&run.waiting?.call_id===id&&!run.waiting.submitted){
      run.draftWarning=true;toast('选择暂存于本窗口，连接恢复后可继续作答。');
    }
  });
}
function askDetails(node,d,files){
  if(d?.description)node.append(el('span','ask-description',d.description));
  if(d?.preview&&!files?.some(f=>f.path===d.preview))node.append(el('pre','ask-preview',d.preview));
}
function renderAsk(node,run){
  let card=node.querySelector('.ask-card');
  const q=run.waiting;
  if(!q){card?.remove();return;}
  if(!card){card=el('div','ask-card');card.setAttribute('role','group');node.insertBefore(card,node.querySelector(':scope>.message-content'));}
  const id=q.call_id,signature=JSON.stringify([run.id,id,Boolean(q.submitted)]);
  if(card.dataset.signature===signature&&card._waiting===q)return;
  card._waiting=q;card.dataset.signature=signature;card.dataset.callId=id;
  const form=hasAnswerForm(q),optional=!q.permission&&q.required===false;
  const kind=q.multi_select?'多选':q.options.length?'单选':'自由输入';
  const heading=(q.agent||'模型')+(q.permission?'请求工具权限':'在等你回答 · '+kind+' · '+(optional?'可跳过':'必答'));
  card.replaceChildren(el('strong','',q.submitted?'回答已提交，等待模型接收':heading),el('p','ask-question',q.question));
  if(q.submitted)return;
  appendQuestionFiles(card,q,run);
  const actions=el('div','ask-actions');
  const submit=(detail,text)=>guarded(async()=>{
    if(run.inputSending||run.waiting!==q||q.submitted||state.runs.get(state.chat?.id)!==run)return;
    if(composerProtected()&&!window.confirm(detail?.skipped?'确认跳过此题？':'确认提交这次回答？'))return;
    const controls=Array.from(card.querySelectorAll('button:not(:disabled),input,textarea'));
    controls.forEach(b=>b.disabled=true);
    try{await sendRunInput(text,undefined,id,detail);}
    finally{if(run.waiting===q&&!q.submitted)controls.forEach(b=>b.disabled=false);}
  });
  if(form){
    const draft=restoreAnswerDraft(run,q),choices=el('div','ask-choices'),inputs=[];
    const other=el('textarea','ask-other text-input');
    other.rows=1;other.maxLength=20000;other.placeholder=q.multi_select?'其他答案（可与选项一起提交）':'其他答案';
    other.setAttribute('aria-label','其他答案');other.value=draft.custom;
    const selected=()=>q.options.filter((_,i)=>inputs[i].checked);
    const confirm=button('提交回答',null,()=>{
      const selections=selected(),custom=other.value.trim();
      if(!selections.length&&!custom)return;
      submit({selections,custom},[...selections,custom].filter(Boolean).join(', '));
    },'primary-button ask-submit');
    const refresh=(save=true)=>{
      const labels=selected();
      confirm.disabled=!labels.length&&!other.value.trim();
      confirm.textContent=q.multi_select&&labels.length?'提交回答（'+labels.length+'）':'提交回答';
      if(save)storeAnswerDraft(run,id,labels,other.value);
    };
    q.options.forEach((option,i)=>{
      const entry=el('div','ask-choice'),label=el('label'),input=el('input'),info=el('span','ask-label');
      input.type=q.multi_select?'checkbox':'radio';input.name='answer-'+run.id+'-'+id;
      input.checked=draft.selections.includes(option);
      input.addEventListener('change',()=>{if(!q.multi_select)other.value='';refresh();});
      inputs.push(input);info.append(el('span','',option));
      askDetails(info,q.option_details?.[i],q.question_files?.filter(f=>f.option_index===i));
      label.append(input,info);entry.append(label);appendQuestionFiles(entry,q,run,i);choices.append(entry);
    });
    card.append(choices);
    if(q.allow_custom!==false){
      other.addEventListener('input',()=>{if(!q.multi_select&&other.value)inputs.forEach(b=>b.checked=false);refresh();});
      card.append(other);
    }
    refresh(false);actions.append(confirm);
  }else if(q.options.length){
    const row=el('div','ask-options');
    q.options.forEach((option,i)=>{
      const b=button(option,null,()=>submit(undefined,option),'secondary-button');
      askDetails(b,q.option_details?.[i]);row.append(b);
    });
    card.append(row);
  }
  if(optional)actions.append(button('跳过此题',null,()=>submit({skipped:true},''),'secondary-button ask-skip'));
  if(actions.childElementCount)card.append(actions);
  if(!form&&q.allow_custom!==false)card.append(el('p','field-hint',(q.options.length?'也可':'请')+'在下方输入，点击「'+(q.permission?'提交决定':'回答')+'」。'));
}
async function stopRun(){const run=state.runs.get(state.chat?.id);if(!run)return;$('stopRun').disabled=true;try{await api('/api/cancel',{run_id:run.id});run.statusText='正在停止…';paintRun(run);}finally{$('stopRun').disabled=false;}}
function renderFiles(){
  saveComposerDraft();
  $('fileChips').replaceChildren();
  for(const path of state.files){
    const chip=el('div','file-chip');chip.title=path;chip.append(icon('file'),el('span','',path.split(/[\\/]/).pop()||path));
    for(const [action,glyph,title]of[['open','open','用默认应用打开'],['folder','folder','打开所在文件夹']]){
      const b=button('',glyph,()=>guarded(()=>openPath(path,action)));b.title=title;b.setAttribute('aria-label',title);chip.append(b);
    }
    const remove=button('','close',()=>{state.files=state.files.filter(f=>f!==path);renderFiles();updateComposer();});remove.title='移除此路径';remove.setAttribute('aria-label','移除此路径');chip.append(remove);$('fileChips').append(chip);
  }
  updateComposer();
}

async function loadMemories(){if(!state.project)return;const version=++state.memoryVersion,key=modelKey();const data=await api('/api/memories?'+new URLSearchParams(scopePayload()));if(version!==state.memoryVersion||key!==modelKey())return;state.memories={global:data.global||'',project:data.project||'',model:data.model||''};state.memoryDirty=false;renderMemory();}
function renderMemory(){document.querySelectorAll('[data-memory-tab]').forEach(b=>{const active=b.dataset.memoryTab===state.memoryScope;b.classList.toggle('active',active);b.setAttribute('aria-selected',String(active));});const scope=state.memoryScope;const labels={model:[providerLabel(state.provider)+' · '+state.model,'只用于「'+(state.project?.name||'当前项目')+'」的这个模型'],project:[state.project?.name||'当前项目','此项目内的所有模型都可使用'],global:['所有项目，所有模型','适合长期偏好；会带入每次模型调用']};$('memoryScopeTitle').textContent=labels[scope][0];$('memoryScopeDescription').textContent=labels[scope][1];$('memoryScopeIcon').replaceChildren(icon(scope==='model'?'lock':'share'));$('memoryEditor').value=state.memoryDrafts.has(draftKey())?state.memoryDrafts.get(draftKey()):(state.memories[scope]||'');state.memoryDirty=$('memoryEditor').value!==(state.memories[scope]||'');$('memoryCharCount').textContent=$('memoryEditor').value.length+' 字';$('memorySaveState').textContent=state.memoryDirty?'尚未保存':'';$('shareMemory').hidden=scope!=='model';$('shareMemory').disabled=!$('memoryEditor').value.trim();$('memoryDot').hidden=true;const count=Object.values(state.memories).filter(v=>v.trim()).length;$('contextHint').textContent=count?'记忆已启用':'自动记忆';if($('memoryHistory').open)guarded(loadMemoryHistory);if($('longMemorySection').open)loadLongMemory();}
async function openMemories(){if(!state.project){openProjectDialog();return;}if(!state.memoryDirty)await loadMemories();closeDelegationPanel();$('memoryPanel').hidden=false;$('openMemories').classList.add('active');loadAutoMemory();}
function closeMemories(){if(!dirtyCanLeave())return;state.memoryDirty=false;$('memoryPanel').hidden=true;$('openMemories').classList.remove('active');clearTimeout(autoMemoryState.timer);}
async function saveMemory(){
  const context=scopePayload(),key=modelKey(),scope=state.memoryScope,savedDraft=draftKey(),text=$('memoryEditor').value;
  const data=await mutateMemory({...context,scope,text});
  if(state.memoryDrafts.get(savedDraft)===text)state.memoryDrafts.delete(savedDraft);
  if(key===modelKey()){
    state.memoryVersion++;
    state.memories=data;
    renderMemory();
    if(state.memoryScope===scope&&!state.memoryDirty)$('memorySaveState').textContent='已保存';
  }
  toast('记忆已保存');
}
async function shareMemory(){
  const context=scopePayload(),key=modelKey(),text=$('memoryEditor').value.trim(),projectName=state.project?.name||'原项目';
  if(!text)return;
  const data=await mutateMemory({...context,scope:'project',text,append:true});
  if(key===modelKey()){
    state.memoryVersion++;
    state.memories=data;
    renderMemory();
  }
  toast('已追加到「'+projectName+'」的共用记忆，私有记忆仍保留。');
}
// A manual memory shortcut is only relevant to an explicit selection in an answer.
let selectedAnswer=null;
document.addEventListener('selectionchange',()=>{
  const run=state.runs.get(state.chat?.id);
  if(run?.paintDeferred&&!selectionIn($('messageList')._nodes?.get(run.messageId)))paintRun(run);
  const selection=window.getSelection();
  const content=selection&&!selection.isCollapsed?selection.anchorNode?.parentElement?.closest('.message.assistant > .message-content'):null;
  const answer=content?.contains(selection.focusNode)?content.parentElement:null;
  if(answer===selectedAnswer)return;
  selectedAnswer?.classList.remove('has-selection');
  selectedAnswer=answer;
  answer?.classList.add('has-selection');
});
$('messageList').addEventListener('mousedown',event=>{
  if(event.target.closest('.remember-selection'))event.preventDefault();
});
function rememberMessage(message,node){
  const selection=window.getSelection();
  if(!selection||selection.isCollapsed||!node.contains(selection.anchorNode)||!node.contains(selection.focusNode))return;
  state.remember={project_id:state.project.id,provider:message.provider||state.provider,model:message.model||state.model};
  $('rememberScope').value='model';
  $('rememberScope').options[0].textContent='当前项目 · '+providerLabel(state.remember.provider)+' / '+state.remember.model+' 私有';
  $('rememberText').value=selection.toString();
  $('rememberDialog').showModal();
}
async function changeModel(provider,model){
  if(!dirtyCanLeave()){renderProvider();return;}
  const version=++state.chatVersion,chatId=state.chat?.id,projectId=state.project?.id;
  const save=team=>chatId?mutateChat({id:chatId,provider,model,...(team?{select_ordinary:true}:{})}):null;
  let updated;
  try{updated=await (globalThis.MWTeam?.ordinary?globalThis.MWTeam.ordinary(save):save(false));}
  catch(error){if(version===state.chatVersion)renderProvider();throw error;}
  if(version!==state.chatVersion||state.chat?.id!==chatId||state.project?.id!==projectId)return;
  const changingCodexSource=state.provider!==provider&&state.providers.find(p=>p.id===provider)?.protocol==='cli_codex';
  if(changingCodexSource&&state.chat?.messages?.length)toast('切换到此 Codex 来源后，下一轮会带入本聊天的历史文字。需要隔离时请新开对话。');
  if(!chatId&&(state.provider!==provider||state.model!==model))state.effortDraft='';
  state.provider=provider;state.model=model;state.memoryDirty=false;
  if(chatId){
    state.chat.provider=provider;state.chat.model=model;
    if(updated?.chat)state.chat.effort=updated.chat.effort||'';
  }
  draftSettingsChanged();renderProvider();
  const stillSelected=()=>version===state.chatVersion&&state.project?.id===projectId&&state.chat?.id===chatId&&state.provider===provider&&state.model===model;
  await loadMemories();
  if(stillSelected())await refreshChats();
}
function openProjectDialog(){$('projectName').value='';$('projectDirectory').value='';$('projectDialog').showModal();setTimeout(()=>$('projectName').focus(),30);}
async function pick(kind,target){const {path}=await api('/api/pick',{kind});if(path){$(target).value=path;if(target==='projectDirectory'&&!$('projectName').value.trim())$('projectName').value=path.replace(/[\\/]+$/,'').split(/[\\/]/).pop()||'';}}

$('toggleSidebar').addEventListener('click',toggleSidebar);$('closeSidebar').addEventListener('click',closeSidebar);$('sidebarBackdrop').addEventListener('click',closeSidebar);
$('newProject').addEventListener('click',openProjectDialog);$('newChat').addEventListener('click',()=>guarded(newChat));$('projectSelect').addEventListener('change',()=>guarded(()=>chooseProject($('projectSelect').value)));
$('historySearch').addEventListener('input',()=>{renderChats();clearTimeout(state.searchTimer);state.searchTimer=setTimeout(()=>guarded(async()=>{await refreshRecentChats();if($('historySearch').value.trim())await Promise.all(state.projects.filter(p=>!state.projectChats.has(p.id)).map(p=>refreshChats(p.id,{recent:false})));renderProjectTree();}),250);});$('collapseProjects').addEventListener('click',()=>{state.expandedProjects.clear();state.expandedAuxiliary.clear();renderProjectTree();});$('toggleArchived').addEventListener('click',()=>{state.showArchived=!state.showArchived;$('toggleArchived').classList.toggle('active',state.showArchived);$('toggleArchived').setAttribute('aria-pressed',String(state.showArchived));renderChats();refreshRecentChats();});
$('providerSelect').addEventListener('change',()=>{const p=state.providers.find(p=>p.id===$('providerSelect').value);if(p)guarded(()=>changeModel(p.id,p.model));});$('modelInput').addEventListener('change',()=>{const model=$('modelInput').value.trim();if(model)guarded(()=>changeModel(state.provider,model));else renderProvider();});
$('refreshModels').addEventListener('click',()=>guarded(async()=>{const p=selectedProvider();if(!p)return;$('refreshModels').disabled=true;try{await loadModelCatalog(p,true);if(p!==selectedProvider())return;$('modelOptions').replaceChildren();for(const model of state.catalogs.get(p.id)||[]){const option=el('option');option.value=model.id;$('modelOptions').append(option);}toast('已获取 '+$('modelOptions').childElementCount+' 个模型，可点击模型名选择或输入。');}finally{updateComposer();}}));
$('openProject').addEventListener('click',()=>guarded(()=>openPath(state.project.path,'folder')));$('openMemories').addEventListener('click',()=>guarded(openMemories));$('contextHint').addEventListener('click',()=>guarded(openMemories));$('closeMemories').addEventListener('click',closeMemories);$('openDelegations').addEventListener('click',()=>{if(delegationPanelOpen())closeDelegationPanel();else openDelegationPanel();});$('closeDelegations').addEventListener('click',()=>{closeDelegationPanel();$('openDelegations').focus();});$('delegationPanel').addEventListener('keydown',e=>{if(e.key==='Escape'){e.stopPropagation();closeDelegationPanel();$('openDelegations').focus();}});
bindComposerProtection();
$('composer').addEventListener('submit',e=>{
  e.preventDefault();
  if(!$('sendMessage').hidden&&!$('sendMessage').disabled)submitComposer(sendMessage);
});$('promptInput').addEventListener('input',()=>{const q=state.runs.get(state.chat?.id)?.waiting;
  const draft=composerDraft();draft.editId=draftIdentity();
  draft.questionId=hasAnswerForm(q)||q?.allow_custom===false?null:q?.call_id||null;resizePrompt();});
$('promptInput').addEventListener('keydown',e=>{
  if(e.key!=='Enter'||e.shiftKey||composingPrompt(e))return;
  if(composerProtected()&&!e.ctrlKey&&!e.metaKey)return;
  e.preventDefault();
  if(e.repeat)return;
  const run=state.runs.get(state.chat?.id);
  if(!run?.waiting&&composerMode()!=='team'&&sourceKind(selectedProvider())!=='api'&&parseCliCommand($('promptInput').value)){
    if(!draftSelectionIssue(composerDraft()))submitComposer(()=>executeCliCommand($('promptInput').value,{fromComposer:true}),true);
  }else if(!$('sendMessage').disabled&&!$('sendMessage').hidden){
    submitComposer(sendMessage,true);
  }else if(!$('steerRun').hidden&&!$('steerRun').disabled){
    const immediate=(e.ctrlKey||e.metaKey)&&!run?.waiting&&runningProvider()?.supports_send_now;
    submitComposer(()=>sendRunInput(undefined,immediate?true:undefined),true);
  }
});
$('stopRun').addEventListener('click',()=>guarded(stopRun));$('sidebarViewProjects')?.addEventListener('click',()=>setSidebarView('projects'));$('sidebarViewRecent')?.addEventListener('click',()=>setSidebarView('recent'));$('steerRun').addEventListener('click',()=>submitComposer(()=>sendRunInput()));$('alternateDelivery').addEventListener('click',()=>{const now=runningProvider()?.default_send_now===false;$('runDeliveryMenu').open=false;submitComposer(()=>sendRunInput(undefined,now));});$('modeSelect').addEventListener('change',renderMode);$('effortSelect').addEventListener('change',()=>guarded(changeEffort));
$('addPath').addEventListener('click',()=>{if(!state.project){openProjectDialog();return;}$('filePathInput').value='';$('fileDialog').showModal();});initAttachmentEvents();$('pickProjectDirectory').addEventListener('click',()=>guarded(()=>pick('folder','projectDirectory')));
$('fileForm').addEventListener('submit',e=>{e.preventDefault();const path=$('filePathInput').value.trim().replace(/^"|"$/g,'');if(!isLocalPath(path)){report('请输入本机文件的完整路径，例如 D:\\Projects\\notes.md。');return;}if(!state.files.includes(path))state.files.push(path);renderFiles();$('fileDialog').close();$('promptInput').focus();});
$('projectForm').addEventListener('submit',e=>{e.preventDefault();guarded(async()=>{$('createProject').disabled=true;try{const {project}=await api('/api/projects',{name:$('projectName').value.trim(),path:$('projectDirectory').value.trim()});state.allProjects=state.allProjects.filter(p=>p.id!==project.id).concat(project);state.projects=state.allProjects.filter(p=>!p.archived);$('projectDialog').close();await chooseProject(project.id);toast('项目已创建');$('promptInput').focus();}finally{$('createProject').disabled=false;}});});
function openRenameDialog(chat){
  state.renameId=chat.id;
  state.renameProject=chat.project_id;
  state.renameRevision=chat.title_revision;
  $('renameInput').value=chat.title;
  $('renameLocked').checked=!!chat.title_locked;
  $('renameLocked').disabled=typeof chat.title_locked!=='boolean'||!Number.isInteger(chat.title_revision);
  $('renameHint').textContent=$('renameLocked').disabled?'关窗重开工作台后可固定标题。':'固定后，首条消息和模型都不会自动改名。你仍可在这里修改。';
  $('renameError').hidden=true;
  $('renameDialog').showModal();
  $('renameInput').select();
}
$('renameForm').addEventListener('submit',e=>{
  e.preventDefault();
  const save=$('renameForm').querySelector('[type=submit]');
  if(save.disabled)return;
  const id=state.renameId,fields={id,title:$('renameInput').value.trim()};
  if(!$('renameLocked').disabled)Object.assign(fields,{title_revision:state.renameRevision,title_locked:$('renameLocked').checked});
  save.disabled=true;
  guarded(async()=>{
    let chat;
    try{
      ({chat}=await mutateChat(fields));
    }catch(error){
      if(state.renameId===id&&$('renameDialog').open){
        $('renameError').textContent=error.message||'标题未保存。';$('renameError').hidden=false;
        await refreshChats(state.renameProject);
        return;
      }
      throw error;
    }finally{save.disabled=false;}
    if(state.chat?.id===chat.id){
      for(const key of ['title','title_source','title_revision','title_locked','title_source_message_id'])state.chat[key]=chat[key];
      $('chatTitle').textContent=chat.title;paintRunningHeader();
    }
    if(activeRuns.chats.has(chat.id))Object.assign(activeRuns.chats.get(chat.id),chat);
    if(state.renameId===chat.id)$('renameDialog').close();
    await refreshChats(chat.project_id);
  });
});
$('rememberForm').addEventListener('submit',e=>{e.preventDefault();guarded(async()=>{await mutateMemory({...state.remember,scope:$('rememberScope').value,text:$('rememberText').value.trim(),append:true});state.memoryVersion++;$('rememberDialog').close();if(!state.memoryDirty)await loadMemories();toast('已追加到'+({model:'模型私有',project:'项目共用',global:'全局共用'}[$('rememberScope').value])+'记忆');});});
document.querySelectorAll('dialog').forEach(d=>d.addEventListener('close',()=>d.querySelector('.dialog-error')?.remove()));document.querySelectorAll('[data-close-dialog]').forEach(b=>b.addEventListener('click',()=>$(b.dataset.closeDialog).close()));document.querySelectorAll('[data-memory-tab]').forEach(b=>b.addEventListener('click',()=>{if(!dirtyCanLeave())return;state.memoryScope=b.dataset.memoryTab;state.memoryDirty=false;renderMemory();}));
$('memoryEditor').addEventListener('input',()=>{state.memoryDrafts.set(draftKey(),$('memoryEditor').value);state.memoryDirty=$('memoryEditor').value!==(state.memories[state.memoryScope]||'');$('memorySaveState').textContent=state.memoryDirty?'尚未保存':'';$('memoryCharCount').textContent=$('memoryEditor').value.length+' 字';$('shareMemory').disabled=!$('memoryEditor').value.trim();});$('saveMemory').addEventListener('click',()=>guarded(saveMemory));$('shareMemory').addEventListener('click',()=>guarded(shareMemory));
$('configure').addEventListener('click',()=>globalThis.MWTeam?globalThis.MWTeam.openSettings():openProviderSettings(state.provider));$('refreshApp').addEventListener('click',()=>guarded(async()=>{await bootstrap();if(state.project)await refreshChats();if(state.chat)await loadChat(state.chat.id);toast('工作台已刷新');}));$('dismissError').addEventListener('click',()=>$('errorBanner').hidden=true);
$('shutdownApp').addEventListener('click',()=>guarded(async()=>{if(state.runs.size&&!window.confirm('还有任务正在运行。退出工作台将停止这些任务，确定退出？'))return;if(!dirtyCanLeave())return;saveComposerDraft();await syncDrafts();if(draftSync.failed.size&&!confirm('有草稿未保存到本机。仍要退出吗？'))return;await api('/api/shutdown',{});state.shuttingDown=true;setConnection(false);$('connectionState').textContent='工作台已退出';report('已退出工作台，可以关闭窗口。下次双击快捷方式即可重新打开。');window.close();}));
document.addEventListener('click',e=>{if(state.menu&&!state.menu.contains(e.target)&&!e.target.closest('.chat-menu'))closeMenu();});document.addEventListener('keydown',e=>{if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='n'&&!document.querySelector('dialog[open]')){e.preventDefault();guarded(newChat);}if(e.key==='Escape'){closeMenu();closeSidebar();if(!$('memoryPanel').hidden&&!document.querySelector('dialog[open]'))closeMemories();}});window.addEventListener('resize',()=>{if(innerWidth>760)closeSidebar();});window.addEventListener('beforeunload',e=>{if(state.memoryDirty){e.preventDefault();e.returnValue='';}});
setInterval(()=>{if(!state.shuttingDown)api('/api/ping').then(()=>setConnection(true)).catch(()=>setConnection(false));},30000);

function familyOf(id){const value=String(id||'').toLowerCase();if(/claude/.test(value))return 'Claude';if(/(^|[\/_-])(gpt|o[134])/.test(value)||value.startsWith('gpt'))return 'GPT';if(/grok/.test(value))return 'Grok';if(/gemini/.test(value))return 'Gemini';if(/deepseek/.test(value))return 'DeepSeek';if(/kimi|moonshot/.test(value)||/^k[23](?:$|[-.])/.test(value))return 'Kimi';if(/qwen|qwq/.test(value))return 'Qwen';return '其他';}
function normalizeModel(raw,provider){const data=typeof raw==='string'?{id:raw}:raw||{},id=data.id||data.model||'',cap=data.capabilities;const declaredFamily=String(data.family||'');const family=['Claude','GPT','Grok','Gemini','DeepSeek','Kimi','Qwen'].find(f=>f.toLowerCase()===declaredFamily.toLowerCase())||familyOf(id);let text=true,tools=null;const tags=[];if(Array.isArray(cap)){const lower=cap.map(c=>String(c).toLowerCase());if(lower.includes('tools')||lower.includes('tool_use')||lower.includes('function_calling'))tools=true;if(lower.some(c=>['image_generation','audio_generation','embedding','video','rerank'].includes(c))&&!lower.some(c=>['text','chat'].includes(c)))text=false;if(lower.includes('non_chat'))text=false;if(lower.includes('image_input')||lower.includes('vision')||lower.includes('multimodal'))tags.push('可读图片');}else if(cap&&typeof cap==='object'){if(cap.text===false||cap.chat===false)text=false;if(typeof cap.tools==='boolean')tools=cap.tools;else if(typeof cap.tool_use==='boolean')tools=cap.tool_use;if(cap.image_input===true||cap.vision||cap.multimodal)tags.push('可读图片');if((cap.image_generation||cap.audio_generation||cap.embedding||cap.video)&&cap.text!==true&&cap.chat!==true)text=false;}if(/embedding|rerank|whisper|(?:^|[-_/])tts(?:$|[-_/])|dall-e|imagen|flux|stable-diffusion|veo|text-to-(image|video|speech)/i.test(id))text=false;const tier=String(data.tier||'').toLowerCase();return {...data,id,label:data.label||id,provider:provider.id,source:provider.picker_label||provider.label||provider.id,family:data.picker_brand||family,text,tools,tags,verified:data.verified===true,recommended:data.recommended===true||['flagship','frontier','strong','strongest','best','recommended','premium','top'].includes(tier)||(provider.id===state.defaultProvider&&id===state.defaultModel)};}
function allModels(){const result=[];for(const p of state.providers){if(p.picker_unavailable)continue;const models=state.catalogs.get(p.id)??(!p.picker_filtered&&p.model?[{id:p.model}]:[]);const seen=new Set();for(const model of models){if(model.id&&!seen.has(model.id)){result.push(normalizeModel(model,p));seen.add(model.id);}}}return result;}
function matchesModel(row,id){return row.id===id||Object.values(row.effort_variants||{}).includes(id);}
function currentModel(){return allModels().find(m=>m.provider===state.provider&&matchesModel(m,state.model))||normalizeModel({id:state.model},selectedProvider()||{id:state.provider,label:state.provider});}
function composerMode(model=currentModel()){if(globalThis.MWTeam?.selection)return globalThis.MWTeam.selection()?'team':'full';return $('modeSelect')?.value==='team'?'team':'full';}
function modelCanUse(model,mode){return Boolean(model&&model.selectable!==false&&!String(model.id).includes('*')&&model.text!==false&&!(!['chat','team'].includes(mode)&&model.tools===false));}
function modelDisplayName(provider,model){
  const row=allModels().find(m=>m.provider===provider&&matchesModel(m,model));
  if(row)return row.label;
  return provider==='agy_cli'?String(model||'').replace(/^(gemini-.+|claude-.+)-(?:low|medium|high|xhigh|max)$/i,'$1'):model;
}
// MODEL_FREQUENCY_START local, per-origin accepted submissions (not token usage or successful replies).
// A new backend port is a new origin: do not imply these are account-wide/lifetime statistics.
const MODEL_FREQUENCY_STORAGE='model-workbench-model-frequency-v1';
const modelFrequencyRuns=new Set();
let modelFrequencyCache=null;
let globalModelFrequencyCache=null,modelFrequencyStatus='loading',modelFrequencyRequest=0;
function modelFrequencyKey(provider,model){return JSON.stringify([provider,model]);}
async function refreshModelFrequencies(){
  const request=++modelFrequencyRequest;modelFrequencyStatus='loading';
  try{const data=await api('/api/model-frequencies');if(request!==modelFrequencyRequest)return;
    if(!Array.isArray(data.entries))throw new Error('invalid frequency data');
    const counts=new Map();for(const entry of data.entries){if(!Array.isArray(entry)||entry.length!==3)continue;const [p,m,n]=entry;if(typeof p==='string'&&p&&typeof m==='string'&&m&&Number.isSafeInteger(n)&&n>0)counts.set(modelFrequencyKey(p,m),n);}
    globalModelFrequencyCache=counts;modelFrequencyStatus='global';
  }catch{if(request!==modelFrequencyRequest)return;globalModelFrequencyCache=null;modelFrequencyStatus='unavailable';}
  if($('modelDialog').open)renderModelCatalog();
}
function readModelFrequencies(){
  const counts=new Map();
  try{const saved=JSON.parse(localStorage.getItem(MODEL_FREQUENCY_STORAGE)||'null');
    if(saved?.version===1&&Array.isArray(saved.entries))for(const entry of saved.entries){
      if(!Array.isArray(entry)||entry.length!==3)continue;
      const [provider,model,count]=entry;
      if(typeof provider==='string'&&provider&&typeof model==='string'&&model&&Number.isSafeInteger(count)&&count>0)counts.set(modelFrequencyKey(provider,model),count);
    }
  }catch{} // Disabled storage, invalid JSON and quota errors must never block sending or picking.
  return counts;
}
function modelFrequencies(){if(!modelFrequencyCache)modelFrequencyCache=readModelFrequencies();return modelFrequencyCache;}
function modelFrequency(model){
  const counts=globalModelFrequencyCache||modelFrequencies();
  const ids=new Set([model.id,...Object.values(model.effort_variants||{})]);
  let sum=0;for(const id of ids)sum+=counts.get(modelFrequencyKey(model.provider,id))||0;
  return sum;
}
function recordModelSubmission(provider,model,runId){
  if(typeof runId!=='string'||!runId||typeof provider!=='string'||!provider||typeof model!=='string'||!model||modelFrequencyRuns.has(runId))return false;
  modelFrequencyRuns.add(runId);
  const counts=modelFrequencies();
  // Incorporate newer writes from another window, while retaining in-memory counts if storage failed.
  for(const [key,count] of readModelFrequencies())counts.set(key,Math.max(count,counts.get(key)||0));
  const key=modelFrequencyKey(provider,model);counts.set(key,Math.min(Number.MAX_SAFE_INTEGER,(counts.get(key)||0)+1));
  try{localStorage.setItem(MODEL_FREQUENCY_STORAGE,JSON.stringify({version:1,entries:[...counts].map(([key,count])=>[...JSON.parse(key),count])}));}catch{}
  return true;
}
function compareModelFrequency(a,b){
  return modelFrequency(b)-modelFrequency(a)||(a.picker_rank??Number.MAX_SAFE_INTEGER)-(b.picker_rank??Number.MAX_SAFE_INTEGER)||a.family.localeCompare(b.family)||a.label.localeCompare(b.label,undefined,{numeric:true})||a.provider.localeCompare(b.provider)||a.id.localeCompare(b.id);
}
// MODEL_FREQUENCY_END
// MODEL_KIND_START picker categories: workbench API / external CLI (own models) / CLI driven by a compatible workbench API (gateway)
const MODEL_KINDS=[['all','全部','所有模型'],['api','工作台 API','使用工作台工具'],['cli','外部 CLI','CLI 自带登录和模型'],['cli_api','CLI + 外部 API','CLI 使用已接入的 API']];
function sourceKind(p){if(!p)return 'api';if(p.kind==='cli'||p.kind==='cli_api')return p.kind;return String(p.protocol||'').startsWith('cli_')?'cli':'api';}
function eligiblePickerSource(p){return p.configured!==false&&!p.picker_unavailable&&(!p.picker_filtered||p.models?.length||p.models_loaded===false);}
function renderModelKindTabs(){const box=$('modelKindTabs');if(!box)return;const kinds=MODEL_KINDS;box.replaceChildren();for(const [kind,label,hint] of kinds){const count=state.providers.filter(p=>eligiblePickerSource(p)&&(kind==='all'||sourceKind(p)===kind)).length;const b=button(label,null,()=>{if(state.modelKind===kind)return;state.modelKind=kind;state.modelSource='';state.modelFamily='全部';populateSourceSelect($('modelSourceFilter'),true,kind==='all'?'':kind);$('modelSourceFilter').value='';renderModelCatalog();},'model-kind-tab'+(state.modelKind===kind?' active':''));b.append(el('span','model-kind-count',String(count)));b.title=hint+' · '+count+' 个来源';b.setAttribute('aria-pressed',String(state.modelKind===kind));box.append(b);}const note=$('modelKindNote');if(note){note.textContent=modelFrequencyStatus==='global'?'':modelFrequencyStatus==='loading'?'正在读取使用次数…':'使用次数读取失败，已改用本地排序';note.hidden=!note.textContent;}}
const cliCatalogLoads=new Map();
const catalogRequests=new Map();
function loadModelCatalog(p,refresh=false){
  const owner=p.api_source_id||p.id,previous=catalogRequests.get(owner);
  if(previous&&(!refresh||previous.refresh))return previous.promise;
  const query=new URLSearchParams({provider:owner});if(refresh)query.set('refresh','1');
  const request={refresh};
  catalogRequests.set(owner,request);
  request.promise=api('/api/models?'+query).then(data=>{
    if(!Array.isArray(data.models))throw new Error('模型目录响应格式无效。');
    if(catalogRequests.get(owner)!==request)return;
    for(const source of state.providers){
      if((source.api_source_id||source.id)!==owner)continue;
      const rows=data.source_catalogs?.[source.id]??data.models;
      const models=rows.map(m=>normalizeModel(m,source));
      source.models=rows;source.models_loaded=true;state.catalogs.set(source.id,models);
      if(source.picker_filtered&&rows.length)source.picker_unavailable=false;
      if(sourceKind(source)==='cli')source.model=(models.find(m=>m.default)||models.find(m=>m.id===source.model)||models[0])?.id||'';
    }
  }).finally(()=>{if(catalogRequests.get(owner)===request)catalogRequests.delete(owner);});
  return request.promise;
}
function ensureCliCatalog(p){
  if(!p||p.picker_unavailable||p.models_loaded||cliCatalogLoads.has(p.id))return;
  cliCatalogLoads.set(p.id,'loading');
  loadModelCatalog(p).catch(e=>{if(state.providers.includes(p))toast(p.label+' 模型列表获取失败：'+(e?.message||e));}).finally(()=>{
    if(!state.providers.includes(p))return;
    cliCatalogLoads.set(p.id,'done');if($('modelDialog').open)renderModelCatalog();renderProvider();
  });
}
// MODEL_KIND_END
function populateSourceSelect(select,allowAll=false,kind=''){const current=select.value;select.replaceChildren();if(allowAll){const o=el('option','','所有来源');o.value='';select.append(o);}for(const p of state.providers.filter(p=>(!allowAll||eligiblePickerSource(p))&&(!kind||sourceKind(p)===kind))){const o=el('option','',p.picker_label||p.label);o.value=p.id;select.append(o);}if([...select.options].some(o=>o.value===current))select.value=current;}
// SOURCE_HEALTH_START latest probe/actual-use outcome per source and model (GET /api/source-health).
// A newer success always replaces an older upstream-problem mark (see src/app/source_health.py).
let sourceHealthCache=null,sourceHealthRequest=0;
async function refreshSourceHealth(){
  const request=++sourceHealthRequest;
  try{const data=await api('/api/source-health');if(request!==sourceHealthRequest)return;
    const providers=data?.health?.providers;sourceHealthCache=providers&&typeof providers==='object'?providers:null;
  }catch{if(request!==sourceHealthRequest)return;sourceHealthCache=null;}
  if($('modelDialog').open)renderModelCatalog();
}
function sourceHealthAge(seconds){if(!Number.isFinite(seconds)||seconds<0)return '';if(seconds<90)return '刚刚';if(seconds<5400)return Math.round(seconds/60)+' 分钟前';if(seconds<172800)return Math.round(seconds/3600)+' 小时前';return Math.round(seconds/86400)+' 天前';}
function sourceHealthTag(model){
  const entry=sourceHealthCache?.[model.provider]?.models?.[model.id];if(!entry||!['healthy','problem','stale'].includes(entry.state))return null;
  const origin=entry.origin==='probe'?'连接测试':'实际使用',age=sourceHealthAge(entry.age_seconds);
  const tag=el('span','model-tag health-'+entry.state,String(entry.label||''));
  const lines=[(entry.state==='problem'?'最近一次上游调用异常':'最近一次结果')+'：'+origin+(age?' · '+age:'')];
  if(entry.state==='problem'){if(entry.http_status)lines.push('HTTP '+entry.http_status);if(entry.detail)lines.push(String(entry.detail));if(entry.streak>1)lines.push('连续 '+entry.streak+' 次');lines.push('之后任意一次成功调用或连接测试会清除此标记。');}
  tag.title=lines.join('\n');return tag;
}
// SOURCE_HEALTH_END
// CONTEXT_WINDOW_START flag models whose context window is the long-context assumption (GET /api/context-windows).
let contextWindowCache=null,contextWindowRequest=0;
async function refreshContextWindows(){
  const request=++contextWindowRequest;
  try{const data=await api('/api/context-windows');if(request!==contextWindowRequest)return;
    contextWindowCache=data&&typeof data.providers==='object'&&data.providers?data:null;
  }catch{if(request!==contextWindowRequest)return;contextWindowCache=null;}
  if($('modelDialog').open)renderModelCatalog();
}
function contextWindowTag(model){
  const entry=contextWindowCache?.providers?.[model.provider]?.[model.id];if(!entry||entry.source!=='assumed')return null;
  const k=Math.round((Number(entry.tokens)||0)/1000);
  const tag=el('span','model-tag window-assumed','窗口未登记');
  tag.title='没有登记这个模型的官方上下文窗口，按 '+k+'K 保守假定运行（偏小只会更早整理上下文）。\n知道实际窗口时，在「模型与来源 → 指定模型的参数与预算」里为它填写 context_window_tokens。';
  return tag;
}
// CONTEXT_WINDOW_END
let pickerSnapshotRequest=0;
async function refreshPickerSources(){
  const serial=++pickerSnapshotRequest, catalogsAtOpen=new Map(state.catalogs);
  const snapshot=await api('/api/bootstrap').catch(()=>null);
  if(serial!==pickerSnapshotRequest||!$('modelDialog').open||!Array.isArray(snapshot?.providers))return;
  const latestIds=new Set(snapshot.providers.map(source=>source.id));
  state.providers=state.providers.filter(source=>latestIds.has(source.id));
  for(const source of snapshot.providers){
    if(!Array.isArray(source.models)||catalogRequests.has(source.api_source_id||source.id)||catalogsAtOpen.get(source.id)!==state.catalogs.get(source.id))continue;
    const existing=state.providers.find(p=>p.id===source.id);
    if(existing)Object.assign(existing,source);else state.providers.push(source);
    state.catalogs.set(source.id,source.models.map(m=>normalizeModel(m,source)));
  }
  populateSourceSelect($('modelSourceFilter'),true,state.modelKind==='all'?'':state.modelKind);
  renderModelCatalog();
}
$('modelDetails')?.addEventListener('click',event=>{
  const btn=event.currentTarget;
  const expanded=btn.getAttribute('aria-pressed')!=='true';
  btn.setAttribute('aria-pressed',String(expanded));
  btn.textContent=expanded?'收起详情':'详情与测试';
});
function openModelPicker(){state.modelKind='all';state.modelSource='';state.modelFamily='全部';populateSourceSelect($('modelSourceFilter'),true);populateSourceSelect($('exactModelSource'));$('modelSourceFilter').value='';$('exactModelSource').value=state.provider;$('exactModelName').value='';const strict=state.providers.some(p=>p.picker_filtered);$('useExactModel').hidden=strict;$('exactModelTitle').textContent=strict?'按精确型号测试连接':'使用精确模型名称';$('modelSearch').value='';refreshModelFrequencies();refreshSourceHealth();refreshContextWindows();renderModelCatalog();renderModelDefault();$('modelDialog').showModal();if(strict)refreshPickerSources();setTimeout(()=>$('modelSearch').focus(),20);}
function renderModelCatalog(){
  const families=['全部',...new Set(allModels().map(m=>m.family).sort())];$('modelFamilyTabs').replaceChildren();for(const family of families){const b=button(family,null,()=>{state.modelFamily=family;renderModelCatalog();},'model-family-tab'+(state.modelFamily===family?' active':''));b.setAttribute('aria-pressed',String(state.modelFamily===family));$('modelFamilyTabs').append(b);}
  renderModelKindTabs();
  const kind=state.modelKind||'all',kindSources=state.providers.filter(p=>eligiblePickerSource(p)&&(kind==='all'||sourceKind(p)===kind));
  for(const p of kindSources)if(sourceKind(p)==='cli'&&(kind==='cli'||p.id===$('modelSourceFilter').value))ensureCliCatalog(p);
  const query=$('modelSearch').value.trim().toLowerCase(),source=$('modelSourceFilter').value;let models=allModels().filter(m=>modelCanUse(m,'full')&&kindSources.some(p=>p.id===m.provider)&&(!source||m.provider===source)&&(state.modelFamily==='全部'||m.family===state.modelFamily)&&(!query||[m.id,m.label,m.family,m.source].join(' ').toLowerCase().includes(query)));
  const setup=$('modelSetupLinks');setup.replaceChildren();for(const p of state.providers.filter(p=>!p.configured&&models.some(m=>m.provider===p.id))){setup.append(button('设置 '+p.label,null,()=>openProviderSettings(p.id),'model-configure-source'));}setup.hidden=!setup.childElementCount;
  models.sort(compareModelFrequency);
  const list=$('modelCatalog');list.replaceChildren();
  if(kind==='cli')for(const p of kindSources.filter(p=>!source||p.id===source)){const bar=el('div','model-cli-source');const info=el('div','model-cli-source-main');const loading=cliCatalogLoads.get(p.id)==='loading';info.append(el('strong','',p.picker_label||p.label),el('span','',loading?'正在运行 CLI 获取模型列表…':(state.catalogs.get(p.id)||[]).length+' 个模型 · 选用后才会启动 CLI'));bar.append(info,button('CLI 设置','settings',()=>guarded(()=>openCliSettings(p.id)),'secondary-button'));list.append(bar);}
  for(const model of models){const p=state.providers.find(p=>p.id===model.provider),canUse=modelCanUse(model,composerMode(model));
    const row=button('',null,()=>guarded(async()=>{if(!modelCanUse(model,composerMode(model)))return;$('modelDialog').close();await changeModel(model.provider,model.id);}),'model-option'+(!globalThis.MWTeam?.selection?.()&&state.provider===model.provider&&matchesModel(model,state.model)?' selected':''));row.disabled=!canUse||!p?.configured;row.title=!p?.configured?'请先连接这个模型来源':model.selectable===false||model.id.includes('*')?'此目录条目不可直接调用':!model.text?'此模型用于图像、音频等专门任务，暂不支持':model.tools===false&&composerMode(model)!=='chat'?'此模型仅支持纯聊天，请先切换模式':model.id;
    const badge=el('span','model-family-icon',model.family==='其他'?'M':model.family.charAt(0));const main=el('div','model-option-main');main.append(el('strong','',model.label),el('span','model-option-source',model.source));
    const flags=el('div','model-option-flags');const frequency=modelFrequency(model);if(frequency){const tag=el('span','model-tag frequency','提交 '+frequency+' 次');tag.title=modelFrequencyStatus==='global'?'所有项目保留的对话中已创建的模型回复次数，包含失败或取消；已删除的对话、委派和连接测试不计。':'当前浏览器地址的旧统计，跨项目统计尚未加载。';flags.append(tag);}if(state.defaultModelSource==='user'&&model.provider===state.defaultProvider&&model.id===state.defaultModel)flags.append(el('span','model-tag default','默认'));if(model.recommended)flags.append(el('span','model-tag recommended','推荐'));if(!model.text)flags.append(el('span','model-tag unavailable','专用模型 · 暂不支持'));else if(model.tools===false)flags.append(el('span','model-tag unavailable','仅聊天'));else if(model.tools===true)flags.append(el('span','model-tag',model.capability_source==='name_inference'?'工具待验证':'支持工具'));if(model.selectable===false||model.id.includes('*'))flags.append(el('span','model-tag unavailable','不可选择'));for(const tag of model.tags)flags.append(el('span','model-tag',tag));flags.append(el('span','model-tag '+(model.verified?'verified':'unverified'),model.verified?'调用已验证':'调用待验证'));const healthTag=p?.configured?sourceHealthTag(model):null;if(healthTag)flags.append(healthTag);const windowTag=model.text&&model.selectable!==false?contextWindowTag(model):null;if(windowTag)flags.append(windowTag);if(!p?.configured)flags.append(el('span','model-tag unavailable','未配置'));else if(model.text&&model.selectable!==false&&!model.id.includes('*'))flags.append(modelTestControl(model));row.append(badge,main,flags);list.append(row);
  }
  if(!models.length){const empty=el('div','model-empty');if(kind==='cli_api')empty.append(icon('open'),el('p','','还没有这类来源'),el('span','','在来源设置中选择 CLI 类型，再复用兼容的已登记 API；也可单独配置来源。'));else if(kind==='cli'&&!kindSources.length)empty.append(icon('search'),el('p','','本机没有检测到可用的 CLI'),el('span','','支持 Antigravity（agy）、Codex 与 Kimi 的原生登录入口；CLI + 外部 API 还包括 Claude Code 和 DSH。安装后刷新工作台。'));else if(kind==='cli'&&kindSources.some(p=>cliCatalogLoads.get(p.id)==='loading'))empty.append(icon('refresh'),el('p','','正在获取 CLI 模型列表'),el('span','','首次打开这一类时才会运行 CLI。'));else empty.append(icon('search'),el('p','','没有匹配的模型'),el('span','','可以更换关键词或刷新来源目录。'));list.append(empty);}
}
// MODEL_TEST_START upstream connection test next to each model option (POST /api/model/test)
const modelTests=new Map();
function modelTestKey(model){return model.provider+'\n'+model.id;}
function modelTestLabel(t){if(!t)return '测试连接';if(t.state==='running')return '测试中…';if(t.state==='ok')return '连通 '+(t.latency/1000).toFixed(1)+'s';return '失败 · 重测';}
function modelTestControl(model){const key=modelTestKey(model),t=modelTests.get(key);const c=el('span','model-test'+(t?' '+t.state:''),modelTestLabel(t));c.setAttribute('role','button');c.tabIndex=0;c.dataset.modelTest=key;c.title=t?.detail||'向上游发一条很短的请求，检查这个模型能否调用；不会创建对话或改配置';const go=e=>{e.preventDefault();e.stopPropagation();if(modelTests.get(key)?.state!=='running')testModel(model);};c.addEventListener('click',go);c.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' ')go(e);});return c;}
async function testModel(model){const key=modelTestKey(model),name=model.label||model.id;modelTests.set(key,{state:'running'});if($('modelDialog').open)renderModelCatalog();
  try{const r=(await api('/api/model/test',{provider:model.provider,model:model.id})).result||{};
    if(r.ok){const parts=['耗时 '+((r.latency_ms||0)/1000).toFixed(1)+' 秒'];if(r.returned_model&&r.returned_model!==model.id)parts.push('上游返回模型：'+r.returned_model);if(r.status==='incomplete')parts.push('输出被截断，但已连通');if(r.reply)parts.push('回复：'+r.reply);modelTests.set(key,{state:'ok',latency:r.latency_ms||0,detail:parts.join('\n')});toast(name+' 连通，'+parts[0]);}
    else{const detail=(r.error_type?r.error_type+'：':'')+(r.error||'未知错误');modelTests.set(key,{state:'fail',detail});toast(name+' 测试失败：'+(r.error||'未知错误'));}
  }catch(e){const detail=e?.message||String(e);modelTests.set(key,{state:'fail',detail});toast(name+' 测试失败：'+detail);}
  if($('modelDialog').open){
    const p=state.providers.find(item=>item.id===model.provider);
    if(p?.picker_filtered)await refreshPickerSources();
    renderModelCatalog();refreshSourceHealth();
  }return modelTests.get(key);}
$('testExactModel')?.addEventListener('click',()=>guarded(async()=>{const provider=$('exactModelSource').value,id=$('exactModelName').value.trim();if(!provider||!id)throw new Error('请先选择来源并填写精确模型名。');const b=$('testExactModel');b.disabled=true;b.textContent='测试中…';try{const t=await testModel({provider,id,label:id});b.textContent=t?.state==='ok'?'连通':'失败';b.title=t?.detail||'';}finally{b.disabled=false;setTimeout(()=>{b.textContent='测试';},4000);}}));
// MODEL_TEST_END
// CLI_SETTINGS_START schema-driven settings and per-CLI command capability catalog.
const cliPanel={provider:'',data:null,page:'settings',serial:0};
const cliCommandCache=new Map();
let nativeTerminal = null;
async function openNativeTerminal() {
  const provider = state.providers.find(p => p.id === cliPanel.provider);
  if (!provider || !state.project) throw new Error('请先选择项目和 CLI 来源。');
  const project = state.project;
  const model = await cliModelFor(provider);
  if (!$('cliDialog').open || $('cliTerminalDialog').open || project.id !== state.project?.id ||
      cliPanel.provider !== provider.id) return;
  const context = {project_id: project.id, provider: provider.id, model};
  if (state.provider === provider.id && state.effortCap?.mode === 'level') context.effort = currentEffort();
  nativeTerminal = {context, id: null};
  $('cliTerminalTitle').textContent = provider.label + ' · ' + model;
  $('cliTerminalStatus').textContent = '正在打开 ' + state.project.name + ' 的独立终端…';
  $('cliTerminalDialog').showModal();
  $('cliTerminalFrame').src = '/cli-terminal.html';
}
function nativeTerminalHost(frame) {
  const owner = nativeTerminal;
  if (!owner || frame !== $('cliTerminalFrame').contentWindow) return null;
  const active = () => nativeTerminal === owner && $('cliTerminalDialog').open;
  const finish = async () => {
    const id = owner.id;
    owner.id = null;
    if (id) await api('/api/cli/terminal', {action:'close', id}).catch(() => {});
  };
  owner.finish = finish;
  return {
    active, finish,
    status(message) { if (active()) $('cliTerminalStatus').textContent = message; },
    async start(cols, rows) {
      const opened = await api('/api/cli/terminal', {action:'start', ...owner.context, cols, rows});
      owner.id = opened.id;
      if (active()) {
        $('cliTerminalStatus').textContent = opened.note;
        return opened;
      }
      await finish();
      return false;
    },
    call(event) {
      if (!active() || !owner.id) return Promise.reject(new Error('终端已关闭。'));
      return api('/api/cli/terminal', {id:owner.id, ...event});
    }
  };
}
$('cliTerminalOpen')?.addEventListener('click', () => guarded(openNativeTerminal));
$('cliTerminalClose')?.addEventListener('click', () => $('cliTerminalDialog').close());
$('cliTerminalDialog')?.addEventListener('close', () => {
  const previous = nativeTerminal;
  nativeTerminal = null;
  previous?.finish?.();
  $('cliTerminalFrame').removeAttribute('src');
});
let cliCatalog={types:[],api_sources:[]},cliCatalogPromise=null;
async function loadCliCatalog(refresh=false){if(cliCatalogPromise&&!refresh)return cliCatalogPromise;cliCatalogPromise=api('/api/cli/catalog').then(data=>{cliCatalog={types:data.types||[],api_sources:data.api_sources||[]};return cliCatalog;}).catch(error=>{cliCatalogPromise=null;throw error;});return cliCatalogPromise;}
function cliSupportsInput(p){return typeof p?.supports_input==='boolean'?p.supports_input:sourceKind(p)!=='cli';}
function cliCommandName(command){return String(command?.name||'').replace(/^\//,'');}
function cliModeLabel(mode){return {host:'工作台操作',native:'CLI 原生',terminal:'终端专用',unsupported:'暂不支持'}[mode]||'能力未确认';}
async function openCliSettings(provider,page='settings'){provider=provider||state.provider;const p=state.providers.find(p=>p.id===provider);if(sourceKind(p)==='api')throw new Error('当前来源不是外部 CLI。');const serial=++cliPanel.serial,data=await api('/api/cli/options?'+new URLSearchParams({provider,chat_id:state.chat&&(!state.chat.provider||state.chat.provider===provider)?state.chat.id:''}));if(serial!==cliPanel.serial)return;if(provider!==cliPanel.provider||!$('cliDialog').open){$('cliPresets').open=false;$('cliTools').open=false;}cliPanel.provider=provider;cliPanel.data=data;cliPanel.page=page;if(Array.isArray(data.commands))cliCommandCache.set(provider,data.commands);renderCliSettings();$('cliInfoOutput').hidden=true;if(!$('cliDialog').open)$('cliDialog').showModal();}
function cliField(item,value){const wrap=el('label','cli-field'+(item.danger?' danger':'')+(item.type==='bool'?' cli-bool':''));const head=el('span','cli-field-head');wrap.append(head);let input;
  if(item.type==='bool'){input=el('input');input.type='checkbox';input.checked=value===true;head.append(input,el('span','cli-field-label',item.label));}
  else{head.append(el('span','cli-field-label',item.label));if(item.type==='select'){input=el('select','text-input');for(const [v,l] of item.choices||[]){const o=el('option','',l);o.value=v;input.append(o);}input.value=value??'';}else if(item.type==='lines'||item.type==='json'){input=el('textarea','text-input');input.rows=item.type==='json'?4:3;input.value=item.type==='lines'?(Array.isArray(value)?value:[]).join('\n'):(typeof value==='object'?JSON.stringify(value,null,2):value||'');}else{input=el('input','text-input');input.type=item.type==='int'?'number':'text';if(item.type==='int'){input.min=String(item.min);input.max=String(item.max);input.step='1';}input.value=value??'';}if(item.placeholder)input.placeholder=item.placeholder;wrap.append(input);}
  input.dataset.cliKey=item.key;input.dataset.cliType=item.type;wrap.title=[item.flag,item.hint].filter(Boolean).join(' · ');return wrap;}
function cliSettingsPage(page){cliPanel.page=page;const commands=page==='commands';$('cliSettingsPage').hidden=commands;$('cliCommandsPage').hidden=!commands;$('cliSettingsTab').setAttribute('aria-selected',String(!commands));$('cliCommandsTab').setAttribute('aria-selected',String(commands));$('cliSaveOptions').hidden=commands;}
function renderCliSettings(){
  const d=cliPanel.data;if(!d)return;
  $('cliDialogTitle').textContent=d.label+' 设置';
  $('cliDialogSub').textContent=d.available?'':'本机未找到此 CLI，仍可保存设置';
  $('cliDialogSub').hidden=!!d.available;$('cliDialogTitle').title=d.executable||'';
  const sources=$('cliSourceSelect');sources.replaceChildren();
  for(const p of state.providers.filter(p=>sourceKind(p)!=='api')){const option=el('option','',p.label);option.value=p.id;sources.append(option);}
  sources.value=cliPanel.provider;
  const terminal=$('cliTerminalOpen');terminal.textContent=d.cli_type==='dsh'?'打开 DSH':'打开终端';terminal.disabled=!d.available;
  const body=$('cliSettingsBody'),common=el('div','cli-common'),advanced=el('details','cli-advanced');
  const groups=new Map(),frequent=new Set(['effort','full_mode','sandbox','resume']);
  for(const item of d.schema||[]){
    const field=cliField(item,d.values?.[item.key]);
    if(frequent.has(item.key)){common.append(field);continue;}
    const group=item.group||'';
    if(!groups.has(group))groups.set(group,[]);
    groups.get(group).push(field);
  }
  body.replaceChildren(common);
  if(groups.size){
    advanced.append(el('summary','','更多选项'));
    for(const [group,fields] of groups){
      if(group)advanced.append(el('h3','cli-group-title',group));
      advanced.append(...fields);
    }
    body.append(advanced);
  }
  $('cliSessionInfo').textContent=d.conversation_id?'会话 '+d.conversation_id:'暂无会话';
  $('cliResetSession').disabled=!state.chat||(state.chat.provider&&state.chat.provider!==cliPanel.provider)||!d.conversation_id||state.runs.get(state.chat.id)?.status==='running';
  const info=$('cliInfoButtons');info.replaceChildren();
  for(const [what,label] of d.info||[])info.append(button(label,null,()=>guarded(()=>runCliInfo(what,label)),'caption-button'));
  const modes=d.mode_map;
  $('cliManagedNote').textContent=[d.executable,modes&&['聊天 '+(modes.chat||'默认'),'只读 '+(modes.read||'默认'),'完全访问 '+(modes.full||'默认')].join(' · '),
    d.managed_by_cli?.length?'CLI 管理 '+d.managed_by_cli.join('、'):''].filter(Boolean).join('\n');
  $('cliPresets').hidden=!d.defaults&&!d.profile;
  $('cliResetDefaults').hidden=!d.defaults;$('cliApplyProfile').hidden=!d.profile;
  $('cliApplyProfile').textContent=(d.profile?.label||'应用使用习惯')+'并保存';
  $('cliApplyProfile').title=d.profile?.description||'立即保存到此 CLI';
  renderCliCommands();cliSettingsPage(cliPanel.page);
}
function collectCliValues(){const values={};for(const input of $('cliSettingsBody').querySelectorAll('[data-cli-key]')){const key=input.dataset.cliKey,type=input.dataset.cliType;if(type==='bool')values[key]=input.checked;else if(type==='int'){const n=Number(input.value||0);if(!Number.isInteger(n))throw new Error('“'+key+'”需要填整数。');values[key]=n;}else if(type==='lines')values[key]=input.value.split(/\r?\n/).map(s=>s.trim()).filter(Boolean);else values[key]=input.value;}return values;}
async function saveCliSettings(){const control=$('cliSaveOptions');if(control.disabled)return;const values=collectCliValues();if(values.skip_permissions&&!cliPanel.data?.values?.skip_permissions&&!window.confirm('开启后，在工作台“完全访问”模式下，CLI 会不经审批执行命令、修改或删除文件。确定开启？'))return;control.disabled=true;try{const provider=cliPanel.provider,r=await api('/api/cli/options',{provider,values});if(cliPanel.provider===provider){cliPanel.data={...cliPanel.data,...r};renderCliSettings();}toast('CLI 设置已保存，下一轮生效');}finally{control.disabled=false;}}
function resetCliDefaults(){if(!cliPanel.data?.defaults)return;cliPanel.data={...cliPanel.data,values:{...cliPanel.data.defaults}};renderCliSettings();toast('已填入 CLI 默认值，点击保存后生效');}
async function applyCliProfile(){const control=$('cliApplyProfile');if(control.disabled)return;control.disabled=true;try{const provider=cliPanel.provider,r=await api('/api/cli/profile',{provider,apply:true});if(cliPanel.provider===provider){cliPanel.data={...cliPanel.data,...r};renderCliSettings();}toast('使用习惯已保存到此 CLI，下一轮生效');}finally{control.disabled=false;}}
async function runCliInfo(what,label){const provider=cliPanel.provider,out=$('cliInfoOutput');out.hidden=false;out.textContent=label+'：查询中…';const r=await api('/api/cli/info',{provider,what,project_id:state.project?.id,chat_id:state.chat?.provider===provider?state.chat.id:undefined});if(cliPanel.provider!==provider)return;out.textContent=label+(r.ok?'':'（失败）')+'\n'+(r.text||'');if(what==='models'&&r.ok){const p=state.providers.find(p=>p.id===provider);if(p){p.models_loaded=false;cliCatalogLoads.delete(p.id);}}}
async function resetCliSession(){if(!state.chat||(state.chat.provider&&state.chat.provider!==cliPanel.provider))return;await api('/api/cli/reset-session',{provider:cliPanel.provider,chat_id:state.chat.id});cliPanel.data.conversation_id=null;renderCliSettings();toast('本对话下一轮将开新的 CLI 会话');}
function renderCliCommands(){const list=$('cliCommandList'),query=String($('cliCommandSearch').value||'').trim().toLowerCase();list.replaceChildren();const commands=(cliPanel.data?.commands||[]).filter(c=>('/'+cliCommandName(c)+' '+c.label+' '+c.description).toLowerCase().includes(query));if(!commands.length){list.append(el('p','field-hint',query?'没有匹配的命令':'此 CLI 尚未提供命令目录。'));return;}for(const command of commands){const row=el('div','cli-command-row'),head=el('div','cli-command-head');head.append(el('code','','/'+cliCommandName(command)),el('strong','',command.label||''),el('span','cli-command-kind '+command.mode,cliModeLabel(command.mode)));row.append(head,el('p','field-hint',command.description||''));if(command.usage)row.append(el('code','cli-command-usage',command.usage));const pick=button(command.mode==='terminal'||command.mode==='unsupported'?'查看说明':'填入命令',null,()=>{if(['terminal','unsupported'].includes(command.mode)){const output=$('cliCommandOutput');output.hidden=false;output.textContent=(command.description||'')+(command.usage?'\n'+command.usage:'');return;}$('cliCommandInput').value='/'+cliCommandName(command)+(command.accepts_arguments?' ':'');$('cliCommandInput').focus();},'caption-button');row.append(pick);list.append(row);}}
function isMwMemoryCommand(text){return /^\/mw-(?:remember|notes|use)(?=\s|$)/i.test(String(text).trim());}
function parseCliCommand(text){const match=String(text).trim().match(/^\/([A-Za-z][\w-]*)(?:[ \t]+([^\r\n]*))?$/);return match?{name:match[1].toLowerCase(),arguments:match[2]||''}:null;}
async function cliCommandsFor(provider){if(cliCommandCache.has(provider))return cliCommandCache.get(provider);const data=await api('/api/cli/commands?'+new URLSearchParams({provider,chat_id:state.chat?.id||''}));const commands=data.commands||[];cliCommandCache.set(provider,commands);return commands;}
async function executeCliCommand(line,{provider=state.provider,fromComposer=false}={}){if(globalThis.MWTeam?.selectionBusy?.())return;const parsed=parseCliCommand(line);if(!parsed)throw new Error('请输入单行 /命令，可在后面填写参数。');if(fromComposer||parsed.name==='mw-use'){const draft=saveComposerDraft();if(draft.files.length||draft.attachments.length)throw new Error('CLI 命令请单独发送；先移除附件或本机路径引用。');}const p=state.providers.find(p=>p.id===provider);if(sourceKind(p)==='api')throw new Error('当前来源不是外部 CLI。');if(provider!==state.provider)throw new Error('先在模型选择器切换到此 CLI 来源，再执行会话命令。');const result=await api('/api/cli/command',{provider,chat_id:state.chat?.id||'',project_id:state.project?.id,model:state.model,command:parsed.name,arguments:parsed.arguments});const out=$('cliCommandOutput');out.hidden=false;out.textContent=result.text||'';
  if(result.action==='send'||result.action==='run_command'){if($('cliDialog').open)$('cliDialog').close();if(!fromComposer){$('promptInput').value=line;resizePrompt();}return sendMessage({skipCliCommand:true,commandPrompt:result.prompt||line,cliCommand:result.action==='run_command'?result.cli_command:undefined});}
  if(fromComposer&&$('promptInput').value.trim()===line.trim()){$('promptInput').value='';resizePrompt();}
  if(result.action==='open_settings')await openCliSettings(provider);else if(result.action==='open_models'){if($('cliDialog').open)$('cliDialog').close();if(result.model){state.model=result.model;if(state.chat){state.chat.effort='';draftSettingsChanged();await loadChat(state.chat.id);}else{state.effortDraft='';draftSettingsChanged();renderProvider();await loadMemories();}toast(result.text||'模型选择已更新');}else openModelPicker();}else if(result.action==='new_chat'){if($('cliDialog').open)$('cliDialog').close();const model=state.model;await newChat();if(!state.chat)await changeModel(provider,model);}else if(result.action==='stop'){if(state.runs.get(state.chat?.id)?.id===result.run_id)await stopRun();else{await api('/api/cancel',{run_id:result.run_id});await refreshActiveRuns();}toast('已请求停止当前任务');}else if(result.action==='reset_session'){if(cliPanel.provider===provider&&cliPanel.data){cliPanel.data.conversation_id=null;renderCliSettings();}toast(result.text||'下一轮将开新的 CLI 会话');}else if(result.action==='display'){if(fromComposer||result.settings_changed===true||result.session_changed===true){await openCliSettings(provider,'commands');out.hidden=false;out.textContent=result.text||'命令已完成';}}else throw new Error('CLI 命令返回了尚不支持的操作。');return result;}
let cliSuggestionSerial=0;
async function renderCliSuggestions(){const box=$('cliCommandSuggestions');if(!box)return;const serial=++cliSuggestionSerial,provider=state.provider,value=$('promptInput').value;box.replaceChildren();box.hidden=true;if(sourceKind(selectedProvider())==='api'||!/^\/[A-Za-z\w-]*$/.test(value)||state.runs.has(state.chat?.id))return;try{const commands=await cliCommandsFor(provider);if(serial!==cliSuggestionSerial||state.provider!==provider||$('promptInput').value!==value)return;const matches=commands.filter(c=>('/'+cliCommandName(c)).startsWith(value.toLowerCase())).slice(0,8);for(const c of matches){const b=button('/'+cliCommandName(c)+' · '+(c.label||'')+' · '+cliModeLabel(c.mode),null,()=>{if(['terminal','unsupported'].includes(c.mode)){guarded(()=>openCliSettings(provider,'commands'));return;}$('promptInput').value='/'+cliCommandName(c)+(c.accepts_arguments?' ':'');resizePrompt();box.hidden=true;$('promptInput').focus();},'cli-command-suggestion');box.append(b);}box.hidden=!matches.length;}catch(error){if(serial===cliSuggestionSerial){box.append(el('span','field-hint','命令目录暂不可用：'+error.message));box.hidden=false;}}}
// CLI sessions created in the terminal -> ordinary workbench chats.
// Only agy enumerates unbound external sessions. Other adapters resume MW bindings.
function cliSources(){return state.providers.filter(p=>p.protocol==='cli_agy'&&p.configured!==false);}
function renderCliSessionsTrigger(){const b=$('openCliSessions');if(b){b.hidden=!cliSources().length;b.title='导入 agy 的外部终端会话';}}
async function cliModelFor(p){if(state.provider===p.id&&state.model)return state.model;if(!p.model||p.models_loaded===false)await loadModelCatalog(p);const model=p.model||state.catalogs.get(p.id)?.[0]?.id;if(!model)throw new Error(p.label+' 没有可用模型（可能未登录）。');return model;}
async function openCliSessions(){if(!state.project){openProjectDialog();return;}const list=$('cliSessionsList');list.replaceChildren(el('div','model-empty','正在读取…'));if(!$('cliSessionsDialog').open)$('cliSessionsDialog').showModal();const rows=[];for(const p of cliSources()){const data=await api('/api/cli/conversations?'+new URLSearchParams({provider:p.id}));for(const item of data.items||[])rows.push({p,item});}list.replaceChildren();
  if(!rows.length){list.append(el('div','model-empty','暂无可导入的 agy 会话'));return;}
  for(const {p,item} of rows){const row=el('div','cli-session-item');const main=el('div','cli-session-main');main.append(el('strong','',item.title),el('span','cli-session-meta',[p.label,(item.updated_at||'').replace('T',' ').slice(0,16),item.workspace].filter(Boolean).join(' · ')));if(item.preview&&item.preview!==item.title)main.append(el('span','cli-session-preview',item.preview));row.append(main,button('导入',null,()=>guarded(()=>importCliSession(p,item)),'caption-button'));list.append(row);}}
async function importCliSession(p,item){const model=await cliModelFor(p);const {chat}=await api('/api/cli/import',{provider:p.id,model,conversation_id:item.conversation_id,project_id:state.project.id});$('cliSessionsDialog').close();await refreshChats(state.project.id);await loadChat(chat.id);toast('已放进左栏：'+chat.title);}
$('openCliSessions')?.addEventListener('click',()=>guarded(openCliSessions));
$('cliSaveOptions')?.addEventListener('click',()=>guarded(saveCliSettings));$('cliResetSession')?.addEventListener('click',()=>guarded(resetCliSession));
$('cliSourceSelect')?.addEventListener('change',()=>guarded(()=>openCliSettings($('cliSourceSelect').value,cliPanel.page)));$('cliSettingsTab')?.addEventListener('click',()=>cliSettingsPage('settings'));$('cliCommandsTab')?.addEventListener('click',()=>cliSettingsPage('commands'));$('cliResetDefaults')?.addEventListener('click',resetCliDefaults);$('cliApplyProfile')?.addEventListener('click',()=>guarded(applyCliProfile));$('cliCommandSearch')?.addEventListener('input',renderCliCommands);$('cliExecuteCommand')?.addEventListener('click',()=>guarded(()=>executeCliCommand($('cliCommandInput').value,{provider:cliPanel.provider})));$('cliCommandInput')?.addEventListener('keydown',event=>{if(event.key==='Enter'){event.preventDefault();guarded(()=>executeCliCommand($('cliCommandInput').value,{provider:cliPanel.provider}));}});$('cliAddSource')?.addEventListener('click',()=>guarded(async()=>{$('cliDialog').close();openProviderSettings();editProvider();await loadCliCatalog(true);renderCliProviderBinding();$('providerProtocol').value=cliCatalog.types.find(t=>t.api_protocols?.length)?.protocol||'cli_claude';renderCliProviderBinding();}));$('cliCommandsButton')?.addEventListener('click',()=>guarded(()=>openCliSettings(state.provider,'commands')));$('promptInput')?.addEventListener('input',()=>{renderCliSuggestions();});
// CLI_SETTINGS_END
function renderModelDefault(){const user=state.defaultModelSource==='user'&&state.defaultModel,p=selectedProvider();$('modelDefaultInfo').textContent=user?'新对话默认：'+(modelDisplayName(state.defaultProvider,state.defaultModel)||state.defaultModel)+' · '+providerLabel(state.defaultProvider):'新对话沿用当前模型';const same=user&&state.provider===state.defaultProvider&&state.model===state.defaultModel;$('setDefaultModel').disabled=same||!p?.configured||!state.model||state.model.includes('*');$('setDefaultModel').title=same?'当前模型已是默认':!p?.configured?'请先连接这个模型来源':'把 '+(modelDisplayName(state.provider,state.model)||state.model||'当前模型')+' 设为新对话默认';$('clearDefaultModel').hidden=!user;
  if(excludedFromDefaults(p?.id)){
    $('setDefaultModel').disabled=true;
    $('setDefaultModel').title='此来源已排除自动选择，可在设置 → 常规调整。';
    $('modelDefaultInfo').textContent='此来源仅供手动选择，下次新对话不会沿用。';
  }
  if(globalThis.MWTeam?.selection?.()){$('setDefaultModel').disabled=true;$('setDefaultModel').title='请先选择普通模型，再设置新对话默认模型';$('modelDefaultInfo').textContent='选用模型后将退出项目托管，已有任务记录会保留。';}}
async function saveDefaultModel(provider,model){const {default:d}=await api('/api/default-model',{provider,model});state.defaultProvider=d.provider||'';state.defaultModel=d.model||'';state.defaultModelSource=d.source||'auto';renderModelDefault();if($('modelDialog').open)renderModelCatalog();return d;}
async function refreshCatalog(){
  const source=$('modelSourceFilter').value,kind=state.modelKind||'all';
  const providers=state.providers.filter(p=>(kind==='all'||sourceKind(p)===kind)&&(!source||p.id===source)&&p.configured);
  if(!providers.length)throw new Error('请先配置一个可用的模型来源。');
  const button=$('refreshModelCatalog');button.disabled=true;button.lastChild.textContent=' 获取中';
  try{
    const results=await Promise.allSettled(providers.map(p=>loadModelCatalog(p,true)));
    const failures=results.filter(r=>r.status==='rejected'),successes=results.length-failures.length;
    renderModelCatalog();renderProvider();
    toast(successes?'已更新 '+successes+' 个来源'+(failures.length?'，'+failures.length+' 个刷新失败，已保留原目录':''):'目录刷新失败，已保留原目录：'+(failures[0].reason?.message||'请重试'));
  }finally{button.disabled=false;button.lastChild.textContent='刷新';}
}
// The draft belongs to one source edit. A missing field follows the source;
// a model can also explicitly pin the built-in value even if its source changes.
const harnessFields={
  style:{id:'providerHarnessStyle',options:{
    balanced:['均衡','需求有留白时先区分要求和假设，低成本、可逆的细节先做。'],
    autonomous:['自主','适合能自行规划的模型。给出目标和约束，减少步骤提示。'],
    guided:['引导','适合容易漏步骤的模型。多步任务逐项看工具结果，失败后复查。'],
    classic:['原有提示','沿用原有提示，其他三项仍按当前选择执行。']}},
  steering:{id:'providerHarnessSteering',options:{
    immediate:['优先纠偏','先处理新补充，暂缓尚未开始的修改等操作。已开始的操作不会撤销。'],
    next_step:['下一步处理','当前步骤继续执行，下一步再处理补充。']}},
  verification:{id:'providerHarnessVerification',options:{
    targeted:['相关核验提醒','完全访问下，修改后提醒核对受影响的结果。'],
    off:['关闭提醒','关闭写后提醒，任务本身要求的核验仍需完成。'],
    classic:['原有提醒','沿用原有写后核验提醒。']}},
  readback:{id:'providerHarnessReadback',options:{
    adaptive:['按进展判断','限制重复读取同一位置。新补充会重置计数，取得新证据后可继续任务。'],
    advisory:['只提醒','重复回读时给出提示，允许继续查看。'],
    classic:['原有限制','沿用原有的重复回读限制。']}}
};
const harnessBuiltin={style:'balanced',steering:'immediate',verification:'targeted',readback:'adaptive'};
const harnessClassic={style:'classic',steering:'next_step',verification:'classic',readback:'classic'};
function harnessTarget(){
  if($('providerHarnessScope').value==='source')return '';
  const id=$('providerHarnessModel').value;
  return id&&id===id.trim()&&!/[\x00-\x1f*]/.test(id)&&[...id].length<=256?id:null;
}
function renderProviderHarness(refreshList=true){
  const draft=state.providerHarness;
  if(!draft||$('providerHarness').hidden)return;
  const id=harnessTarget(),model=id!=='',invalid=id===null;
  const base={...harnessBuiltin,...draft.default},override=draft.models.get(id)||{};
  const count=draft.models.size;
  const summary=Object.keys(base).every(key=>base[key]===harnessClassic[key])?'原有方式':
    ['steering','verification','readback'].some(key=>base[key]!==harnessBuiltin[key])?'自定义':harnessFields.style.options[base.style][0];
  $('providerHarnessSummary').textContent=summary+(count?' · '+count+' 个模型单独设置':'');
  $('providerHarnessModelField').hidden=!model;
  $('providerHarnessTarget').hidden=!invalid;
  $('providerHarnessTarget').textContent=invalid?'输入精确模型名，不含通配符或首尾空格。':'';
  $('providerHarnessBuiltin').textContent=model?'固定为内置设置':'恢复内置设置';
  if(refreshList&&model){
    const provider=state.providers.find(row=>row.id===state.providerEditingId);
    const catalog=state.catalogs?.get(provider?.id)||provider?.models||[];
    const ids=new Set([...draft.models.keys(),$('providerDefaultModel').value.trim(),
      ...(state.provider===provider?.id?[state.model]:[]),...catalog.map(row=>typeof row==='string'?row:row.id)]);
    const list=$('providerHarnessList');list.replaceChildren();
    for(const name of ids)if(name)list.append(new Option(draft.models.has(name)?'已单独设置':'',name));
  }
  for(const [key,field] of Object.entries(harnessFields)){
    const select=$(field.id),choice=model?override[key]||'':base[key];
    select.replaceChildren();select.disabled=invalid;
    if(model)select.append(new Option('继承 · '+field.options[base[key]][0],''));
    for(const [value,[label]] of Object.entries(field.options))select.append(new Option(label,value));
    select.value=choice;
    select.title=field.options[choice||base[key]][1];
  }
  $('providerHarnessInherit').hidden=!model;
  $('providerHarnessInherit').disabled=!draft.models.has(id);
  $('providerHarnessBuiltin').disabled=invalid;
  $('providerHarnessClassic').disabled=invalid;
}
function changeProviderHarness(preset,field){
  const id=harnessTarget(),draft=state.providerHarness;
  if(id===null)return;
  const current=id?draft.models.get(id):draft.default;
  const next={...(field?current:preset)};
  if(field){
    const value=$(harnessFields[field].id).value;
    if(!value||(!id&&value===harnessBuiltin[field]))delete next[field];else next[field]=value;
  }
  if(!id)draft.default=preset===harnessBuiltin?{}:next;
  else if(Object.keys(next).length)draft.models.set(id,next);
  else draft.models.delete(id);
  if(!field)$('providerHarnessReset').open=false;
  renderProviderHarness();
}
$('providerHarnessScope').addEventListener('change',()=>renderProviderHarness());
$('providerHarnessModel').addEventListener('input',()=>renderProviderHarness(false));
$('providerHarnessModel').addEventListener('keydown',event=>{if(event.key==='Enter')event.preventDefault();});
$('providerDefaultModel').addEventListener('change',()=>renderProviderHarness());
for(const [key,field] of Object.entries(harnessFields))$(field.id).addEventListener('change',()=>changeProviderHarness(null,key));
$('providerHarnessInherit').addEventListener('click',()=>changeProviderHarness({}));
$('providerHarnessBuiltin').addEventListener('click',()=>changeProviderHarness(harnessBuiltin));
$('providerHarnessClassic').addEventListener('click',()=>changeProviderHarness(harnessClassic));

$('providerCompact')?.addEventListener('change',event=>editProvider(event.target.value));
function renderProviderList(){
  const compact=$('providerCompact');
  compact.replaceChildren();
  const option=(value,label)=>{
    const item=el('option','',label);
    item.value=value;
    item.selected=value===(state.providerEditingId||'');
    compact.append(item);
  };
  if(!state.providerEditingId)option('','新增来源');
  $('providerList').replaceChildren();
  for(const p of state.providers){
    option(p.id,p.label+(p.configured?'':' · 待配置'));
    const b=button('',null,()=>editProvider(p.id),'provider-source-row'+(state.providerEditingId===p.id?' active':''));b.append(el('strong','',p.label),el('span','',(p.vendor||'自定义来源')+' · '+(p.readonly?'内置 · 只读':p.configured?'已配置':'待配置')));$('providerList').append(b);}}
function editProvider(id=null){state.providerEditVersion++;const p=state.providers.find(p=>p.id===id);
  const sameSource=Boolean(p&&state.providerEditingId===p.id&&$('providerDialog').open);
  state.providerEditingId=p?.id||null;
  $('providerTemplateField').hidden=Boolean(p);
  $('providerIdentity').hidden=Boolean(p?.readonly);
  $('providerConnection').hidden=Boolean(p?.readonly);
  $('saveProvider').hidden=Boolean(p?.readonly);
  if(!sameSource){
    $('providerConnection').open=!p?.configured;
    $('providerHarness').open=Boolean(p?.configured);
    $('providerHarnessReset').open=false;
  }

  state.providerHarness={default:{...p?.harness?.default},models:new Map(Object.entries(p?.harness?.models||{}))};
  $('providerHarnessScope').value='source';$('providerHarnessModel').value='';$('providerHarnessList').replaceChildren();
  $('providerTemplate').value='custom';$('providerTemplate').disabled=Boolean(p);$('providerName').value=p?.label||'';$('providerVendor').value=p?.vendor||'';$('providerEndpoint').value=p?.base_url||'';$('providerProtocol').value=p?.protocol||'chat_completions';$('providerPromptCache').value=p?.prompt_cache||'off';renderProviderPromptCache();$('providerTokenGroup').value=p?.group||'';$('providerDefaultModel').value=p?.model||'';$('providerUserAgent').value=p?.user_agent||'';$('providerTimeoutEnabled').checked=(p?.timeout_seconds??0)>0;$('providerTimeout').value=(p?.timeout_seconds??0)>0?p.timeout_seconds:120;renderProviderTimeout();$('providerMaxOutput').value=String(p?.max_output_tokens??0);$('providerContextChars').value=String(p?.context_chars??0);$('providerModelOptions').value=JSON.stringify(p?.options||{},null,2);$('providerModelOverrides').value=JSON.stringify(p?.model_overrides||{},null,2);$('providerContextWindow').value=String(p?.context_window_tokens??0);$('providerRetryCount').value=String(p?.retry_count??3);$('providerRetryInterval').value=String(p?.retry_interval_seconds??5);$('providerQuotaMonthly').value=String(p?.quota_estimate?.monthly_usd??0);$('providerQuotaResetDay').value=String(p?.quota_estimate?.reset_day??1);$('providerQuotaGrant').value=String(p?.quota_estimate?.grant_usd??0);$('providerQuotaGrantDate').value=p?.quota_estimate?.grant_date||'';$('providerApiKey').value='';$('providerKeyState').textContent=p?.configured?'已保存 · 留空保持':'尚未保存';$('providerApiKey').required=!p?.configured;$('saveProvider').textContent=p?.readonly?'内置来源，不能修改':p?'保存修改':'添加来源';$('saveProvider').disabled=Boolean(p?.readonly);if($('deleteProvider'))$('deleteProvider').hidden=!p||Boolean(p?.readonly);$('providerDialog').querySelector('.dialog-error')?.remove();$('providerAuthMode').value=p?.auth?.mode==='kimi_cli'?'kimi_cli':'bearer';$('providerApiSource').value=p?.api_source_id||'';$('providerCliApiProtocol').value=p?.cli_api_protocol||'';if(typeof renderCliProviderBinding==='function')renderCliProviderBinding(p?.protocol,p?.api_source_id,p?.cli_api_protocol);renderProviderAuth();renderProviderTemplateHint();renderProviderList();}
function openProviderSettings(id=null){if($('modelDialog').open)$('modelDialog').close();editProvider(id||selectedProvider()?.id||state.providers[0]?.id);$('providerDialog').showModal();$('providerList').querySelector('.active')?.scrollIntoView({block:'nearest',inline:'nearest'});const version=state.providerEditVersion;loadCliCatalog(true).then(()=>{populateCliProtocols();if(version===state.providerEditVersion){const p=state.providers.find(p=>p.id===state.providerEditingId);renderCliProviderBinding(p?.protocol,p?.api_source_id,p?.cli_api_protocol);}}).catch(error=>{if(version===state.providerEditVersion){$('providerCliHint').textContent='CLI 类型目录暂不可用：'+error.message;$('providerCliHint').hidden=false;}});}
// CLI provider bindings reuse a registered API without exposing or copying its key.
function populateCliProtocols(){const select=$('providerProtocol');for(const type of cliCatalog.types||[]){if(!(type.api_protocols||[]).length||[...select.options].some(o=>o.value===type.protocol))continue;const option=el('option','',type.label+' CLI');option.value=type.protocol;select.append(option);}}
function renderCliProviderBinding(wantedProtocol,wantedSource,wantedWire){const protocolSelect=$('providerProtocol'),before=wantedProtocol||protocolSelect.value;populateCliProtocols();if(before)protocolSelect.value=before;const protocol=protocolSelect.value||wantedProtocol||'',type=(cliCatalog.types||[]).find(t=>t.protocol===protocol),isCli=protocol.startsWith('cli_'),allowed=type?.api_protocols||(protocol==='cli_claude'?['anthropic']:[]);$('providerCliBinding').hidden=!isCli;$('providerAdvanced').hidden=isCli;$('providerHarness').hidden=isCli;renderProviderHarness();$('providerOpenCliSettings').hidden=!isCli||!state.providerEditingId;
  const select=$('providerApiSource'),selected=wantedSource??select.value;select.replaceChildren();const independent=el('option','','单独填写 API 地址与密钥');independent.value='';select.append(independent);for(const source of cliCatalog.api_sources||[]){if(!allowed.includes(source.protocol))continue;const option=el('option','',source.label+' · '+source.protocol);option.value=source.id;select.append(option);}select.value=[...select.options].some(o=>o.value===selected)?selected:'';
  const wire=$('providerCliApiProtocol'),chosen=wantedWire||wire.value;wire.replaceChildren();for(const value of allowed){const option=el('option','',value==='anthropic'?'Anthropic':value==='responses'?'OpenAI Responses':'OpenAI Chat Completions');option.value=value;wire.append(option);}wire.value=allowed.includes(chosen)?chosen:(allowed[0]||'');wire.disabled=Boolean(select.value);const source=(cliCatalog.api_sources||[]).find(p=>p.id===select.value);if(source)wire.value=source.protocol;
  const bound=isCli&&Boolean(source);$('providerTransport').hidden=bound;for(const id of ['providerEndpoint','providerTokenGroup','providerApiKey','providerUserAgent'])$(id).disabled=bound;$('providerEndpoint').required=!bound;$('providerKeyField').hidden=bound;$('providerEndpointField').hidden=bound;$('providerCliApiProtocolField').hidden=!isCli;$('providerCliHint').hidden=!isCli;$('providerCliHint').textContent=bound?'复用已有来源的地址与密钥。':'模型与工具由所选 CLI 管理。';$('providerApiKey').value='';
  const models=$('providerModelList');models.replaceChildren();for(const raw of source?.models||[]){const model=typeof raw==='string'?raw:raw.id||raw.model;if(!model)continue;const option=el('option');option.value=model;option.label=typeof raw==='object'?(raw.label||model):model;models.append(option);}renderProviderAuth();}
function selectCliApiSource(){const source=(cliCatalog.api_sources||[]).find(p=>p.id===$('providerApiSource').value);renderCliProviderBinding();if(source){$('providerDefaultModel').value=source.model||'';if(!$('providerName').value.trim())$('providerName').value=(cliCatalog.types.find(t=>t.protocol===$('providerProtocol').value)?.label||'CLI')+' · '+source.label;}}
$('providerOpenCliSettings')?.addEventListener('click',()=>guarded(async()=>{const provider=state.providerEditingId;if(!provider)return;$('providerDialog').close();await openCliSettings(provider);}));$('providerApiSource')?.addEventListener('change',selectCliApiSource);$('providerCliApiProtocol')?.addEventListener('change',()=>renderCliProviderBinding());
function renderProviderTimeout(){const enabled=$('providerTimeoutEnabled').checked;$('providerTimeoutFields').hidden=!enabled;$('providerTimeout').disabled=!enabled;$('providerTimeout').required=enabled;$('providerTimeoutHint').textContent=enabled?'可设 1–600 秒。':'不限时，可随时点击停止。';}
function defaultPromptCache(protocol){return protocol==='anthropic'?'anthropic_5m':'off';}
function renderProviderPromptCache(){const allowed=$('providerProtocol').value==='anthropic',select=$('providerPromptCache');select.disabled=!allowed;if(!allowed||!['off','anthropic_5m','anthropic_1h'].includes(select.value))select.value='off';$('providerPromptCacheHint').textContent=allowed?'显式缓存需来源支持。':'';}
$('providerTimeoutEnabled').addEventListener('change',renderProviderTimeout);
$('providerForm').addEventListener('invalid',event=>{
  for(let box=event.target.closest('details');box;box=box.parentElement?.closest('details'))box.open=true;
},true);
// Deleting a source removes its entry and saved key; chats that used it stay and need another source to continue.
async function deleteProviderSource(){const id=state.providerEditingId,p=state.providers.find(x=>x.id===id);if(!p||p.readonly)return;
  const users=state.providers.filter(x=>x.api_source_id===id).map(x=>x.label);if(users.length)throw new Error('这些 CLI 来源复用了它：'+users.join('、')+'。请先删除或改绑它们。');
  if(!window.confirm('删除来源「'+p.label+'」？\n会同时删除本机保存的密钥；用过它的对话仍保留，但要换个来源才能继续发送。'))return;
  await api('/api/providers/delete',{id});await bootstrap();if(state.providerEditingId===id)editProvider(null);else renderProviderList();toast('已删除来源「'+p.label+'」');}
async function submitProvider(){
  if($('saveProvider').disabled)return;const sourceId=state.providerEditingId,editVersion=state.providerEditVersion,keyInput=$('providerApiKey');
  const timeoutEnabled=$('providerTimeoutEnabled').checked,timeout=timeoutEnabled?$('providerTimeout').valueAsNumber:0;if(timeoutEnabled&&(!Number.isFinite(timeout)||timeout<1||timeout>600))throw new Error('模型响应等待上限须为 1 到 600 秒。');const maxOutputRaw=$('providerMaxOutput').value.trim(),maxOutput=maxOutputRaw===''?0:Number(maxOutputRaw);if(!Number.isInteger(maxOutput)||(maxOutput!==0&&(maxOutput<1024||maxOutput>131072)))throw new Error('单次回复长度上限须为 0（自动）或 1024 到 131072 的整数。');const contextRaw=$('providerContextChars').value.trim(),contextChars=contextRaw===''?0:Number(contextRaw);if(!Number.isInteger(contextChars)||(contextChars!==0&&(contextChars<20000||contextChars>1000000)))throw new Error('上下文预算须为 0（自动）或 20000 到 1000000 的整数。');const retryCount=Number($('providerRetryCount').value.trim()||'3'),retryInterval=Number($('providerRetryInterval').value.trim()||'5');if(!Number.isInteger(retryCount)||retryCount<0||retryCount>10)throw new Error('自动重试次数须为 0 到 10 的整数。');if(!Number.isFinite(retryInterval)||retryInterval<1||retryInterval>300)throw new Error('重试间隔须为 1 到 300 秒。');
  const quotaMonthly=Number($('providerQuotaMonthly').value.trim()||'0'),quotaResetDay=Number($('providerQuotaResetDay').value.trim()||'1'),quotaGrant=Number($('providerQuotaGrant').value.trim()||'0'),quotaGrantDate=$('providerQuotaGrantDate').value.trim();if(!Number.isFinite(quotaMonthly)||quotaMonthly<0||quotaMonthly>100000)throw new Error('每月额度须为 0 到 100000 美元。');if(!Number.isInteger(quotaResetDay)||quotaResetDay<1||quotaResetDay>28)throw new Error('额度刷新日须为 1 到 28 的整数。');if(!Number.isFinite(quotaGrant)||quotaGrant<0||quotaGrant>100000)throw new Error('一次性额度须为 0 到 100000 美元。');if(quotaMonthly>0&&quotaGrant>0)throw new Error('额度估算只能选每月或一次性其中一种。');if(quotaGrant>0&&quotaGrantDate&&!/^\d{4}-\d{2}-\d{2}$/.test(quotaGrantDate))throw new Error('一次性额度起始日期须为 YYYY-MM-DD。');
  function readObject(id,label){let value;try{value=JSON.parse($(id).value.trim()||'{}');}catch{throw new Error(label+'须为有效 JSON 对象。');}if(!value||typeof value!=='object'||Array.isArray(value))throw new Error(label+'须为 JSON 对象。');return value;}
  const modelOptions=readObject('providerModelOptions','模型参数'),modelOverrides=readObject('providerModelOverrides','指定模型参数'),contextWindow=Number($('providerContextWindow').value.trim()||'0');if(!Number.isInteger(contextWindow)||contextWindow<0||contextWindow>10000000)throw new Error('模型窗口须为 0 到 10000000 的整数。');
  const mode=$('providerAuthMode').value,codeEndpoint=isKimiCodeEndpoint($('providerEndpoint').value)&&$('providerProtocol').value==='chat_completions',previous=state.providers.find(p=>p.id===sourceId);if(mode==='kimi_cli'&&!codeEndpoint)throw new Error('本机 Kimi CLI 登录只能连接官方 Kimi Code 地址。');
  const isCli=$('providerProtocol').value.startsWith('cli_'),apiSource=isCli?String($('providerApiSource').value||''):'';
  const body={...(sourceId?{id:sourceId}:{}),...(isCli?{api_source_id:apiSource,cli_api_protocol:$('providerCliApiProtocol').value||($('providerProtocol').value==='cli_claude'?'anthropic':'')}:{}),label:$('providerName').value.trim(),vendor:$('providerVendor').value.trim()||'custom',group:$('providerTokenGroup').value.trim(),base_url:$('providerEndpoint').value.trim(),protocol:$('providerProtocol').value,model:$('providerDefaultModel').value.trim(),timeout_seconds:timeout,max_output_tokens:maxOutput,context_chars:contextChars,options:modelOptions,model_overrides:modelOverrides,context_window_tokens:contextWindow,prompt_cache:$('providerProtocol').value==='anthropic'?$('providerPromptCache').value:'off',retry_count:retryCount,retry_interval_seconds:retryInterval,quota_estimate:quotaGrant>0?{grant_usd:quotaGrant,grant_date:quotaGrantDate||new Date().toISOString().slice(0,10)}:quotaMonthly>0?{monthly_usd:quotaMonthly,reset_day:quotaResetDay}:{},...($('providerUserAgent').value.trim()?{user_agent:$('providerUserAgent').value.trim()}:{}),...(codeEndpoint||previous?.auth?.mode==='kimi_cli'?{auth:{mode}}:{}),...(mode==='kimi_cli'||apiSource?{}:{key:keyInput.value.trim()})};
  if(!isCli&&state.providerHarness){
    const {default:defaults,models}=state.providerHarness;
    // Send {} when cleared. The settings endpoint merges omitted fields with the previous record.
    body.harness={...(Object.keys(defaults).length?{default:{...defaults}}:{}),...(models.size?{models:Object.fromEntries(models)}:{})};
  }
  $('saveProvider').disabled=true;
  try{const result=await api('/api/providers',body);if(editVersion===state.providerEditVersion)keyInput.value='';body.key='';await bootstrap();const createdId=result.provider?.id||result.id||sourceId;if(editVersion===state.providerEditVersion)editProvider(createdId||state.providers.find(p=>p.label===body.label)?.id);else renderProviderList();toast('模型来源已保存');}
  finally{body.key='';$('saveProvider').disabled=false;}
}
async function loadMemoryHistory(){if(!state.project)return;const version=++state.memoryHistoryVersion,key=modelKey(),scope=state.memoryScope;const list=$('memoryRevisionList');list.replaceChildren(el('p','history-loading','正在读取记录…'));const data=await api('/api/memory/history?'+new URLSearchParams({...scopePayload(),scope}));if(version!==state.memoryHistoryVersion||key!==modelKey()||scope!==state.memoryScope)return;const revisions=data.revisions||[];list.replaceChildren();$('memoryHistoryCount').textContent=revisions.length?String(revisions.length):'';if(!revisions.length){list.append(el('p','history-loading','还没有修改记录。'));return;}for(const revision of revisions){const item=el('details','memory-revision');const summary=el('summary'),title=el('span','revision-title',revision.reason||({agent:'模型自动更新',user:'手动修改',restore:'恢复历史版本'}[revision.actor])||'记忆更新');const time=new Date(revision.created_at);summary.append(title,el('span','revision-time',Number.isNaN(time.getTime())?'':time.toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'})));const content=el('pre','revision-content',revision.content||'（空记忆）');const restore=button('恢复这次内容',null,()=>guarded(()=>restoreMemory(revision,key,scope)),'secondary-button');item.append(summary,content,restore);list.append(item);}}
async function restoreMemory(revision,key,scope){if(!window.confirm('恢复这次记录的内容？'+(state.memoryDirty?'当前未保存的编辑将被替换。':'这次恢复也会保留在历史中。')))return;const savedDraft=draftKey(),text=$('memoryEditor').value;const task=state.memoryMutation.catch(()=>{}).then(()=>api('/api/memory/restore',{revision_id:revision.id}));state.memoryMutation=task.catch(()=>{});await task;if(state.memoryDrafts.get(savedDraft)===text)state.memoryDrafts.delete(savedDraft);if(key===modelKey()&&scope===state.memoryScope){state.memoryVersion++;await loadMemories();}toast('已恢复这次记忆内容');}
if($('deleteProvider'))$('deleteProvider').addEventListener('click',()=>guarded(deleteProviderSource));$('modelPickerTrigger').addEventListener('click',openModelPicker);$('setDefaultModel').addEventListener('click',()=>guarded(async()=>{if(globalThis.MWTeam?.selection?.())return;await saveDefaultModel(state.provider,state.model);toast('已设为新对话默认模型');}));$('clearDefaultModel').addEventListener('click',()=>guarded(async()=>{await saveDefaultModel('','');toast('已取消默认模型，新对话沿用当前选择');}));$('modelSearch').addEventListener('input',renderModelCatalog);$('modelSourceFilter').addEventListener('change',()=>{state.modelSource=$('modelSourceFilter').value;renderModelCatalog();});$('refreshModelCatalog').addEventListener('click',()=>guarded(refreshCatalog));$('manageProviders').addEventListener('click',()=>openProviderSettings(state.modelSource||state.provider));$('addProvider').addEventListener('click',()=>{editProvider();$('providerName').focus();});$('providerForm').addEventListener('submit',e=>{e.preventDefault();guarded(submitProvider);});$('providerDialog').addEventListener('close',()=>$('providerApiKey').value='');$('useExactModel').addEventListener('click',()=>guarded(async()=>{const provider=$('exactModelSource').value,model=$('exactModelName').value.trim();if(!model)throw new Error('请填写精确模型名称。');const p=state.providers.find(p=>p.id===provider);if(!p?.configured)throw new Error('请先配置此来源的密钥。');const normalized=p.picker_filtered?allModels().find(row=>row.provider===p.id&&row.id===model):normalizeModel({id:model},p);if(!modelCanUse(normalized,composerMode(normalized)))throw new Error('此模型暂不支持当前模式。');$('modelDialog').close();await changeModel(provider,model);}));
$('memoryHistory').addEventListener('toggle',()=>{if($('memoryHistory').open)guarded(loadMemoryHistory);if($('longMemorySection').open)loadLongMemory();});
$('projectEditDirectory').addEventListener('input',e=>{e.target.title=e.target.value;});
$('pickProjectEditDirectory').addEventListener('click',()=>guarded(async()=>{
  await pick('folder','projectEditDirectory');
  const directory=$('projectEditDirectory');
  directory.title=directory.value;
  directory.scrollLeft=directory.scrollWidth;
}));
$('projectRenameForm').addEventListener('submit',async e=>{
  e.preventDefault();
  const dialog=$('projectRenameDialog'),save=e.currentTarget.querySelector('[type="submit"]');
  const directory=$('projectEditDirectory'),kind=$('projectKind').value;
  const changes={id:state.projectRenameId,name:$('projectRenameInput').value.trim(),kind,
    parent_project_id:kind==='auxiliary'?($('projectParent').value||null):null};
  dialog.querySelector('.dialog-error')?.remove();
  if(directory.value.trim()!==directory.defaultValue){
    if(!state.projectPathEdit){
      showDialogError(dialog,'当前后台无法修改工作区文件夹，请关闭并重新打开工作台。');
      return;
    }
    changes.path=directory.value.trim();
    changes.expected_path=directory.defaultValue;
  }
  save.disabled=true;
  try{
    await api('/api/project/update',changes);
  }catch(error){
    showDialogError(dialog,error.message);
    return;
  }finally{save.disabled=false;}
  dialog.close();
  await guarded(async()=>{
    await bootstrap();
    if($('projectOrganizerDialog').open)renderProjectOrganizer();
    toast('项目设置已更新');
  });
});


const sourceTemplates={
  openai:{label:'OpenAI',vendor:'OpenAI',url:'https://api.openai.com/v1',protocol:'responses'},
  anthropic:{label:'Anthropic',vendor:'Anthropic',url:'https://api.anthropic.com/v1',protocol:'anthropic'},
  google:{label:'Google AI Studio · Gemini',vendor:'Google',url:'https://generativelanguage.googleapis.com/v1beta/openai',protocol:'chat_completions',model:'gemini-4-hydrogen'},
  deepseek:{label:'DeepSeek',vendor:'DeepSeek',url:'https://api.deepseek.com/v1',protocol:'chat_completions',model:'deepseek-flash'},
  moonshot:{label:'Moonshot / Kimi 开放平台',vendor:'Moonshot',url:'https://api.moonshot.cn/v1',protocol:'chat_completions',model:'kimi-k3'},
  kimi_code:{label:'Kimi Code 订阅',vendor:'Kimi Code',url:'https://api.kimi.com/coding/v1',protocol:'chat_completions',model:'k3',auth:'kimi_cli'},
  router4_max:{label:'4Router · Claude Code（ClaudeMax）',vendor:'4Router',url:'https://4router.net',protocol:'cli_claude',model:'claude-opus-5',group:'ClaudeMax'},
  router4_sale:{label:'4Router · Claude Code（ccMax-sale）',vendor:'4Router',url:'https://4router.net',protocol:'cli_claude',model:'claude-opus-5',group:'ccMax-sale'},
  xai:{label:'xAI',vendor:'xAI',url:'https://api.x.ai/v1',protocol:'responses'},
  openrouter:{label:'OpenRouter',vendor:'OpenRouter',url:'https://openrouter.ai/api/v1',protocol:'chat_completions'}
};
function isKimiCodeEndpoint(value){try{const u=new URL(String(value).trim());return u.origin==='https://api.kimi.com'&&u.pathname.replace(/\/+$/,'')==='/coding/v1'&&!u.username&&!u.password&&!u.search&&!u.hash;}catch{return false;}}
function renderProviderAuth(){const inherited=String($('providerProtocol').value||'').startsWith('cli_')&&Boolean($('providerApiSource').value);if(inherited){$('providerAuthField').hidden=true;$('providerAuthMode').value='bearer';$('providerApiKey').disabled=true;$('providerApiKey').required=false;$('providerApiKey').value='';$('providerKeyState').textContent='复用已登记 API 来源';return;}const allowed=isKimiCodeEndpoint($('providerEndpoint').value)&&$('providerProtocol').value==='chat_completions',p=state.providers.find(p=>p.id===state.providerEditingId);$('providerAuthField').hidden=!allowed;if(!allowed)$('providerAuthMode').value='bearer';const cli=allowed&&$('providerAuthMode').value==='kimi_cli',stored=p?.has_key??Boolean(p?.configured&&p?.auth?.mode!=='kimi_cli');$('providerApiKey').disabled=cli;$('providerApiKey').required=!cli&&!stored;if(cli)$('providerApiKey').value='';$('providerApiKey').placeholder=cli?'通过本机 Kimi CLI 登录，无需填写':'已保存时留空保留原密钥';$('providerKeyState').textContent=cli?'无需填写 · 使用本机登录':stored?'已保存 · 留空保持':'尚未保存';}
function deepSeekProfileOptions(endpoint,protocol){
  if(!/^https:\/\/api\.deepseek\.com(?::443)?(?:\/(?:v1|anthropic(?:\/v1)?))?\/*$/i.test(endpoint))return null;
  let url;try{url=new URL(endpoint);}catch{return null;}
  if(url.protocol!=='https:'||url.hostname!=='api.deepseek.com'||url.port||url.username||url.password||url.search||url.hash)return null;
  const path=url.pathname.replace(/\/+$/,'');
  if(protocol==='anthropic'&&['/anthropic','/anthropic/v1'].includes(path))return {thinking:{type:'enabled'},output_config:{effort:'high'}};
  if(!['','/v1'].includes(path))return null;
  if(protocol==='chat_completions')return {thinking:{type:'enabled'},reasoning_effort:'high'};
  if(protocol==='responses')return {reasoning:{effort:'high'}};
  return null;
}
function applyDeepSeekProfile(){
  const options=deepSeekProfileOptions($('providerEndpoint').value.trim(),$('providerProtocol').value);
  if(!options)throw new Error('推荐参数仅用于官方 DeepSeek API 地址及对应协议。');
  let profiles;try{profiles=JSON.parse($('providerModelOverrides').value||'{}');}catch{throw new Error('指定模型配置不是有效 JSON，请先修正。');}
  if(!profiles||typeof profiles!=='object'||Array.isArray(profiles))throw new Error('指定模型配置须为 JSON 对象。');
  const previous=profiles['deepseek-flash']??{};
  if(!previous||typeof previous!=='object'||Array.isArray(previous)||previous.options!==undefined&&(!previous.options||typeof previous.options!=='object'||Array.isArray(previous.options)))throw new Error('deepseek-flash 的现有配置格式无效。');
  profiles['deepseek-flash']={...previous,context_window_tokens:1000000,options:{...previous.options,...options}};
  $('providerModelOverrides').value=JSON.stringify(profiles,null,2);
  toast('已填入 Flash 推荐参数，保存来源后生效。');
}
function renderProviderTemplateHint(preset=null){
  const endpoint=$('providerEndpoint').value.trim(),hint=$('providerTemplateHint');
  let detail='';
  if(isKimiCodeEndpoint(endpoint))detail=$('providerAuthMode').value==='kimi_cli'?'复用本机 Kimi CLI 登录。':'与 Moonshot 开放平台密钥不通用。';
  else if(/^https:\/\/api\.moonshot\.(?:cn|ai)(?:\/|$)/i.test(endpoint))detail='与 Kimi Code 密钥不通用。';
  hint.textContent=[preset?'尚未配置 · 调用未验证':'',detail].filter(Boolean).join('  ');
  hint.hidden=!hint.textContent;
  $('deepseekProfile').hidden=!deepSeekProfileOptions(endpoint,$('providerProtocol').value);
}
$('applyDeepseekProfile').addEventListener('click',()=>guarded(applyDeepSeekProfile));
$('providerTemplate').addEventListener('change',()=>{const preset=sourceTemplates[$('providerTemplate').value];if(state.providerEditingId)return;$('providerApiKey').value='';if(preset){$('providerName').value=preset.label;$('providerVendor').value=preset.vendor;$('providerEndpoint').value=preset.url;$('providerProtocol').value=preset.protocol;$('providerDefaultModel').value=preset.model||'';$('providerTokenGroup').value=preset.group||'';$('providerUserAgent').value='';$('providerAuthMode').value=preset.auth||'bearer';}$('providerPromptCache').value=defaultPromptCache($('providerProtocol').value);renderProviderPromptCache();renderCliProviderBinding();renderProviderAuth();renderProviderTemplateHint(preset);});
$('providerAuthMode').addEventListener('change',()=>{renderProviderAuth();renderProviderTemplateHint(sourceTemplates[$('providerTemplate').value]);});
$('providerEndpoint').addEventListener('input',()=>{renderProviderAuth();renderProviderTemplateHint();});
$('providerProtocol').addEventListener('change',()=>{$('providerPromptCache').value=defaultPromptCache($('providerProtocol').value);renderProviderPromptCache();renderCliProviderBinding();renderProviderAuth();renderProviderTemplateHint();});

const pluginState={plugins:null,busy:false,pending:null,error:'',connectionsLoaded:false};
const pluginTabs=Array.from($('pluginTabs').querySelectorAll('[role="tab"]'));
function showPluginTab(tab){
  for(const item of pluginTabs){
    const active=item===tab;
    item.tabIndex=active?0:-1;
    item.setAttribute('aria-selected',String(active));
    $(item.getAttribute('aria-controls')).hidden=!active;
  }
  clearTimeout(extensionState.timer);
  if(tab===$('connectionsTab')){
    loadExtensions();
    if(!pluginState.connectionsLoaded){
      pluginState.connectionsLoaded=true;
      loadToolServices();
      loadBilibiliAuth();
    }
  }
}
pluginTabs.forEach((tab,index)=>{
  tab.addEventListener('click',()=>showPluginTab(tab));
  tab.addEventListener('keydown',event=>{
    const n=pluginTabs.length;
    const next={ArrowLeft:(index+n-1)%n,ArrowRight:(index+1)%n,Home:0,End:n-1}[event.key];
    if(next===undefined)return;
    event.preventDefault();
    showPluginTab(pluginTabs[next]);
    pluginTabs[next].focus();
  });
});
function renderPlugins(){
  const list=$('pluginsList'),services=$('desktopServices');
  list.replaceChildren();services.replaceChildren();
  $('refreshPlugins').disabled=pluginState.busy;$('pluginsError').textContent=pluginState.error;$('pluginsError').hidden=!pluginState.error;
  for(const plugin of pluginState.plugins||[]){
    const row=el('section','plugin-row');row.dataset.pluginId=plugin.id;const main=el('div','plugin-main'),heading=el('div','plugin-heading'),pending=pluginState.pending?.id===plugin.id;
    // The previous backend exposed the two desktop switches without a category.
    const desktop=plugin.category==='service'||(!plugin.category&&['selection_ai','snip_ai'].includes(plugin.id));
    const unreadable=desktop&&(!plugin.available||typeof plugin.running!=='boolean'||typeof plugin.enabled!=='boolean');
    const unavailable=!plugin.available||unreadable;
    const active=plugin.enabled&&(!desktop||plugin.running);
    const label=pending?'保存中…':unavailable?'暂不可用':!plugin.enabled?'已关闭':desktop?(plugin.running?'运行中':'未启动'):'已启用';
    heading.append(el('h3','',plugin.name||plugin.id),el('span','plugin-status'+(unavailable?' unavailable':active?' enabled':''),label));
    main.append(heading);
    if(plugin.description)heading.title=plugin.description;
    const shortcut={snip_ai:'Win+Shift+S → AI → 框选',selection_ai:'选中文字 → 右键或 Ctrl+Alt+Q'}[plugin.id];
    if(desktop&&shortcut)main.append(el('p','plugin-description',shortcut));
    if(plugin.id==='composition'){
      const help=el('details','plugin-help');
      help.append(el('summary','','作曲用法与命令'),el('p','plugin-description','可以从一个写法问题或已有乐句开始。需要可编辑谱面时，说明想保留的材料、想改变的听感和段落位置。'));
      const prompt='我有一个 E–G–A 的上行动机。希望前四小节像一个没有问出口的问题，后四小节认得出同一动机，但终于说完。请比较两种结尾，解释旋律、低音和节奏怎样配合，选一种写成可编辑谱面，并指出句尾哪一拍值得调整。';
      help.append(button('复制示例请求','copy',()=>guarded(()=>copyText(prompt)),'secondary-button'),
                  el('p','plugin-description','终端用 fuuko-compose guide --topic craft 查分阶段流程，--topic instruments 查本机与补充音源，--topic preferences 查通用与单曲偏好。全部命令见 fuuko-compose --help。'));
      main.append(help);
    }
    if(plugin.id==='composition_live'){
      const help=el('details','plugin-help');
      help.append(el('summary','','编辑当前工程'),el('p','plugin-description','在 REAPER 动作列表运行 TwelveTake - MIDI Bridge.lua。用 fuuko-compose live inspect 找片段和音符，live native 查轨道、包络等原生操作。命令见 fuuko-compose live --help。'));
      main.append(help);
    }
    if(desktop){
      const glyph=icon(plugin.id==='snip_ai'?'snip_ai':plugin.id==='selection_ai'?'selection_ai':'plugins');
      glyph.setAttribute('aria-hidden','true');row.append(glyph);
      if(unreadable)main.append(el('p','plugin-detail',(!plugin.available&&plugin.status)||'无法读取'+plugin.name+' 状态，请刷新后重试。'));
    }else{
      if(typeof plugin.status==='string'&&plugin.status&&!['enabled','disabled','available','unavailable','ready','可用','已启用','已关闭'].includes(plugin.status))main.append(el('p','plugin-detail',plugin.status));
    }
    const toggle=el('input','plugin-toggle');toggle.type='checkbox';toggle.setAttribute('role','switch');toggle.setAttribute('aria-label','启用'+(plugin.name||plugin.id));
    main.id='pluginInfo-'+plugin.id;toggle.setAttribute('aria-describedby',main.id);
    toggle.checked=pending?pluginState.pending.enabled:Boolean(plugin.enabled);toggle.disabled=pluginState.busy||unreadable;
    toggle.addEventListener('change',()=>setPluginEnabled(plugin.id,toggle.checked));row.append(main,toggle);(desktop?services:list).append(row);
  }
  for(const target of [services,list]){
    if(target.childElementCount)continue;
    const empty=target===services?'本机暂未安装可管理的桌面服务。':'暂无可用的 AI 工具。';
    target.append(el('p','plugins-empty',pluginState.plugins?empty:pluginState.busy?'正在读取插件状态…':'暂时无法读取插件，请刷新重试。'));
  }
}
function acceptPlugins(data){if(!Array.isArray(data.plugins))throw new Error('插件状态返回无效，请刷新重试。');pluginState.plugins=data.plugins;}
async function loadPlugins(){if(pluginState.busy)return;pluginState.busy=true;pluginState.error='';renderPlugins();try{acceptPlugins(await api('/api/plugins'));}catch(error){pluginState.error=error.message||'插件状态读取失败。';}finally{pluginState.busy=false;renderPlugins();}}
async function setPluginEnabled(id,enabled){
  if(pluginState.busy)return;
  pluginState.busy=true;pluginState.pending={id,enabled};pluginState.error='';renderPlugins();
  try{acceptPlugins(await api('/api/plugins',{id,enabled}));}
  catch(error){pluginState.error=error.message||'插件设置未保存，请重试。';}
  finally{
    pluginState.busy=false;pluginState.pending=null;renderPlugins();
    const main=$('pluginInfo-'+id);
    if($('pluginsDialog').open&&!main?.closest('[hidden]')&&document.activeElement===document.body)
      main?.parentElement.querySelector('.plugin-toggle')?.focus({preventScroll:true});
  }
}
function openPlugins(){
  pluginState.connectionsLoaded=false;
  for(const section of $('connectionsPanel').querySelectorAll('details'))section.open=false;
  showPluginTab($('servicesTab'));
  $('pluginsDialog').showModal();
  $('servicesTab').focus();
  for(const panel of $('pluginsDialog').querySelectorAll('.plugin-panel'))panel.scrollTop=0;
  loadPlugins();
}

$('refreshPlugins').addEventListener('click',()=>{
  if($('connectionsPanel').hidden)loadPlugins();
  else{loadExtensions();loadToolServices();loadBilibiliAuth();}
});

const longMemoryState={version:0,noteVersion:0,noteContext:null,noteItem:null,searchTimer:null};
function longMemoryContext(){return {project_id:state.project?.id||'',provider:state.provider,model:state.model};}
function longMemoryContextKey(context=longMemoryContext()){return [context.project_id,context.provider,context.model].join('|');}
function longMemoryTime(value){const date=new Date(value);return Number.isNaN(date.getTime())?'':date.toLocaleDateString('zh-CN',{year:'numeric',month:'numeric',day:'numeric'});}
function canEditMemory(item){return !item.archived && !['superseded','retracted'].includes(item.status);}
function memoryStatusLabel(item){
  if(item.status==='candidate'&&item.requires_confirmation)return '待你确认';
  if(item.status==='active' && item.effective_active===false)return '当前未生效';
  return ({candidate:'暂缓生效',active:'有效',stale:'已失效',superseded:'已替代',retracted:'已撤回'}[item.status])||'有效';
}
async function loadLongMemory(){
  if(!state.project)return;const context=longMemoryContext(),key=longMemoryContextKey(context),version=++longMemoryState.version,list=$('longMemoryList');list.replaceChildren(el('p','history-loading','正在检索…'));
  // The legacy archive query uses status=active with archived=true and returns
  // both withdrawn and superseded notes. Display it as all archived states.
  const archived=$('longMemoryArchived').checked;
  try{const data=await api('/api/long-memory?'+new URLSearchParams({...context,q:$('longMemorySearch').value.trim(),limit:'20',archived:String(archived),status:archived?'active':$('longMemoryStatus').value}));if(version!==longMemoryState.version||key!==longMemoryContextKey())return;
    const counts=data.counts||{};$('longMemoryCount').textContent=archived?'已归档条目':Number.isFinite(counts.notes)&&Number.isFinite(counts.archive_messages)?counts.notes+' 条记忆 · '+counts.archive_messages+' 条历史':'';list.replaceChildren();
    for(const item of data.items||[]){const row=el('details','long-memory-item');row.dataset.memoryId=item.id;const summary=el('summary'),title=el('strong','',item.title||'未命名记录'),meta=el('span','long-memory-meta');meta.append(el('span','long-memory-kind',item.kind==='note'?'长期条目':'历史片段'),el('span','',({model:'模型私有',project:'项目共用',global:'全局共用'}[item.scope])||'当前项目'));if(item.kind==='note')meta.append(el('span','long-memory-kind',memoryStatusLabel(item)));if(item.managed_by==='auto')meta.append(el('span','long-memory-kind','后台整理'));summary.append(title,meta);row.append(summary);
      if(item.excerpt)row.append(el('p','long-memory-excerpt',item.excerpt));const source=[item.provider?providerLabel(item.provider):'',item.model||'',longMemoryTime(item.updated_at)].filter(Boolean).join(' · ');if(source)summary.append(el('span','long-memory-source',source));
      const body=el('div','long-memory-body');row.append(body);let loaded=false;row.addEventListener('toggle',async()=>{if(!row.open||loaded)return;loaded=true;body.replaceChildren(el('p','history-loading','正在读取原文…'));try{const detail=await api('/api/long-memory/item?'+new URLSearchParams({...context,id:item.id}));if(key!==longMemoryContextKey()||version!==longMemoryState.version)return;const full=detail.item||item;body.replaceChildren(el('pre','long-memory-content',full.content||'（空记录）'));const actions=el('div','long-memory-actions');if(item.chat_id)actions.append(button('打开来源对话','chat',()=>guarded(()=>loadChat(item.chat_id)),'caption-button'));if(item.kind==='note'&&canEditMemory(full)){actions.append(button('编辑','edit',()=>openLongMemoryNote(full,context),'caption-button'));const action=button('归档','archive',()=>guarded(async()=>{action.disabled=true;try{await api('/api/long-memory/archive',{...context,id:item.id,archived:true});if(key===longMemoryContextKey())await loadLongMemory();toast('长期条目已归档');}finally{action.disabled=false;}}),'caption-button');actions.append(action);}body.append(actions);if(item.kind==='note'&&typeof appendMemoryLifecycle==='function')appendMemoryLifecycle(body,full,context,()=>key===longMemoryContextKey()&&version===longMemoryState.version);if(item.kind==='note')body.append(noteRevisions(full,context,key,version));}catch(error){loaded=false;body.replaceChildren(el('p','long-memory-error',error.message||'原文读取失败，请收起后重试。'));}});list.append(row);
    }if(!list.childElementCount)list.append(el('p','history-loading',$('longMemorySearch').value.trim()?'没有找到匹配记录。':archived?'没有已归档的长期条目。':'还没有可检索的跨会话记忆。'));
  }catch(error){if(version!==longMemoryState.version||key!==longMemoryContextKey())return;list.replaceChildren(el('p','long-memory-error',error.message||'记忆检索失败。'),button('重试',null,loadLongMemory,'secondary-button'));}
}
function openLongMemoryNote(item=null,context=longMemoryContext()){if(!state.project)return;longMemoryState.noteVersion++;longMemoryState.noteContext={...context};longMemoryState.noteItem=item?{id:item.id,scope:item.scope,revision:item.revision}:null;$('longMemoryNoteTitle').textContent=item?'编辑长期条目':'新增长期条目';$('longMemoryTitle').value=item?.title||'';$('longMemoryContent').value=item?.content||'';$('longMemoryScope').value=item?.scope||state.memoryScope;$('longMemoryScope').disabled=!!item;$('longMemoryTitle').disabled=false;$('longMemoryContent').disabled=false;$('saveLongMemory').disabled=false;if(typeof fillMemoryMetadata==='function')fillMemoryMetadata(item);$('longMemoryNoteDialog').showModal();$('longMemoryTitle').focus();}
async function saveLongMemoryNote(){if($('saveLongMemory').disabled)return;const version=longMemoryState.noteVersion,context={...longMemoryState.noteContext},item=longMemoryState.noteItem,body={...context,scope:item?.scope||$('longMemoryScope').value,title:$('longMemoryTitle').value.trim(),content:$('longMemoryContent').value.trim(),reason:item?'用户手动编辑':'用户手动添加',...(item?{note_id:item.id,expected_revision:item.revision}:{}),...(typeof readMemoryMetadata==='function'?{metadata:readMemoryMetadata()}:{})};if(!body.title||!body.content)throw new Error('请填写标题和内容。');$('saveLongMemory').disabled=true;$('longMemoryTitle').disabled=true;$('longMemoryContent').disabled=true;$('longMemoryScope').disabled=true;try{await api('/api/long-memory/note',body);if(version===longMemoryState.noteVersion)$('longMemoryNoteDialog').close();if(longMemoryContextKey(context)===longMemoryContextKey())await loadLongMemory();toast('长期条目已保存');}finally{if(version===longMemoryState.noteVersion){$('saveLongMemory').disabled=false;$('longMemoryTitle').disabled=false;$('longMemoryContent').disabled=false;$('longMemoryScope').disabled=!!item;}}}
$('longMemorySection').addEventListener('toggle',()=>{if($('longMemorySection').open)loadLongMemory();});$('longMemorySearch').addEventListener('input',()=>{clearTimeout(longMemoryState.searchTimer);longMemoryState.searchTimer=setTimeout(loadLongMemory,250);});$('longMemorySearch').addEventListener('keydown',event=>{if(event.key==='Enter'){event.preventDefault();clearTimeout(longMemoryState.searchTimer);loadLongMemory();}});$('longMemoryStatus').addEventListener('change',()=>loadLongMemory());
$('longMemoryArchived').addEventListener('change',()=>{
  clearTimeout(longMemoryState.searchTimer);
  const status=$('longMemoryStatus'), archived=$('longMemoryArchived').checked;
  if(archived)status.dataset.previous=status.value;
  status.value=archived?'all':(status.dataset.previous||'active');
  status.disabled=archived;
  loadLongMemory();
});
$('newLongMemory').addEventListener('click',()=>openLongMemoryNote());$('longMemoryNoteForm').addEventListener('submit',event=>{event.preventDefault();guarded(saveLongMemoryNote);});
const autoMemoryState={data:null,busy:false,error:'',timer:null,pending:null};
function renderAutoMemory(){
  const data=autoMemoryState.data,settings={...data?.settings,...autoMemoryState.pending},busy=autoMemoryState.busy;
  $('autoMemoryEnabled').checked=!!settings.auto_enabled;$('semanticMemoryEnabled').checked=!!settings.semantic_enabled;
  $('confirmSharedNotes').checked=!!settings.confirm_shared_notes;
  for(const id of ['autoMemoryEnabled','semanticMemoryEnabled','confirmSharedNotes','runAutoMemory'])$(id).disabled=busy||!data;
  $('runAutoMemory').disabled=busy||!data||!!data.running||!!data.queued;
  $('autoMemorySummary').textContent=data?.running?'正在整理':data?.queued?'等待空闲':data?(settings.auto_enabled?'已开启':'已关闭'):'暂未读取';
  const held=data?.awaiting_confirmation||0, pending=Math.max(0,(data?.pending_notes||0)-held);
  $('autoMemoryUsage').textContent=data?'今日 '+(data.calls_today||0)+' 次'+(settings.auto_enabled?' · 空闲 '+settings.idle_seconds+' 秒后整理':'')
    +(held?' · 全部项目共 '+held+' 条共享记忆待你确认。':'')
    +(pending?' '+pending+' 条记忆暂缓生效。复核通过即采用，更新满 '+(data.settle_hours||72)+' 小时仍未通过时尝试撤回。':''):'';
  const semantic=data?.semantic||{};$('semanticMemoryStatus').textContent=!data||!settings.semantic_enabled||semantic.available?'':'语义检索不可用，已改用关键词。'+(semantic.reason?' '+semantic.reason:'');
  $('autoMemoryError').textContent=autoMemoryState.error;$('autoMemoryError').hidden=!autoMemoryState.error;
  const jobs=$('autoMemoryJobList');jobs.replaceChildren();for(const job of data?.jobs||[]){const row=el('div','auto-memory-job'),status=({queued:'等待整理',running:'正在整理',complete:'已完成',completed:'已完成',failed:'整理失败',interrupted:'已中断',skipped:'已跳过',cancelled:'已取消'}[job.status])||job.status||'已记录';row.append(el('p','auto-memory-job-title',status+' · '+(job.title||job.model||'记忆整理')),el('p','auto-memory-job-note',[(job.finished_at||job.created_at)?longMemoryTime(job.finished_at||job.created_at):'',Array.isArray(job.changes)?job.changes.length+' 项更新':'',job.note||''].filter(Boolean).join(' · ')));jobs.append(row);}if(!jobs.childElementCount)jobs.append(el('p','auto-memory-note','尚无后台整理记录。'));
}
function scheduleAutoMemory(){clearTimeout(autoMemoryState.timer);if(!$('memoryPanel').hidden)autoMemoryState.timer=setTimeout(loadAutoMemory,10000);}
async function loadAutoMemory(){if(autoMemoryState.busy)return;autoMemoryState.busy=true;try{autoMemoryState.data=await api('/api/memory/status');autoMemoryState.error='';}catch(error){autoMemoryState.error=error.message||'自动维护状态读取失败。';}finally{autoMemoryState.busy=false;renderAutoMemory();scheduleAutoMemory();}}
async function updateAutoMemory(values){if(autoMemoryState.busy)return;autoMemoryState.pending=values;autoMemoryState.busy=true;autoMemoryState.error='';renderAutoMemory();try{autoMemoryState.data=await api('/api/memory/settings',values);}catch(error){autoMemoryState.error=error.message||'记忆设置未保存。';}finally{autoMemoryState.pending=null;autoMemoryState.busy=false;renderAutoMemory();scheduleAutoMemory();}}
$('confirmSharedNotes').addEventListener('change',async()=>{
  await updateAutoMemory({confirm_shared_notes:$('confirmSharedNotes').checked});
  if($('longMemorySection').open)await loadLongMemory();
});
$('autoMemoryEnabled').addEventListener('change',()=>updateAutoMemory({auto_enabled:$('autoMemoryEnabled').checked}));$('semanticMemoryEnabled').addEventListener('change',()=>updateAutoMemory({semantic_enabled:$('semanticMemoryEnabled').checked}));
$('runAutoMemory').addEventListener('click',async()=>{if(autoMemoryState.busy||$('runAutoMemory').disabled)return;autoMemoryState.busy=true;renderAutoMemory();try{const data=await api('/api/memory/run',{});if(data.settings)autoMemoryState.data=data;else{if(data.status==='queued'&&autoMemoryState.data)autoMemoryState.data={...autoMemoryState.data,queued:true};autoMemoryState.data=await api('/api/memory/status');}autoMemoryState.error='';toast(data.note||'已请求在空闲时整理一次。');}catch(error){autoMemoryState.error=error.message||'本次整理未启动。';}finally{autoMemoryState.busy=false;renderAutoMemory();scheduleAutoMemory();}});
function noteRevisions(item,context,key,version){
  const details=el('details','long-note-revisions'),summary=el('summary','','修订记录'),list=el('div');details.append(summary,list);let loaded=false;
  details.addEventListener('toggle',async()=>{if(!details.open||loaded)return;loaded=true;list.replaceChildren(el('p','history-loading','正在读取修订…'));try{const data=await api('/api/long-memory/revisions?'+new URLSearchParams({...context,id:item.id}));if(key!==longMemoryContextKey()||version!==longMemoryState.version)return;list.replaceChildren();for(const revision of data.revisions||[]){const row=el('details','long-note-revision'),actor=({auto:'后台整理',model:'模型保存',user:'手动修改'}[revision.actor])||'修改';row.append(el('summary','',longMemoryTime(revision.created_at)+' · '+actor),el('p','',revision.reason||''),el('strong','',revision.item?.title||''),el('pre','long-memory-content',revision.item?.content||''));if(canEditMemory(item))row.append(button('恢复这次修订','refresh',()=>guarded(async()=>{if(!window.confirm('恢复这次修订？当前内容也会保留在修订记录中。'))return;await api('/api/long-memory/restore',{...context,id:item.id,revision_id:revision.id,expected_revision:item.revision});if(key===longMemoryContextKey())await loadLongMemory();toast('已恢复这次修订。');}),'caption-button'));list.append(row);}if(!list.childElementCount)list.append(el('p','history-loading','暂无修订记录。'));}catch(error){loaded=false;list.replaceChildren(el('p','long-memory-error',error.message||'修订记录读取失败。'));}});return details;
}
const extensionState={plugins:null,busy:false,error:'',timer:null,pending:null};
const extensionActiveStatus=new Set(['queued','installing','verifying']);
function renderExtensions(){
  $('extensionsError').textContent=extensionState.error;$('extensionsError').hidden=!extensionState.error;$('extensionsCount').textContent=extensionState.plugins?extensionState.plugins.filter(p=>p.installed).length+' 项已安装':'';const list=$('extensionsList');list.replaceChildren();
  for(const plugin of extensionState.plugins||[]){const row=el('section','extension-row');row.dataset.extensionId=plugin.id;const main=el('div','plugin-main'),heading=el('div','plugin-heading'),status=plugin.status||'not_installed',pending=extensionActiveStatus.has(status);heading.append(el('h3','',plugin.name||plugin.id),el('span','plugin-status extension-status'+(status==='failed'?' failed':''),({not_installed:'未安装',queued:'等待安装',installing:'安装中',verifying:'正在验证',ready:'已就绪',failed:'安装失败',cancelled:'已取消',interrupted:'安装中断',disabled:'已关闭'}[status])||status));main.append(heading,el('p','plugin-description',plugin.description||''));if(plugin.package||plugin.version)main.append(el('p','plugin-modes',[plugin.package,plugin.version].filter(Boolean).join(' · ')));if(plugin.job?.message)main.append(el('p','plugin-detail',plugin.job.message));const actions=el('div','extension-actions');if(!plugin.installed){const install=button(pending?'安装中…':status==='failed'||status==='interrupted'?'重新安装':'安装',null,()=>mutateExtension({action:'install',id:plugin.id}),'secondary-button');install.disabled=extensionState.busy||pending||!plugin.enabled;actions.append(install);}const toggle=el('input','plugin-toggle extension-toggle');toggle.type='checkbox';toggle.setAttribute('role','switch');toggle.setAttribute('aria-label','启用 MCP '+(plugin.name||plugin.id));toggle.checked=extensionState.pending?.id===plugin.id&&extensionState.pending.action==='enable'?extensionState.pending.enabled:!!plugin.enabled;toggle.disabled=extensionState.busy;toggle.addEventListener('change',()=>mutateExtension({action:'enable',id:plugin.id,enabled:toggle.checked}));actions.append(toggle);row.append(main,actions);list.append(row);}
  if(!list.childElementCount)list.append(el('p','plugins-empty',extensionState.busy?'正在读取扩展目录…':extensionState.plugins?'暂无可安装扩展。':'暂时无法读取扩展目录。'));
}
function scheduleExtensions(){clearTimeout(extensionState.timer);if($('pluginsDialog').open&&!$('connectionsPanel').hidden)extensionState.timer=setTimeout(loadExtensions,5000);}
async function loadExtensions(){if(extensionState.busy)return;extensionState.busy=true;try{const data=await api('/api/extensions');if(!Array.isArray(data.plugins))throw new Error('扩展目录返回无效。');extensionState.plugins=data.plugins;for(const plugin of extensionState.plugins){if(extensionActiveStatus.has(plugin.job?.status)&&plugin.job?.job_id){const result=await api('/api/extensions/job?'+new URLSearchParams({id:plugin.job.job_id}));plugin.job=result.job;plugin.status=result.job.status;if(result.job.status==='ready')plugin.installed=true;}}extensionState.error='';}catch(error){extensionState.error=error.message||'扩展目录读取失败。';}finally{extensionState.busy=false;renderExtensions();scheduleExtensions();}}
async function mutateExtension(body){if(extensionState.busy)return;extensionState.pending=body;extensionState.busy=true;extensionState.error='';renderExtensions();try{const data=await api('/api/extensions',body);if(body.action==='install'){const plugin=extensionState.plugins?.find(p=>p.id===body.id);if(plugin&&data.job){plugin.job=data.job;plugin.status=data.job.status;plugin.installed=data.job.status==='ready';}}else if(data.plugin){const index=extensionState.plugins.findIndex(p=>p.id===body.id);if(index>=0)extensionState.plugins[index]=data.plugin;}}catch(error){extensionState.error=error.message||'扩展操作未完成。';}finally{extensionState.pending=null;extensionState.busy=false;renderExtensions();scheduleExtensions();}}
$('pluginsDialog').addEventListener('close',()=>{clearTimeout(extensionState.timer);$('toolServiceKey').value='';});
/* 界面配色：强调色默认黑白，可跟随 Windows 或固定颜色；背景色可选；「反色」把背景色和强调色同时取反。
   选择存在本机数据目录（/api/theme），不用 localStorage，因为后台每次启动端口都会变，localStorage 会跟着丢。
   默认界面使用四个基础变量，完整主题由 themes.js 覆盖分区配色。
   窗口重新获得焦点时刷新系统强调色。 */
function textOn(hex){const v=parseInt(hex.slice(1),16),c=[v>>16&255,v>>8&255,v&255].map(x=>{x/=255;return x<=.04045?x/12.92:((x+.055)/1.055)**2.4;});return (.2126*c[0]+.7152*c[1]+.0722*c[2])>.4?'#000000':'#ffffff';}
const MONO_ACCENT='#1f1f1f';
const PALETTE_PRESETS=[['#005fb8','Win11 蓝'],['#0078d4','亮蓝'],['#4e5d82','灰蓝'],['#038387','青色'],['#087563','墨绿'],['#107c10','绿色'],['#8764b8','紫色'],['#c239b3','品红'],['#c42b1c','红色'],['#ca5010','橙色'],['#5d5a58','暖灰']];
const BG_PRESETS=[['#ffffff','白色'],['#faf8f3','暖白'],['#f3efe6','米色'],['#f2f2f2','浅灰'],['#eef1f5','冷灰'],['#eaf1fb','淡蓝'],['#edf5ee','淡绿'],['#fbf0f0','淡粉'],['#2b2b2b','深灰'],['#000000','黑色']];
const HEX6=/^#[0-9a-f]{6}$/i;
const themeState={mode:'mono',accent:'#005fb8',background:'#ffffff',invert:false,readSize:'standard',readFont:'system',system:'',saving:false};
const READ_SIZES=['compact','standard','large'],READ_FONTS=['system','noto','serif'];
function invertHex(hex){return '#'+(0xffffff^parseInt(hex.slice(1),16)).toString(16).padStart(6,'0');}
function effectiveAccent(){return themeState.mode==='system'?(themeState.system||'#005fb8'):themeState.mode==='custom'?themeState.accent:MONO_ACCENT;}
/* 实际显示的颜色：反色时背景和强调色都取反；黑白方案的强调色始终与背景反差（深底用浅灰）。 */
function resolvedTheme(){const bg=themeState.invert?invertHex(themeState.background||'#ffffff'):(themeState.background||'#ffffff');const fg=textOn(bg);let accent=effectiveAccent();if(themeState.mode==='mono')accent=fg==='#000000'?MONO_ACCENT:invertHex(MONO_ACCENT);else if(themeState.invert)accent=invertHex(accent);return {bg,fg,accent};}
function paintTheme(){
  const {bg,fg,accent}=resolvedTheme(),root=document.documentElement;
  root.style.setProperty('--bg',bg);
  root.style.setProperty('--fg',fg);
  root.style.setProperty('--accent',accent);
  root.style.setProperty('--accent-text',textOn(accent));
  root.dataset.palette=themeState.mode;
  root.dataset.invert=String(themeState.invert);
  root.dataset.dark=String(fg==='#ffffff');
  root.dataset.readSize=themeState.readSize;
  root.dataset.readFont=themeState.readFont;
  const meta=document.querySelector('meta[name="theme-color"]');
  if(meta)meta.content=bg;
  window.MWThemes?.paint(themeState.profile,themeState.invert);
  renderPalette();
}
function renderPalette(){const d=$('paletteDialog');if(!d)return;d.querySelectorAll('[data-palette-mode]').forEach(b=>b.setAttribute('aria-checked',String(b.dataset.paletteMode===themeState.mode)));const chip=$('paletteSystemChip');if(chip)chip.style.background=themeState.system||'#005fb8';$('paletteSwatches').querySelectorAll('button').forEach(b=>b.setAttribute('aria-checked',String(themeState.mode==='custom'&&b.dataset.color===themeState.accent)));const custom=$('paletteCustom');if(custom&&document.activeElement!==custom)custom.value=themeState.accent;$('paletteBackgrounds')?.querySelectorAll('button').forEach(b=>b.setAttribute('aria-checked',String(b.dataset.color===themeState.background)));const bgCustom=$('paletteBgCustom');if(bgCustom&&document.activeElement!==bgCustom)bgCustom.value=themeState.background;const inv=$('paletteInvert');if(inv)inv.checked=themeState.invert;d.querySelectorAll('[data-reading-size]').forEach(b=>b.setAttribute('aria-checked',String(b.dataset.readingSize===themeState.readSize)));d.querySelectorAll('[data-reading-font]').forEach(b=>b.setAttribute('aria-checked',String(b.dataset.readingFont===themeState.readFont)));}
function setPaletteNote(text){const n=$('paletteNote');if(n)n.textContent=text;}
function takePreference(p){
  if(!p||!['mono','system','custom'].includes(p.mode))return;
  themeState.mode=p.mode;
  themeState.profile=p.mode==='custom'&&p.profile||null;
  if(HEX6.test(p.accent||''))themeState.accent=p.accent.toLowerCase();
  if(HEX6.test(p.background||''))themeState.background=p.background.toLowerCase();
  if(typeof p.invert==='boolean')themeState.invert=p.invert;
  if(READ_SIZES.includes(p.read_size))themeState.readSize=p.read_size;
  if(READ_FONTS.includes(p.read_font))themeState.readFont=p.read_font;
}
let themeWrites=Promise.resolve(),themeRevision=0,confirmedTheme=null;
async function applySystemTheme(){
  const revision=themeRevision;
  if(themeState.saving||$('themeDialog')?.open)return;
  try{
    const t=await api('/api/theme');
    if(!t||revision!==themeRevision||themeState.saving||$('themeDialog')?.open)return;
    if(HEX6.test(t.accent||''))themeState.system=t.accent.toLowerCase();
    takePreference(t.preference);
    confirmedTheme=t.preference;
    paintTheme();
  }catch{}
}
// Keep the last confirmed selection through rapid changes, focus refreshes and failed saves.
function saveTheme(patch){
  const revision=++themeRevision;
  if(!('profile' in patch)&&('mode' in patch||'background' in patch||'accent' in patch))themeState.profile=null;
  Object.assign(themeState,patch);
  paintTheme();
  themeState.saving=true;
  const {mode,accent,background,invert,readSize,readFont,profile}=themeState;
  const body={mode,accent,background,invert,read_size:readSize,read_font:readFont};
  if(profile?.id)body.profile_id=profile.id;
  else if(profile)body.new_profile=profile;
  themeWrites=themeWrites.then(async()=>{
    try{
      const r=await api('/api/theme',body);
      if(!r?.preference||profile&&!r.preference.profile)throw Error('请重新打开 MW 以加载新版后台。');
      confirmedTheme=r.preference;
      if(revision===themeRevision){takePreference(confirmedTheme);setPaletteNote('');paintTheme();}
      return true;
    }catch(error){
      if(revision===themeRevision){
        takePreference(confirmedTheme||{mode:'mono',accent:MONO_ACCENT,background:'#ffffff',invert:false});
        paintTheme();
        setPaletteNote('配色没有保存：'+(error?.message||error));
      }
      return false;
    }finally{if(revision===themeRevision)themeState.saving=false;}
  });
  return themeWrites;
}
function chooseTheme(mode,accent){const patch={mode};if(accent)patch.accent=accent.toLowerCase();return saveTheme(patch);}
function openPalette(){const d=$('paletteDialog');if(!d||d.open)return;const colors=$('paletteColors');if(colors)colors.open=false;setPaletteNote('');renderPalette();d.showModal();}
(()=>{const box=$('paletteSwatches');if(!box)return;for(const [hex,name] of PALETTE_PRESETS){const b=el('button','palette-swatch');b.type='button';b.setAttribute('role','radio');b.dataset.color=hex;b.style.background=hex;b.title=name;b.setAttribute('aria-label',name+' '+hex);b.addEventListener('click',()=>chooseTheme('custom',hex));box.append(b);}
document.querySelectorAll('[data-palette-mode]').forEach(b=>b.addEventListener('click',()=>chooseTheme(b.dataset.paletteMode)));
$('paletteCustom').addEventListener('input',e=>{themeState.profile=null;themeState.mode='custom';themeState.accent=e.target.value.toLowerCase();paintTheme();});
$('paletteCustom').addEventListener('change',e=>chooseTheme('custom',e.target.value));
const bgBox=$('paletteBackgrounds');if(bgBox)for(const [hex,name] of BG_PRESETS){const b=el('button','palette-bg-swatch');b.type='button';b.setAttribute('role','radio');b.dataset.color=hex;b.style.background=hex;b.title=name;b.setAttribute('aria-label','背景 '+name+' '+hex);b.addEventListener('click',()=>saveTheme({background:hex}));bgBox.append(b);}
$('paletteBgCustom')?.addEventListener('input',e=>{themeState.profile=null;themeState.background=e.target.value.toLowerCase();paintTheme();});
$('paletteBgCustom')?.addEventListener('change',e=>saveTheme({background:e.target.value.toLowerCase()}));
$('paletteInvert')?.addEventListener('change',e=>saveTheme({invert:e.target.checked}));
document.querySelectorAll('#paletteDialog [data-reading-size]').forEach(b=>b.addEventListener('click',()=>saveTheme({readSize:b.dataset.readingSize})));
document.querySelectorAll('#paletteDialog [data-reading-font]').forEach(b=>b.addEventListener('click',()=>saveTheme({readFont:b.dataset.readingFont})));
$('paletteReset')?.addEventListener('click',()=>saveTheme({mode:'mono',accent:MONO_ACCENT,background:'#ffffff',invert:false}));

$('fuukoPalette')?.addEventListener('click',()=>{$('fuukoDialog').close();openPalette();});})();
window.addEventListener('focus',()=>applySystemTheme());
document.addEventListener('visibilitychange',()=>{if(!document.hidden)applySystemTheme();});
/* 彩蛋：快速连点左上角标志 5 次，或按 Ctrl+Alt+F。 */
(()=>{let clicks=[];const open=()=>{const d=$('fuukoDialog');if(!d||d.open)return;const img=$('fuukoAvatar');if(!img.getAttribute('src'))img.src='/logo.png';d.showModal();};
$('brandMark')?.addEventListener('click',()=>{const now=Date.now();clicks=clicks.filter(t=>now-t<1800);clicks.push(now);if(clicks.length>=5){clicks=[];open();}});
document.addEventListener('keydown',e=>{if(e.ctrlKey&&e.altKey&&!e.shiftKey&&(e.key==='f'||e.key==='F')){e.preventDefault();open();}});})();
applySystemTheme();renderMode();guarded(()=>bootstrap(true)).then(result=>{refreshActiveRuns();scheduleActiveRuns();if(!state.connected){$('connectionState').textContent='请从快捷方式重新打开';$('connectionState').parentElement.classList.add('error');}});

// Credentials belong to the tool service, never the selected chat provider.
let toolServiceRevision=null;
async function loadToolServices(){
  const status=$('toolServiceStatus');
  try{const data=await api('/api/tool-services');const item=data.services.find(s=>s.id==='deepseek');toolServiceRevision=data.revision;$('toolServiceEnabled').checked=!!item.enabled;status.textContent=item.status+(item.configured?'（密钥已保存）':'（请配置密钥）');}
  catch(error){toolServiceRevision=null;status.textContent=error.message||'工具服务状态读取失败';}
}
$('saveToolService').addEventListener('click',async()=>{
  if(toolServiceRevision===null)return;
  const button=$('saveToolService');button.disabled=true;
  const input=$('toolServiceKey'),key=input.value;input.value='';
  try{await api('/api/tool-services',{id:'deepseek',enabled:$('toolServiceEnabled').checked,api_key:key,expected_revision:toolServiceRevision});await loadToolServices();await loadPlugins();}
  catch(error){$('toolServiceStatus').textContent=error.message||'工具服务未保存';}
  finally{button.disabled=false;}
});

// Bilibili login stays in the local settings UI, outside model tool results.
const bilibiliLoginState={session:null,timer:null,generation:0,busy:false};
function showBilibiliStatus(value){$('bilibiliAuthStatus').textContent=value?.status||'登录状态暂不可用';}
function setBilibiliBusy(busy){bilibiliLoginState.busy=busy;for(const id of ['bilibiliLogin','bilibiliCheck','bilibiliLogout'])$(id).disabled=busy;}
function clearBilibiliQr(){clearTimeout(bilibiliLoginState.timer);bilibiliLoginState.timer=null;$('bilibiliQrPanel').hidden=true;$('bilibiliQrImage').removeAttribute('src');$('bilibiliCancel').hidden=true;}
async function loadBilibiliAuth(){if(bilibiliLoginState.session||bilibiliLoginState.busy)return;try{showBilibiliStatus(await api('/api/bilibili-auth'));}catch(error){showBilibiliStatus({status:error.message});}}
async function cancelBilibiliLogin(){const session=bilibiliLoginState.session;bilibiliLoginState.session=null;bilibiliLoginState.generation++;clearBilibiliQr();setBilibiliBusy(false);if(session){try{showBilibiliStatus(await api('/api/bilibili-auth',{action:'cancel',session_id:session}));}catch(error){showBilibiliStatus({status:error.message});}}}
async function pollBilibiliLogin(generation){
  const session=bilibiliLoginState.session;if(!session||generation!==bilibiliLoginState.generation)return;
  try{const result=await api('/api/bilibili-auth',{action:'poll',session_id:session});if(generation!==bilibiliLoginState.generation)return;showBilibiliStatus(result);
    if(result.state==='complete'||result.state==='expired'){bilibiliLoginState.session=null;clearBilibiliQr();setBilibiliBusy(false);return;}
    bilibiliLoginState.timer=setTimeout(()=>pollBilibiliLogin(generation),2500);
  }catch(error){if(generation!==bilibiliLoginState.generation)return;showBilibiliStatus({status:error.message});bilibiliLoginState.session=null;clearBilibiliQr();setBilibiliBusy(false);try{await api('/api/bilibili-auth',{action:'cancel',session_id:session});}catch{}}
}
$('bilibiliLogin').addEventListener('click',async()=>{
  if(bilibiliLoginState.busy)return;const generation=++bilibiliLoginState.generation;setBilibiliBusy(true);showBilibiliStatus({status:'正在生成二维码…'});
  try{const result=await api('/api/bilibili-auth',{action:'start'});
    if(generation!==bilibiliLoginState.generation||!$('pluginsDialog').open){await api('/api/bilibili-auth',{action:'cancel',session_id:result.session_id});return;}
    if(!/^data:image\/png;base64,[A-Za-z0-9+/=]+$/.test(result.qr_image||'')||!/^[a-f0-9]{32}$/.test(result.session_id||''))throw new Error('二维码响应无效。');
    bilibiliLoginState.session=result.session_id;$('bilibiliQrImage').src=result.qr_image;$('bilibiliQrPanel').hidden=false;$('bilibiliCancel').hidden=false;showBilibiliStatus(result);bilibiliLoginState.timer=setTimeout(()=>pollBilibiliLogin(generation),2500);
  }catch(error){if(generation===bilibiliLoginState.generation){showBilibiliStatus({status:error.message});setBilibiliBusy(false);}}
});
$('bilibiliCancel').addEventListener('click',cancelBilibiliLogin);
for(const [id,action] of [['bilibiliCheck','check'],['bilibiliLogout','logout']])$(id).addEventListener('click',async()=>{if(bilibiliLoginState.busy)return;setBilibiliBusy(true);try{showBilibiliStatus(await api('/api/bilibili-auth',{action}));}catch(error){showBilibiliStatus({status:error.message});}finally{setBilibiliBusy(false);}});
$('pluginsDialog').addEventListener('close',cancelBilibiliLogin);

// CHAT_LINKS_START — 对话关联与跨会话接续（契约：/api/chat/links|link|unlink|continue）。
const CHAT_CONTINUE_PROMPT='继续上一个对话的工作';
const chatLinkState={continuing:false,continuePicker:null,picker:null,pickerVersion:0};
function chatLinkLists(chat){return {links:Array.isArray(chat?.links)?chat.links.filter(Boolean):[],linked_from:Array.isArray(chat?.linked_from)?chat.linked_from.filter(Boolean):[]};}
function chatLinkMeta(item){const parts=[];if(item?.provider)parts.push(providerLabel(item.provider));if(item?.model)parts.push(item.model);return parts.join(' · ');}
function chatLinkTitle(item){return String(item?.title||'').trim()||'未命名对话';}
function renderChatLinks(){
  const chat=state.chat,box=$('chatLinks'),actions=$('chatLinkActions');
  if(actions)actions.hidden=!chat?.id;
  for(const id of ['continueChat','linkOldChat']){
    const item=$(id);
    if(item){item.hidden=!chat?.id;item.disabled=!chat?.id||(id==='continueChat'&&chatLinkState.continuing);}
  }
  if(!box)return;
  const {links,linked_from}=chatLinkLists(chat);
  box.replaceChildren();
  const attribution=chat?.attribution?.work_item?chat.attribution:null;
  if(!chat?.id||(!links.length&&!linked_from.length&&!attribution&&!chat.transfer)){box.hidden=true;return;}
  box.hidden=false;
  if(chat.transfer){
    const s=chat.transfer.settings||{},d=chat.transfer.draft_settings||{};
    const tag=el('span','chat-work-item',[chat.transfer.origin==='mobile'?'来自手机':'迁移会话',s.model||s.cli,s.effort].filter(Boolean).join(' · '));
    tag.title=['原模型设置',s.provider,s.model,s.effort,s.reviewer&&('复核 '+s.reviewer),s.reviewerModel,s.mode&&('原工具范围 '+s.mode),
      d.model&&('原草稿 '+[d.provider,d.model,d.effort].filter(Boolean).join(' · ')),'只保留记录，原授权与任务未恢复'].filter(Boolean).join('\n');
    box.append(tag);
  }
  if(attribution){const tag=el('span','chat-work-item','工作项：'+attribution.work_item);tag.title=attribution.note||'逻辑归属（会话整理工具设置，文件未移动）';box.append(tag);}
  if(links.length){
    box.append(el('span','chat-links-label','已关联：'));
    for(const item of links){
      const chip=el('span','chat-link-chip'),title=chatLinkTitle(item);
      const go=el('button','chat-link-title',title);go.type='button';go.title='打开「'+title+'」';
      go.addEventListener('click',()=>guarded(()=>openLinkedChat(item.source_chat_id)));
      chip.append(go);
      const meta=chatLinkMeta(item);if(meta)chip.append(el('span','chat-link-meta','（'+meta+'）'));
      const remove=el('button','chat-link-remove','取消关联');remove.type='button';remove.title='取消与「'+title+'」的关联';
      remove.addEventListener('click',()=>guarded(()=>unlinkChat(item)));
      chip.append(remove);box.append(chip);
    }
  }
  if(linked_from.length){
    const from=el('button','chat-linked-from','已被 '+linked_from.length+' 个对话接续');from.type='button';
    from.title=linked_from.map(chatLinkTitle).join('、');
    from.addEventListener('click',event=>{event.stopPropagation?.();openLinkedFromMenu(linked_from,from);});
    box.append(from);
  }
}
async function openLinkedChat(id){if(!id||state.chat?.id===id)return;await loadChat(id);}
function openLinkedFromMenu(items,anchor){
  if(items.length===1)return guarded(()=>openLinkedChat(items[0].target_chat_id));
  closeMenu();const menu=el('div','chat-menu-popover chat-linked-menu');
  for(const item of items)menu.append(button(chatLinkTitle(item),'chat',()=>{closeMenu();guarded(()=>openLinkedChat(item.target_chat_id));}));
  document.body.append(menu);const r=anchor.getBoundingClientRect();
  menu.style.left=Math.max(8,Math.min(r.left,innerWidth-260))+'px';menu.style.top=Math.min(r.bottom+4,innerHeight-60)+'px';state.menu=menu;
}
function applyChatLinks(chatId,data){if(state.chat?.id!==chatId)return;state.chat.links=Array.isArray(data?.links)?data.links:[];if(Array.isArray(data?.linked_from))state.chat.linked_from=data.linked_from;renderChatLinks();}
async function unlinkChat(item){
  const chatId=state.chat?.id;if(!chatId||!item?.source_chat_id)return;
  if(!window.confirm('取消与「'+chatLinkTitle(item)+'」的关联？两个对话的内容都会保留。'))return;
  const data=await api('/api/chat/unlink',{chat_id:chatId,source_chat_id:item.source_chat_id});
  applyChatLinks(chatId,data);toast('已取消关联');
}
function openContinuePicker(source=state.chat){
  if(!source?.id||chatLinkState.continuing)return;
  if(chatLinkState.continuePicker){chatLinkState.continuePicker.select.focus();return;}
  const projects=(state.projects||[]).filter(p=>!p.archived);
  if(!projects.length)throw new Error('没有可接续的项目，请先创建或恢复项目。');
  const dialog=el('dialog','app-dialog compact'),form=el('form'),heading=el('div','dialog-heading');
  const title=el('h2','','另开关联对话');title.id='continueChatTitle';dialog.setAttribute('aria-labelledby',title.id);
  heading.append(title,button('关闭',null,()=>dialog.close(),'secondary-button'));
  const label=el('label','field-label','目标项目'),select=el('select','text-input');
  select.id='continueChatProject';label.htmlFor=select.id;
  for(const project of projects){const option=el('option','',project.name+(project.id===source.project_id?'（当前项目）':''));option.value=project.id;select.append(option);}
  select.value=projects.some(p=>p.id===source.project_id)?source.project_id:projects[0].id;
  const path=el('p','field-hint'),refreshPath=()=>{path.textContent='工作目录：'+(projects.find(p=>p.id===select.value)?.path||'');};
  refreshPath();select.addEventListener('change',refreshPath);
  const footer=el('div','dialog-footer'),submit=el('button','primary-button','创建接续对话');submit.type='submit';
  footer.append(button('取消',null,()=>dialog.close(),'secondary-button'),submit);
  form.append(heading,el('p','dialog-description','接续「'+chatLinkTitle(source)+'」。新对话在所选项目中工作，并保留对原对话的关联。'),label,select,path,footer);
  dialog.append(form);document.body.append(dialog);
  chatLinkState.continuePicker={dialog,select,submit,source};
  dialog.addEventListener('close',()=>{if(chatLinkState.continuePicker?.dialog===dialog)chatLinkState.continuePicker=null;dialog.remove();});
  form.addEventListener('submit',event=>{event.preventDefault();guarded(()=>continueInNewChat(select.value,source));});
  dialog.showModal();select.focus();
}
async function continueInNewChat(projectId,source=state.chat){
  if(!source?.id||chatLinkState.continuing)return;
  if(projectId===undefined)return openContinuePicker(source);
  if(!dirtyCanLeave())return;
  if(!(state.projects||[]).some(p=>p.id===projectId&&!p.archived))throw new Error('目标项目不可用，请重新选择。');
  chatLinkState.continuing=true;renderChatLinks();
  const picker=chatLinkState.continuePicker;if(picker){picker.submit.disabled=true;picker.select.disabled=true;}
  try{
    // 只新建并切换对话；源对话若仍在运行，其轮询按对话 ID 继续，不会被打断。
    const data=await api('/api/chat/continue',{source_chat_id:source.id,project_id:projectId});
    const chat=data?.chat;if(!chat?.id)throw new Error('没有创建新对话，请稍后重试。');
    picker?.dialog.close();
    await refreshChats(chat.project_id||source.project_id);
    await loadChat(chat.id);
    if(state.chat?.id!==chat.id)return;
    if(!$('promptInput').value.trim()){$('promptInput').value=CHAT_CONTINUE_PROMPT;saveComposerDraft();resizePrompt();}
    updateComposer();$('promptInput').focus();
    toast('已在「'+(state.projects.find(p=>p.id===chat.project_id)?.name||'目标项目')+'」中创建接续对话，确认后再发送');
  }finally{chatLinkState.continuing=false;if(picker){picker.submit.disabled=false;picker.select.disabled=false;}renderChatLinks();}
}
function linkCandidates(chats,chat,query=''){
  const linked=new Set(chatLinkLists(chat).links.map(l=>l.source_chat_id));
  const q=String(query||'').trim().toLowerCase();
  return (chats||[]).filter(c=>c&&c.id&&c.id!==chat?.id&&!linked.has(c.id)&&(!q||String(c.title||'').toLowerCase().includes(q)));
}
async function openLinkPicker(){
  const chat=state.chat;if(!chat?.id)return;
  const version=++chatLinkState.pickerVersion;
  chatLinkState.picker={chatId:chat.id,chats:null};
  $('linkChatSearch').value='';renderLinkPicker();
  if(!$('linkChatDialog').open)$('linkChatDialog').showModal();
  $('linkChatSearch').focus();
  const data=await api('/api/chats?'+new URLSearchParams({project_id:chat.project_id||state.project?.id||''}));
  if(version!==chatLinkState.pickerVersion)return;
  chatLinkState.picker.chats=data?.chats||[];renderLinkPicker();
}
function renderLinkPicker(){
  const list=$('linkChatList'),picker=chatLinkState.picker;list.replaceChildren();
  if(!picker||picker.chats===null){list.append(el('p','link-chat-empty','正在读取同项目对话…'));return;}
  const chat=state.chat?.id===picker.chatId?state.chat:{id:picker.chatId};
  const items=linkCandidates(picker.chats,chat,$('linkChatSearch').value);
  if(!items.length){list.append(el('p','link-chat-empty',$('linkChatSearch').value.trim()?'没有标题匹配的对话。':'同一项目中没有其他可关联的对话。'));return;}
  for(const c of items){
    const row=el('button','link-chat-option');row.type='button';
    row.append(el('span','link-chat-name',chatLinkTitle(c)));
    const meta=[chatLinkMeta(c),c.archived?'已归档':''].filter(Boolean).join(' · ');
    if(meta)row.append(el('span','link-chat-meta',meta));
    row.addEventListener('click',()=>guarded(()=>linkChat(c)));
    list.append(row);
  }
}
async function linkChat(target){
  const chatId=chatLinkState.picker?.chatId;if(!chatId||!target?.id)return;
  const data=await api('/api/chat/link',{chat_id:chatId,source_chat_id:target.id});
  applyChatLinks(chatId,data);
  $('linkChatDialog').close();toast('已关联「'+chatLinkTitle(target)+'」');
}
// CHAT_LINKS_END
if($('continueChat'))$('continueChat').addEventListener('click',()=>guarded(continueInNewChat));
if($('linkOldChat'))$('linkOldChat').addEventListener('click',()=>guarded(openLinkPicker));
if($('linkChatSearch'))$('linkChatSearch').addEventListener('input',renderLinkPicker);

$('organizeProjects').addEventListener('click',()=>guarded(openProjectOrganizer));$('openChatWindow').addEventListener('click',()=>openChatWindow(state.chat?.id));
$('projectKind').addEventListener('change',()=>{$('projectParent').disabled=$('projectKind').value!=='auxiliary';});
// QUOTA_START 余额/额度面板：只读展示 /api/quota，一个账户一张卡，密钥不进入页面。
// Cards refresh independently: each card tracks its own in-flight ids; a slow source never blocks the others.
// Folded cards (saved on the backend) are skipped by "全部刷新" and show no readings or errors.
const quotaState = {data: null, pending: new Set(), collapsed: new Set(), allRunning: false, poll: null, loading: false, folding: 0};
function quotaIsRefreshing(ids) {
  const remote = quotaState.data?.refreshing || [];
  return ids.some(id => quotaState.pending.has(id) || remote.includes(id));
}
function acceptQuota(data) {
  if (!data || !Array.isArray(data.accounts)) return;
  // Overlapping refreshes may answer out of order; never let an older snapshot replace a newer one.
  const current = quotaState.data?.revision;
  if (typeof current === 'number' && typeof data.revision === 'number' && data.revision < current) return;
  quotaState.data = data;
  const imageAccount = data.accounts.find(a => a.adapter === 'laozhang_image');
  if (imageAccount?.result?.threshold_images) state.laozhangThreshold = imageAccount.result.threshold_images;
  // A fold/unfold in flight is newer than any snapshot that was already on its way.
  if (Array.isArray(data.collapsed) && !quotaState.folding) quotaState.collapsed = new Set(data.collapsed.map(String));
}
// QUOTA_MODEL_START 额度视图模型：电脑端与手机端逐字共用（tests 校验一致），只整理展示，不改变账户归属。
// 同一站点的账户放进一组；账户级余额、已用、总额完全一致的读数合并为一行显示，不相加。
const mwQuota = (() => {
  const num = value => (typeof value === 'number' || (typeof value === 'string' && value.trim() !== '')) && Number.isFinite(Number(value)) ? Number(value) : null;
  const clamp = value => Math.max(0, Math.min(1, value));
  const money = value => value && typeof value === 'object' && num(value.amount) !== null ? {amount: num(value.amount), unit: String(value.unit || '')} : null;
  const sameMoney = (a, b) => (!a && !b) || !!(a && b && a.amount === b.amount && a.unit === b.unit);
  const WINDOW_ADAPTERS = ['kimi_code', 'agy', 'codex'];
  const SITES = {'openai.com': 'OpenAI', 'deepseek.com': 'DeepSeek', '4router.net': '4Router', 'micuapi.ai': '米醋API', 'kimi.com': 'Kimi',
    'moonshot.cn': 'Moonshot', 'anthropic.com': 'Anthropic', 'x.ai': 'xAI', 'openrouter.ai': 'OpenRouter', 'zhiqiao.ai': '智桥'};
  const siteName = host => { const domain = host.split('.').slice(-2).join('.'); return SITES[domain] || domain; };
  const level = ratio => ratio === null ? 'unknown' : ratio <= 0.1 ? 'low' : ratio <= 0.3 ? 'warn' : 'ok';
  const time = value => { const t = value ? new Date(value).getTime() : NaN; return Number.isFinite(t) ? t : null; };
  function hostOf(account) {
    const host = String(account.host || account.result?.host || '').toLowerCase().replace(/:\d+$/, '').replace(/^www\./, '');
    return host.endsWith('.4router.net') ? '4router.net' : host;
  }
  // "Micu · Claude"、"Micu · Grok" → 前缀 Micu，名称 Claude、Grok。
  function names(labels) {
    const parts = labels.map(label => String(label).split(' · ')), first = parts[0]?.[0];
    if (labels.length > 1 && parts.every(p => p.length > 1 && p[0] === first)) return {prefix: first, names: parts.map(p => p.slice(1).join(' · '))};
    return {prefix: '', names: labels.map(String)};
  }
  function estimateOf(value) {
    if (!value || typeof value !== 'object') return null;
    if (value.error) return {error: String(value.error)};
    const balance = money(value.balance), total = money(value.total);
    return {balance, used: money(value.used), total, period: value.period === 'grant' ? 'grant' : 'monthly', resetAt: value.reset_at || '', since: value.since || '', requests: num(value.requests),
      note: String(value.note || ''), unpriced: Array.isArray(value.unpriced) ? value.unpriced.map(String) : [],
      ratio: balance && total && total.amount > 0 ? clamp(balance.amount / total.amount) : null};
  }
  function reading(account) {
    const result = account.result && typeof account.result === 'object' ? account.result : null;
    const members = Array.isArray(account.members) ? account.members : [];
    const owners = members.filter(m => !m.alias), aliases = members.filter(m => m.alias);
    const probeIds = (account.probe_ids?.length ? account.probe_ids : account.ids || []).map(String);
    const base = {accounts: [account], result, labels: (owners.length ? owners : members).map(m => String(m.label || m.id)),
      aliases: aliases.map(m => String(m.label || m.id)), probeIds, checkedAt: result?.checked_at || account.checked_at || '',
      stale: !!(result?.stale || account.stale), estimate: estimateOf(result?.estimate), adapter: String(account.adapter || result?.adapter || ''),
      note: String(result?.note || ''), error: String(result?.error || ''), extra: Array.isArray(result?.extra) ? result.extra.map(String) : [],
      link: typeof result?.link === 'string' && /^https:\/\//.test(result.link) ? result.link : ''};
    if (!result) return {...base, kind: 'idle', state: 'idle', ratio: null};
    if (result.status === 'ok' && (result.kind === 'windows' || (Array.isArray(result.windows) && result.windows.length && !result.balance))) {
      const windows = (result.windows || []).map(w => { const r = num(w.remaining); return {group: String(w.group || ''), name: String(w.name || '额度'), ratio: r === null ? null : clamp(r), resetAt: w.reset_at || ''}; });
      if (new Set(windows.map(w => w.group)).size <= 1) for (const w of windows) w.group = ''; // 单一分组不另起标题
      const known = windows.filter(w => w.ratio !== null), worst = known.length ? known.reduce((a, b) => b.ratio < a.ratio ? b : a) : null;
      return {...base, kind: 'windows', state: 'ok', windows, worst, ratio: worst ? worst.ratio : null};
    }
    if (result.status === 'ok') {
      const balance = money(result.balance), used = money(result.used), total = money(result.total);
      const scope = String(result.scope || (result.kind === 'token_only' ? 'token' : ''));
      // 中转站与 DeepSeek 都是充多少用多少：总额只是累计充值，不按百分比提醒。
      if (balance) return {...base, kind: 'balance', state: 'ok', balance, used, total, scope, ratio: null};
      if (used) return {...base, kind: 'used', state: 'ok', used, usedLabel: String(result.used_label || ''), scope, ratio: null};
      return {...base, kind: 'unknown', state: 'ok', ratio: null};
    }
    const state = result.status === 'unsupported' ? 'unsupported' : result.status === 'unauthorized' ? 'unauthorized' : 'error';
    const usable = base.estimate && !base.estimate.error && base.estimate.balance;
    return {...base, kind: usable ? 'estimate' : 'unavailable', state, webOnly: result.kind === 'web_only', ratio: usable ? base.estimate.ratio : null};
  }
  // 只在账户级余额三项完全相同时合并显示；读数不同就分行，避免把不同钱包当成一个。
  const mergeable = (a, b) => a.kind === 'balance' && b.kind === 'balance' && a.scope === 'account' && b.scope === 'account' &&
    sameMoney(a.balance, b.balance) && sameMoney(a.used, b.used) && sameMoney(a.total, b.total) && !a.estimate && !b.estimate;
  function merge(into, other) {
    into.accounts.push(...other.accounts); into.labels.push(...other.labels); into.aliases.push(...other.aliases);
    for (const id of other.probeIds) if (!into.probeIds.includes(id)) into.probeIds.push(id);
    if ((time(other.checkedAt) || 0) > (time(into.checkedAt) || 0)) into.checkedAt = other.checkedAt;
    into.stale = into.stale || other.stale;
  }
  function percent(ratio) { return Math.round(ratio * 100) + '%'; }
  function build(data) {
    const accounts = Array.isArray(data?.accounts) ? data.accounts : [], groups = [], index = {};
    for (const account of accounts) {
      const item = reading(account), host = hostOf(account);
      const windowed = item.kind === 'windows' || WINDOW_ADAPTERS.includes(item.adapter);
      const key = windowed || !host || item.adapter === 'laozhang_image' ? 'account|' + item.probeIds.join(',') : 'host|' + host;
      let group = groups[index[key]];
      if (!group) { index[key] = groups.length; group = {key, host, section: windowed ? 'windows' : 'wallets', readings: []}; groups.push(group); }
      const twin = group.readings.find(existing => mergeable(existing, item));
      if (twin) merge(twin, item); else group.readings.push(item);
    }
    const attention = [], counts = {groups: groups.length, readings: 0, ok: 0, failed: 0, unsupported: 0, idle: 0, stale: 0};
    for (const group of groups) {
      const labels = group.readings.flatMap(r => r.labels), split = names(labels);
      group.title = group.readings.flatMap(r => r.accounts).map(a => a.result?.site).find(Boolean) || split.prefix || (labels.length === 1 ? labels[0] : group.host ? siteName(group.host) : '') || '账户';
      group.names = split.prefix ? split.names : labels;
      group.aliases = group.readings.flatMap(r => r.aliases);
      group.probeIds = [...new Set(group.readings.flatMap(r => r.probeIds))];
      group.checkedAt = group.readings.map(r => r.checkedAt).sort((a, b) => (time(b) || 0) - (time(a) || 0))[0] || '';
      for (const r of group.readings) {
        r.names = split.prefix ? r.labels.map(l => l.replace(split.prefix + ' · ', '')) : r.labels;
        const imageAlert = r.adapter === 'laozhang_image' && r.kind === 'balance' && r.result.low_balance === true;
        r.level = r.state === 'error' || r.state === 'unauthorized' ? 'error' : imageAlert ? 'low' : level(r.ratio);
        counts.readings++;
        if (r.state === 'ok') counts.ok++; else if (r.state === 'unsupported') counts.unsupported++; else if (r.state === 'idle') counts.idle++; else counts.failed++;
        if (r.stale) counts.stale++;
      }
      const order = {error: 0, low: 1, warn: 2, ok: 3, unknown: 4};
      group.level = group.readings.map(r => r.level).sort((a, b) => order[a] - order[b])[0] || 'unknown';
      group.stale = group.readings.some(r => r.stale);
      for (const r of group.readings) {
        const who = group.title + (group.readings.length > 1 ? ' · ' + r.names.join('、') : '');
        if (r.level === 'error') attention.push({level: 'error', key: group.key, text: who + (r.state === 'unauthorized' ? ' 需要重新登录或验证' : ' 查询失败')});
        else if (r.adapter === 'laozhang_image' && r.level === 'low') {
          const n = num(r.result.remaining_images);
          const label = n === null ? '账户余额不足' : '约还能生成 ' + n + ' 张';
          attention.push({level: 'low', key: group.key, text: who + ' ' + label + (r.stale ? '（旧缓存）' : '')});
        } else if (r.level === 'low' || r.level === 'warn') {
          const what = r.kind === 'windows' ? [r.worst.group, r.worst.name].filter(Boolean).join(' ') + ' 剩 ' : r.kind === 'estimate' ? '估算剩 ' : '余额剩 ';
          attention.push({level: r.level, key: group.key, text: who + ' ' + what + percent(r.ratio)});
        }
      }
    }
    // 过期缓存只提醒一次：一组写名字，多组合并成一条。
    const stale = groups.filter(g => g.stale && !attention.some(a => a.key === g.key));
    if (stale.length === 1) attention.push({level: 'stale', key: stale[0].key, text: stale[0].title + ' 缓存已过期'});
    else if (stale.length > 1) attention.push({level: 'stale', key: stale[0].key, text: stale.length + ' 组账户的缓存已过期，建议全部刷新'});
    const rank = {error: 0, low: 1, warn: 2, stale: 3};
    attention.sort((a, b) => rank[a.level] - rank[b.level]);
    const sections = [{key: 'windows', title: '订阅窗口', groups: groups.filter(g => g.section === 'windows')},
      {key: 'wallets', title: '余额与用量', groups: groups.filter(g => g.section === 'wallets')}].filter(s => s.groups.length);
    return {updatedAt: data?.updated_at || '', busy: !!data?.busy, sections, groups, attention, counts};
  }
  const pad = n => String(n).padStart(2, '0');
  const format = {
    money(value) {
      const m = money(value); if (!m) return '—';
      const symbol = {CNY: '¥', USD: '$', EUR: '€'}[m.unit] || '';
      const text = m.amount.toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2});
      return symbol ? symbol + text : text + (m.unit ? ' ' + m.unit : '');
    },
    percent,
    // 今天 11:47 / 昨天 11:47 / 11-14 11:47
    when(value, now = Date.now()) {
      const t = time(value); if (t === null) return '';
      const d = new Date(t), today = new Date(now); today.setHours(0, 0, 0, 0);
      const clock = pad(d.getHours()) + ':' + pad(d.getMinutes()), day = Math.floor((today.getTime() - new Date(d).setHours(0, 0, 0, 0)) / 86400000);
      return day === 0 ? clock : day === 1 ? '昨天 ' + clock : (d.getMonth() + 1) + '-' + pad(d.getDate()) + ' ' + clock;
    },
    // 重置时间：45 分钟后重置 / 3 小时后重置 / 4 天后重置
    until(value, now = Date.now()) {
      const t = time(value); if (t === null) return '';
      const minutes = Math.round((t - now) / 60000);
      if (minutes <= 0) return '已过重置时间';
      if (minutes < 60) return minutes + ' 分钟后重置';
      if (minutes < 48 * 60) return Math.round(minutes / 60) + ' 小时后重置';
      return Math.round(minutes / 1440) + ' 天后重置';
    },
    absolute(value) { const t = time(value); if (t === null) return ''; const d = new Date(t); return (d.getMonth() + 1) + '-' + pad(d.getDate()) + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes()); },
    stateText: {unsupported: '无查询接口', unauthorized: '验证失败', error: '查询失败', idle: '尚未查询'},
  };
  return {build, format, level};
})();
// QUOTA_MODEL_END
const QF = mwQuota.format;
function quotaBar(ratio, label) {
  const bar = el('span', 'quota-bar');
  bar.setAttribute('role', 'progressbar'); bar.setAttribute('aria-label', label);
  bar.setAttribute('aria-valuemin', '0'); bar.setAttribute('aria-valuemax', '100'); bar.setAttribute('aria-valuenow', String(Math.round(ratio * 100)));
  const fill = el('span', 'quota-bar-fill'); fill.style.width = (ratio * 100).toFixed(1) + '%'; bar.append(fill);
  return bar;
}
function quotaWindowRows(windows) {
  const list = el('div', 'quota-windows');
  let group = null;
  for (const item of windows) {
    if (item.group && item.group !== group) { group = item.group; list.append(el('div', 'quota-window-group', group)); }
    const row = el('div', 'quota-window'); row.dataset.level = mwQuota.level(item.ratio);
    row.append(el('span', 'quota-window-name', item.name));
    if (item.ratio === null) { row.append(el('span', 'quota-bar quota-bar-unknown'), el('span', 'quota-window-value', '未知'), el('span', 'quota-window-reset', '')); list.append(row); continue; }
    row.append(quotaBar(item.ratio, (item.group ? item.group + ' ' : '') + item.name + ' 剩余'), el('strong', 'quota-window-value', '剩 ' + QF.percent(item.ratio)));
    const reset = el('span', 'quota-window-reset', item.resetAt ? QF.until(item.resetAt) : '');
    if (item.resetAt) reset.title = QF.absolute(item.resetAt) + ' 重置';
    row.append(reset); list.append(row);
  }
  return list;
}
function quotaFigure(label, value, sub, ratio, level) {
  const box = el('div', 'quota-figure'); box.dataset.level = level;
  const main = el('div', 'quota-main');
  main.append(el('span', 'quota-main-label', label), el('strong', 'quota-main-value', value));
  if (ratio !== null && ratio !== undefined) main.append(el('span', 'quota-main-ratio', '剩 ' + QF.percent(ratio)));
  box.append(main);
  if (ratio !== null && ratio !== undefined) box.append(quotaBar(ratio, label + ' 剩余比例'));
  if (sub) box.append(el('span', 'quota-main-sub', sub));
  return box;
}
function quotaReading(group, reading) {
  const box = el('div', 'quota-reading'); box.dataset.level = reading.level;
  if (group.readings.length > 1) box.append(el('div', 'quota-reading-name', reading.names.join('、')));
  if (reading.kind === 'windows') box.append(reading.windows.length ? quotaWindowRows(reading.windows) : el('p', 'quota-note', '窗口额度未知'));
  else if (reading.kind === 'balance') box.append(quotaFigure(reading.adapter === 'laozhang_image' ? '账户余额' : reading.scope === 'token' ? '该令牌余额' : '余额', QF.money(reading.balance), reading.used ? '累计已用 ' + QF.money(reading.used) : '', reading.ratio, reading.level));
  else if (reading.kind === 'used') box.append(quotaFigure(reading.usedLabel || (reading.scope === 'token' ? '该令牌已用' : '已用'), QF.money(reading.used), '', null, reading.level));
  else if (reading.kind === 'unknown') box.append(el('span', 'quota-badge', '额度未知'));
  else {
    box.append(el('span', 'quota-badge', reading.webOnly ? '余额仅网页可见' : QF.stateText[reading.state] || '查询失败'));
    if (reading.kind === 'estimate') { const e = reading.estimate; box.append(quotaFigure('本机估算', '≈' + QF.money(e.balance), (e.period === 'grant' ? '起始以来已用 ' : '本期已用 ') + QF.money(e.used) + (e.period === 'grant' ? ' / 一次性 ' : ' / 每月 ') + QF.money(e.total) + (e.resetAt ? ' · ' + QF.until(e.resetAt) : ''), e.ratio, reading.level)); }
  }
  if (reading.kind !== 'estimate' && reading.estimate) {
    const e = reading.estimate;
    box.append(e.error ? el('p', 'quota-error', '估算失败：' + e.error) : quotaFigure('本机估算', '≈' + QF.money(e.balance), (e.period === 'grant' ? '起始以来已用 ' : '本期已用 ') + QF.money(e.used) + (e.period === 'grant' ? ' / 一次性 ' : ' / 每月 ') + QF.money(e.total), e.ratio, mwQuota.level(e.ratio)));
  }
  if (reading.estimate && !reading.estimate.error) {
    const e = reading.estimate;
    if (e.note) box.append(el('p', 'quota-note', e.note));
    if (e.unpriced.length) box.append(el('p', 'quota-note', '未计价：' + e.unpriced.join('、')));
  }
  if (reading.adapter === 'laozhang_image' && reading.level === 'low') {
    box.append(el('strong', 'quota-error', '余额不足提醒 · 低于 ' + reading.result.threshold_images + ' 张'));
  }
  if (reading.error) box.append(el('p', 'quota-error', reading.error));
  for (const line of [...reading.extra, (reading.error || reading.kind === 'estimate') ? '' : reading.note].filter(Boolean)) box.append(el('p', 'quota-note', line));
  if (reading.link) { const link = el('p', 'quota-note'); link.append(webLink('打开官方用量或账单页', reading.link)); box.append(link); }
  return box;
}
function quotaFoldButton(group, folded) {
  const button = el('button', 'caption-button quota-fold', folded ? '展开' : '收起');
  button.type = 'button'; button.dataset.quotaFold = group.key; button.dataset.folded = folded ? '1' : '0';
  button.setAttribute('aria-expanded', folded ? 'false' : 'true');
  button.setAttribute('aria-label', (folded ? '展开 ' : '收起 ') + group.title);
  button.title = folded ? '展开后可查询；展开的卡片会随全部刷新一起查询' : '收起后不随全部刷新查询，也不显示错误';
  return button;
}
function quotaCard(group) {
  const card = el('article', 'quota-card'); card.dataset.key = group.key;
  const head = el('div', 'quota-card-head'), title = el('div', 'quota-card-title');
  title.append(el('strong', '', group.title));
  const subtitle = group.names.join('、');
  if (subtitle && subtitle !== group.title) title.append(el('span', 'quota-card-sub', subtitle));
  if (quotaState.collapsed.has(group.key)) {
    // Folded: one compact row, no readings, no errors, not part of "全部刷新".
    card.classList.add('is-collapsed'); card.dataset.level = 'folded';
    const meta = el('div', 'quota-meta'), checked = QF.when(group.checkedAt);
    meta.append(el('span', 'quota-when', '已收起 · 不随全部刷新' + (checked ? ' · 上次 ' + checked : '')), quotaFoldButton(group, true));
    head.append(title); card.append(head, meta);
    return card;
  }
  card.dataset.level = group.level;
  const refreshing = quotaIsRefreshing(group.probeIds);
  const button = el('button', 'caption-button', refreshing ? '刷新中…' : group.readings.every(r => r.state === 'idle') ? '查询' : '刷新');
  button.type = 'button'; button.disabled = refreshing; button.dataset.quotaRefresh = group.probeIds.join(',');
  if (refreshing) button.setAttribute('aria-busy', 'true');
  button.setAttribute('aria-label', '刷新 ' + group.title);
  head.append(title); card.append(head);
  // One row per account: readings (wallets, windows) sit side by side instead of stacking.
  const readings = el('div', 'quota-readings');
  for (const reading of group.readings) readings.append(quotaReading(group, reading));
  const merged = group.readings.find(r => r.accounts.length > 1);
  if (merged) readings.append(el('p', 'quota-note quota-merged', merged.accounts.length + ' 个来源读数一致，合并显示，不相加'));
  card.append(readings);
  // Time and refresh at the row end; staleness is a small tag here, explained once in the attention line.
  const meta = el('div', 'quota-meta'), checked = QF.when(group.checkedAt), idle = group.readings.every(r => r.state === 'idle');
  const when = el('span', 'quota-when', idle ? '尚未查询' : (checked ? checked + ' 查询' : '查询时间未知'));
  if (group.stale && !idle) { const tag = el('span', 'quota-stale', '旧缓存'); tag.title = '这条是上次的结果，刷新后更新'; when.append(' ', tag); }
  const actions = el('div', 'quota-actions');
  actions.append(quotaFoldButton(group, false), button);
  meta.append(when, actions);
  card.append(meta);
  if (group.aliases.length) {
    const details = el('details', 'quota-members');
    details.append(el('summary', '', group.aliases.length + ' 个 CLI 引用共用此额度'), el('p', 'quota-note', group.aliases.join('、')));
    card.append(details);
  }
  return card;
}
function quotaFolded(group) { return quotaState.collapsed.has(group.key); }
// Attention without folded cards: their errors and stale caches are intentionally out of sight.
function quotaAttentionItems(model) {
  const items = model.attention.filter(item => item.level !== 'stale' && !quotaState.collapsed.has(item.key));
  const stale = model.groups.filter(g => g.stale && !quotaFolded(g) && !items.some(a => a.key === g.key));
  if (stale.length === 1) items.push({level: 'stale', key: stale[0].key, text: stale[0].title + ' 缓存已过期'});
  else if (stale.length > 1) items.push({level: 'stale', key: stale[0].key, text: stale.length + ' 组账户的缓存已过期，建议全部刷新'});
  return items;
}
function renderQuota() {
  const list = $('quotaList');
  if (!list) return;
  const model = mwQuota.build(quotaState.data || {});
  const foldedCount = model.groups.filter(quotaFolded).length;
  list.replaceChildren();
  const updated = QF.when(model.updatedAt);
  if ($('quotaUpdated')) $('quotaUpdated').textContent = (updated ? '最近查询 ' + updated + ' · ' + model.counts.groups + ' 组账户' : '尚未查询 · 点击刷新获取额度') +
    (foldedCount ? '（' + foldedCount + ' 组已收起）' : '');
  const strip = $('quotaAttention'), attention = quotaAttentionItems(model);
  if (strip) {
    strip.replaceChildren(); strip.hidden = !attention.length;
    if (attention.length) strip.append(el('span', 'quota-attention-title', '需要留意'));
    for (const item of attention) {
      const chip = el('button', 'quota-chip', item.text); chip.type = 'button'; chip.dataset.level = item.level;
      chip.addEventListener('click', () => { const card = list.querySelector('[data-key="' + CSS.escape(item.key) + '"]'); if (card) { card.scrollIntoView({block: 'nearest', behavior: 'smooth'}); card.classList.remove('quota-flash'); void card.offsetWidth; card.classList.add('quota-flash'); } });
      strip.append(chip);
    }
  }
  if (!model.groups.length) { list.append(el('p', 'quota-empty', '还没有配置模型来源。')); return; }
  for (const section of model.sections) {
    const block = el('section', 'quota-section'); block.setAttribute('aria-label', section.title);
    block.append(el('h3', 'quota-section-title', section.title));
    const grid = el('div', 'quota-grid');
    // Folded cards sit at the end of their section so the live ones stay on top.
    for (const group of [...section.groups.filter(g => !quotaFolded(g)), ...section.groups.filter(quotaFolded)]) grid.append(quotaCard(group));
    block.append(grid); list.append(block);
  }
  quotaToolbar();
}
function quotaToolbar() {
  const button = $('refreshQuota'), label = $('refreshQuotaLabel');
  if (button) { button.disabled = quotaState.allRunning; if (quotaState.allRunning) button.setAttribute('aria-busy', 'true'); else button.removeAttribute('aria-busy'); }
  if (label) label.textContent = quotaState.allRunning ? '刷新中…' : '全部刷新';
}
// While any card is refreshing, read the shared cache so finished sources show up before slow ones.
function quotaPolling() {
  // Also keep reading while another window/refresh still has sources in flight (snapshot "refreshing").
  const active = () => quotaState.pending.size || (quotaState.data?.refreshing || []).length;
  if (active() && !quotaState.poll) {
    quotaState.poll = setInterval(async () => {
      if (!active() || !$('quotaDialog')?.open) { clearInterval(quotaState.poll); quotaState.poll = null; return; }
      try { acceptQuota(await api('/api/quota')); renderQuota(); } catch {}
    }, 1200);
  } else if (!active() && quotaState.poll) { clearInterval(quotaState.poll); quotaState.poll = null; }
}
function quotaExpandedTargets() {
  const groups = mwQuota.build(quotaState.data || {}).groups;
  const open = groups.filter(g => !quotaFolded(g));
  return {ids: [...new Set(open.flatMap(g => g.probeIds))], groups: open.length, folded: groups.length - open.length};
}
function quotaRefreshSummary(data, ids) {
  const accounts=(data.accounts||[]).filter(account=>!ids||account.ids.some(id=>ids.includes(id)));
  if(!accounts.length)return '没有可刷新的来源。';
  const counts={ok:0,failed:0,unsupported:0,idle:0};
  for(const account of accounts){const status=account.result?.status;if(status==='ok')counts.ok++;else if(status==='unsupported')counts.unsupported++;else if(status==='error'||status==='unauthorized')counts.failed++;else counts.idle++;}
  return '刷新完成：'+counts.ok+' 项成功'+(counts.failed?'，'+counts.failed+' 项失败':'')+(counts.unsupported?'，'+counts.unsupported+' 项不支持':'')+(counts.idle?'，'+counts.idle+' 项未查询':'')+'。';
}
async function loadQuota(refresh, ids) {
  const status = $('quotaStatus');
  if (!refresh) {
    if (quotaState.loading) return;
    quotaState.loading = true;
    if (status && !quotaState.pending.size) status.textContent = '正在读取上次结果…';
    try {
      acceptQuota(await api('/api/quota'));
      if (status && !quotaState.pending.size) status.textContent = '打开显示上次结果，刷新才查询。';
    } catch (error) {
      if (status) status.textContent = '读取未完成：' + (error && error.message ? error.message : '请稍后重试。');
    } finally { quotaState.loading = false; renderQuota(); }
    return;
  }
  const all = !ids;
  if (all && quotaState.allRunning) return;
  if (all && !quotaState.data) { try { acceptQuota(await api('/api/quota')); } catch {} }
  const plan = all ? quotaExpandedTargets() : {ids, groups: 1, folded: 0};
  const targets = plan.ids.filter(id => !quotaState.pending.has(id));
  if (!targets.length) {
    if (status) status.textContent = all ? (plan.folded ? '没有展开的卡片需要刷新；' + plan.folded + ' 组收起的卡片不随全部刷新查询。' : '没有可刷新的来源。') : '这张卡片正在刷新。';
    return;
  }
  for (const id of targets) quotaState.pending.add(id);
  if (all) quotaState.allRunning = true;
  if (status) status.textContent = all ? '正在并行刷新 ' + plan.groups + ' 组账户，先查完的先显示…' + (plan.folded ? '（跳过 ' + plan.folded + ' 组收起的卡片）' : '')
    : '正在刷新选中的来源；其他卡片可以同时刷新。';
  renderQuota(); quotaPolling();
  try {
    // The backend caps one call at 64 ids; larger pages are split into parallel calls.
    const chunks = [];
    for (let i = 0; i < targets.length; i += 60) chunks.push(targets.slice(i, i + 60));
    const answers = await Promise.all(chunks.map(part => api('/api/quota', {action: 'refresh', ids: part})));
    for (const data of answers) acceptQuota(data);
    const latest = quotaState.data || answers.at(-1);
    if (status) status.textContent = quotaRefreshSummary(latest, targets) + (all && plan.folded ? '已跳过 ' + plan.folded + ' 组收起的卡片。' : '') +
      (answers.some(data => data.busy) ? ' 部分来源正由另一次刷新查询，完成后会自动显示。' : '') +
      ([...quotaState.pending].some(id => !targets.includes(id)) ? ' 其他卡片仍在刷新…' : '');
  } catch (error) {
    if (status) status.textContent = '刷新未完成：' + (error && error.message ? error.message : '请稍后重试。');
  } finally {
    for (const id of targets) quotaState.pending.delete(id);
    if (all) quotaState.allRunning = false;
    quotaPolling(); renderQuota();
  }
}
async function toggleQuotaFold(key, fold) {
  const previous = new Set(quotaState.collapsed);
  if (fold) quotaState.collapsed.add(key); else quotaState.collapsed.delete(key);
  quotaState.folding = (quotaState.folding || 0) + 1;
  renderQuota();
  try {
    const data = await api('/api/quota', {action: 'collapse', key, collapsed: fold});
    quotaState.collapsed = new Set((data.collapsed || []).map(String));
    if (quotaState.data) quotaState.data.collapsed = [...quotaState.collapsed];
  } catch (error) { quotaState.collapsed = previous; throw error; }
  finally { quotaState.folding--; renderQuota(); }
}
async function openQuota() {
  $('quotaDialog').showModal();
  // Opening is always cache-only; network/CLI probes require an explicit refresh.
  await loadQuota(false);
}
if ($('openQuota')) $('openQuota').addEventListener('click', () => guarded(openQuota));
if ($('refreshQuota')) $('refreshQuota').addEventListener('click', () => guarded(() => loadQuota(true)));
if ($('quotaList')) $('quotaList').addEventListener('click', event => {
  const element = event.target instanceof Element ? event.target : null;
  const fold = element ? element.closest('[data-quota-fold]') : null;
  if (fold) { guarded(() => toggleQuotaFold(fold.dataset.quotaFold, fold.dataset.folded !== '1')); return; }
  const target = element ? element.closest('[data-quota-refresh]') : null;
  if (!target || target.disabled) return;
  guarded(() => loadQuota(true, target.dataset.quotaRefresh.split(',')));
});
// QUOTA_END
