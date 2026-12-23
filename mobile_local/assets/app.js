'use strict';
const $=id=>document.getElementById(id);
const main=$('main'), composer=$('composer'), bar=$('bar'), sheet=$('sheet');
function el(tag,cls,text){
  const n=document.createElement(tag); if(cls)n.className=cls;
  if(text!=null)n.textContent=String(text);return n;
}
const paths={
 chat:'M21 15a4 4 0 0 1-4 4H9l-6 3V7a4 4 0 0 1 4-4h10a4 4 0 0 1 4 4z M8 9h8 M8 13h5',
 term:'M4 4h16a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2 M6 9l3 3-3 3 M12 15h5',
 files:'M3 19V6a2 2 0 0 1 2-2h5l3 3h6a2 2 0 0 1 2 2v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1 M3 10h18',
 tasks:'M10 5h10 M10 12h10 M10 19h10 M3 5l1.5 1.5 3-3 M3 12l1.5 1.5 3-3 M3 19l1.5 1.5 3-3',
 settings:'M4 7h9 M17 7h3 M4 17h3 M11 17h9 M13 7a2 2 0 1 0 4 0 2 2 0 1 0-4 0 M7 17a2 2 0 1 0 4 0 2 2 0 1 0-4 0',
 clock:'M3 11a9 9 0 1 1 2 7 M3 5v6h6 M12 7v5l3 2',
 plus:'M5 12h14 M12 5v14',down:'M6 9l6 6 6-6',next:'M9 6l6 6-6 6',close:'M6 6l12 12 M6 18L18 6',
 up:'M12 19V5 M5 12l7-7 7 7',stop:'M6 6h12v12H6z',check:'M4 13l5 5L20 6',
 doc:'M5 3h9l5 5v13H5z M14 3v6h5 M9 13h6 M9 17h5',edit:'M4 20l4-1 12-12-3-3L5 16z M14 7l3 3',
 model:'M12 2l9 5v10l-9 5-9-5V7z M3 7l9 5 9-5 M12 12v10',
 export:'M5 15v5h14v-5 M12 4v11 M7 9l5-5 5 5',more:'M5 12h.2 M12 12h.2 M19 12h.2',
 attach:'M20 11L11 20a5.5 5.5 0 0 1-8-8L13 2a4 4 0 0 1 6 6L9 18a2 2 0 0 1-3-3l9-9'
};
function icon(id){
  const ns='http://www.w3.org/2000/svg',s=document.createElementNS(ns,'svg'),p=document.createElementNS(ns,'path');
  p.setAttribute('d',paths[id]);s.setAttribute('viewBox','0 0 24 24');s.classList.add('icon');s.append(p);return s;
}
function toast(text){
  const t=$('toast');t.hidden=false;t.textContent=String(text);clearTimeout(toast.timer);
  toast.timer=setTimeout(()=>t.hidden=true,String(text).length<22?1800:3500);
}
function guard(fn){return async(...args)=>{try{return await fn(...args)}catch(e){toast(e.message||e)}}}
function btn(text,fn,cls='',symbol){
  const n=el('button',cls);n.type='button';n.onclick=guard(fn);
  if(symbol)n.append(icon(symbol));if(text)n.append(el('span','ellipsis',text));return n;
}
function group(cls,...nodes){const n=el('div',cls);n.append(...nodes);return n}
function row(title,desc,fn,symbol,tail='next'){
  const b=btn('',fn,'item',symbol),d=group('grow',el('b','ellipsis',title));
  if(desc)d.append(el('small','ellipsis',desc));b.append(d);if(tail)b.append(icon(tail));return b;
}
function input(id,value='',hint='',type='text'){
  const n=el(type==='area'?'textarea':'input');n.id=id;if(type!=='area') n.type=type;
  // IMEs can still replace whole commands and case-sensitive names with spellcheck disabled.
  n.setAttribute('autocorrect','off');n.setAttribute('autocapitalize','none');
  n.value=value;n.placeholder=hint;n.spellcheck=false;n.autocomplete='off';return n;
}
function select(id,options,value){
  const n=el('select');n.id=id;for(const [key,val] of options)n.add(new Option(val,key));
  n.value=value||'';if(n.selectedIndex<0)n.selectedIndex=0;return n;
}
function field(title,n){const l=el('label','',title);l.htmlFor=n.id;return group('',l,n)}
function heading(title,action){const h=group('head',el('h2','',title));if(action)h.append(action);return h}
function hint(text){return el('p','muted',text)}
function endScroll(){requestAnimationFrame(()=>main.scrollTop=main.scrollHeight)}
function copy(text){return rpc('copy',{text}).then(()=>toast('已复制'))}
function uid(){return Array.from(crypto.getRandomValues(new Uint32Array(4)),x=>x.toString(16).padStart(8,'0')).join('')}
function date(t){return new Date(t).toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'})}
let dismiss=null;
function close(force=false){
  if(force!==true && dismiss && !dismiss())return;
  dismiss=null;$('shade').hidden=true;sheet.replaceChildren();
}
function modal(title,...nodes){
  dismiss=null;sheet.replaceChildren(heading(title,btn('关闭',()=>close(),'compact')),...nodes);
  $('shade').hidden=false;sheet.scrollTop=0;
}
$('shade').onclick=e=>{if(e.target===$('shade'))close()};
function promptText(title,initial,ok,multi=false){
  const n=input('value',initial,'',multi?'area':'text');
  modal(title,n,group('actions',btn('取消',()=>close(),'secondary'),btn('保存',async()=>{
    const value=n.value.trim();if(!multi && !value)throw Error('请填写内容');
    await ok(value);if(n.isConnected)close(true);
  },'primary')));
  n.focus();
}
function confirmAction(title,detail,action,caption='确认'){
  modal(title,hint(detail),group('actions',btn('取消',()=>close(),'secondary'),btn(caption,async()=>{
    close(true);await action();
  },'primary')));
}
const requests=new Map(),jobs=new Map(),chats=new Map(),terms=new Map();
let port,counter=0,index,profiles,device,tab='chat',dir='',viewId=0;
function rpc(op,args={},job,chunk){
  return new Promise((resolve,reject)=>{
    if(args.project && args.dev===undefined)args.dev=!!index.projects.find(p=>p.id===args.project)?.dev;
    if(job?.stopped){reject(Error('已停止'));return}
    const id=++counter;if(job)job.request=id;
    requests.set(id,{resolve,reject,chunk});
    port.postMessage(JSON.stringify({...args,op,id}));
  });
}
window.addEventListener('message',e=>{
  if(port||e.data!=='mw'||!e.ports[0])return;
  port=e.ports[0];
  port.onmessage=event=>{
    const m=JSON.parse(event.data);
    if(m.back){
      if(!$('shade').hidden)close();
      else if(tab==='files'&&dir)openDir(parentDir(dir));
      else if(tab!=='chat')go('chat');else rpc('home');return;
    }
    const req=requests.get(m.id);if(!req)return;
    if('chunk' in m){req.chunk?.(m.chunk);return}
    requests.delete(m.id);
    if(m.error)req.reject(Error(m.error));else req.resolve(m.value);
  };
  boot().catch(e=>main.replaceChildren(heading('工作区未能打开'),hint(e.message),hint('原有记录未被重置。请重启应用或检查系统存储。')));
});
function project(){return index.projects.find(x=>x.id===index.current)}
function thread(){return index.threads.find(x=>x.id===project().active)}
function profile(id){return profiles.find(x=>x.id===id)}
function newThread(p){
  const t={id:uid(),project:p.id,title:'新对话',time:Date.now(),mode:'full',provider:index.default||'',effort:'',draft:''};
  index.threads.unshift(t);p.active=t.id;chats.set(t.id,{id:t.id,items:[]});return t;
}
function newProject(name,id=uid()){
  const p={id,name,notes:'',tasks:[],cwd:'',timeout:90};
  index.projects.unshift(p);index.current=p.id;newThread(p);return p;
}
function persist(chat){return rpc('save',{index,chat}).catch(e=>{
  $('toast').hidden=false;toast('保存失败 · '+e.message);throw e;
})}
function saveSoon(){clearTimeout(saveSoon.timer);saveSoon.timer=setTimeout(guard(()=>persist()),220)}
async function load(id,cache){
  if(!cache.has(id)){
    const data=await rpc('load',{chatId:id})||{id,items:[]};
    if(!cache.has(id))cache.set(id,data);
  }
  return cache.get(id);
}
const tabs={chat:'对话',term:'终端',files:'文件',tasks:'项目',settings:'设置'};
async function boot(){
  device=await rpc('init');profiles=device.profiles;
  $('toast').setAttribute('aria-live','polite');
  index=device.index||{schema:1,projects:[],threads:[],default:''};
  if(!index.projects.length){newProject('我的项目');await persist()}
  $('project').onclick=projects;
  $('threads').append(icon('clock'));$('threads').onclick=()=>historySheet();
  $('new').append(icon('plus'));$('new').onclick=guard(async()=>{newThread(project());await persist();go('chat')});
  for(const [key,name] of Object.entries(tabs)){
    const b=btn(name,()=>go(key),'',key);b.id='tab-'+key;
    b.hidden=device.integrated&&key==='settings';
    document.querySelector('nav').append(b);
  }
  document.addEventListener('visibilitychange',()=>{if(document.hidden)guard(()=>persist())()});
  document.addEventListener('click',e=>{
    const a=e.target.closest('a');if(a){e.preventDefault();if(/^https?:/.test(a.href))copy(a.href)}
  });
  go('chat');
}
function updateHeader(){
  $('project').replaceChildren(el('b','ellipsis',project().name));
  if(project().dev)$('project').append(el('span','stamp','开发'));
  else $('project').append(icon('down'));
  $('project').ariaLabel='切换项目 · '+project().name;
  $('threads').toggleAttribute('data-active',jobs.size>0);
}
const go=guard(async (key,background=false)=>{
  tab=key;const serial=++viewId;
  const header=$('project').parentElement;
  if(key==='chat')$('project').after(bar);else header.after(bar);
  $('threads').hidden=$('new').hidden=device.integrated||key!=='chat';
  header.querySelector(':scope > .grow').hidden=key==='chat';
  updateHeader();if(!background)close(true);
  for(const k of Object.keys(tabs)){
    const b=$('tab-'+k);
    b.classList.toggle('on',k===key);
    if(k===key)b.setAttribute('aria-current','page');else b.removeAttribute('aria-current');
  }
  main.replaceChildren();main.scrollTop=0;composer.replaceChildren();bar.replaceChildren();
  bar.hidden=composer.hidden=true;
  if(key==='chat'){
    const t=thread(),c=await load(t.id,chats);if(serial===viewId)renderChat(t,c);
  }else if(key==='term'){
    const p=project(),term=await load('term-'+p.id,terms);if(serial===viewId)renderTerm(p,term);
  }else if(key==='files')await listDir(serial);
  else if(key==='tasks')tasks();
  else settings();
});
function projects(){
  const list=group('menu');
  for(const p of index.projects){
    const count=index.threads.filter(t=>t.project===p.id&&!t.archived).length;
    list.append(row(p.name,(p.dev?'Termux':'Android')+' · '+count+' 个对话 · '+p.tasks.filter(x=>!x.done).length+' 项待办',async()=>{
      index.current=p.id;dir='';await persist();go(tab);
    },'files',project()===p?'check':'next'));
  }
  modal('切换项目',list,btn('新建项目',()=>promptText('新建本机项目','',async name=>{
    newProject(name);dir='';await persist();go('chat')
  }),'primary block','plus'),btn('新建开发项目',()=>devProject(),'link block','term'));
}
function historySheet(archive=false){
  const q=input('filter','','搜索标题或最近的对话内容'),list=group('menu');
  function show(){
    list.replaceChildren();
    for(const t of index.threads.filter(t=>t.project===project().id&&!!t.archived===archive)
      .sort((a,b)=>b.time-a.time)){
      if(!(t.title+' '+(t.preview||'')).toLowerCase().includes(q.value.toLowerCase()))continue;
      const r=row(t.title,(jobs.has(t.id)?'进行中 · ':'')+date(t.time)+' · '+(t.preview||'暂无消息'),async()=>{
        t.archived=false;project().active=t.id;await persist();go('chat');
      },'chat',thread()===t?'check':'next');
      if(thread()===t)r.classList.add('chosen');list.append(r);
    }
    if(!list.children.length)list.append(hint('暂无匹配的对话'));
  }
  q.oninput=show;show();
  modal(archive?'归档 · 点按恢复':'会话历史',q,list,
    btn(archive?'返回当前会话':'已归档',()=>historySheet(!archive),'link'));
}
function tasks(){
  const p=project(),list=group('menu'),notes=group('card',heading('项目记忆',btn('编辑',()=>promptText('项目记忆',p.notes,async v=>{
    p.notes=v;await persist();go('tasks');
  },true),'link','edit')),hint('本项目每次请求会带上这段文字。请勿填写密钥。'),el('pre','',p.notes||'还没有项目记忆'));
  main.append(heading(p.name,btn('重命名',()=>promptText('项目名称',p.name,async v=>{
    p.name=v;await persist();go('tasks');
  }),'link')),notes,heading('工作清单',btn('添加',()=>promptText('新增待办','',async text=>{
    p.tasks.unshift({text,done:false});await persist();go('tasks');
  }),'link','plus')),list);
  for(const item of p.tasks){
    const mark=btn(item.done?'完成':'待办',async()=>{item.done=!item.done;await persist();go('tasks')},item.done?'tint compact':'secondary compact');
    list.append(group('row',mark,btn(item.text,()=>{thread().draft=item.text;saveSoon();go('chat')},'grow item'),
      btn('',()=>promptText('修改待办',item.text,async v=>{item.text=v;await persist();go('tasks')}),'iconbtn','edit')));
  }
  if(!p.tasks.length)list.append(hint('点按任务文字可放入当前对话草稿。'));
  main.append(el('div','subhead','本机运行中'),...Array.from(jobs.values(),j=>row(j.label,j.status,async()=>{
    index.current=j.p.id;dir='';if(j.t)j.p.active=j.t.id;await persist();go(j.t?'chat':'term')
  },j.t?'chat':'term')));
  if(!jobs.size)main.append(hint('暂无任务'));
}

function settings(){
  main.append(heading(device.integrated?'Mobile 设置':'手机设置',btn('完成',()=>go('chat'),'link')),developmentMenu());
  main.append(heading('工作偏好'),group('menu',row('完成度优先',index.qualityFirst?'已启用 · 简体中文、核对事实、验证与回退':'点击启用 · 适用于手机 API 和 CLI 对话',()=>confirmAction(
    index.qualityFirst?'停用手机工作偏好？':'启用完成度优先？',
    '每轮给所选模型附加通用工作偏好。总监建议仍按会话单独开关，不会自动用其他模型。正在运行的任务不变。',
    async()=>{index.qualityFirst=!index.qualityFirst;await persist();go('settings')},index.qualityFirst?'停用':'启用'),'settings')));
  main.append(heading('模型来源',btn('添加来源',()=>providerForm(),'link','plus')));
  const list=group('menu');
  for(const p of profiles)list.append(row(p.name+(p.id===index.default?' · 默认':''),p.model+' · '+p.protocol,()=>providerForm(p),'model'));
  if(profiles.length)main.append(list);
  else main.append(hint('支持兼容 API 或手机上的模型服务。'));
  const details=el('details','environment');
  details.append(el('summary','','设备与命令设置'),group('menu',
    row('Android '+device.android+' · '+device.device,(device.integrated?'MW 工作台 ':'MW 本机 ')+device.version,()=>go('term'),'term'),
    row('命令超时',project().timeout+' 秒 · 本项目',()=>promptText('命令超时（1–600 秒）',project().timeout,async text=>{
      const n=Number(text);if(!Number.isInteger(n)||n<1||n>600)throw Error('请输入 1–600 的整数');
      project().timeout=n;await persist();go('settings')
    }),'clock')),
    hint('普通项目在工作台，开发项目在 Termux。卸载前请先导出。'));
  main.append(details,hint('发送时，所选模型会收到对话上下文、项目记忆和工具回执。'));
}
function ensureIdle(id){
  if(id && [...jobs.values()].some(j=>j.t && [j.t.provider,j.t.reviewer].includes(id)))
    throw Error('此来源正在使用，请先停止任务');
}
function providerForm(p={}){
  const name=input('sourceName',p.name,'例如 日常模型'), url=input('baseUrl',p.baseUrl,'https://服务地址/v1','url'),
    proto=select('protocol',[['chat','Chat Completions'],['responses','Responses'],['anthropic','Anthropic Messages']],p.protocol),
    model=input('model',p.model,'填写服务提供的模型 ID'),key=input('key','',p.hasKey?'留空保留现有密钥':'本地服务可留空','password');
  const clear=input('clearKey','','','checkbox'),def=input('default','','','checkbox');def.checked=!profiles.length||index.default===p.id;
  const label=(box,text)=>{const n=el('label');n.append(box,' '+text);return n};
  const formData=()=>({id:p.id,name:name.value,baseUrl:url.value,protocol:proto.value,model:model.value,key:key.value,clearKey:clear.checked});
  const save=btn('保存来源',async()=>{
    ensureIdle(p.id);
    save.disabled=true;
    try{
      const res=await rpc('profile',{profile:formData()});
      key.value='';profiles=res.profiles;
      if(def.checked||!index.default)index.default=res.id;
      const current=thread();
      if(!current.cli&&!profile(current.provider)&&current.title==='新对话'&&!current.preview)current.provider=res.id;
      await persist();await go(tab);toast('来源已保存');
      if(tab==='chat'&&current.provider!==res.id&&!jobs.has(current.id))conversationSettings(current);
    }finally{save.disabled=false}
  },'primary');
  modal(p.id?'编辑来源':'添加模型来源',field('显示名称',name),field('协议',proto),field('基础地址',url),
    hint('包括服务要求的版本路径，末尾不加接口名。仅本机 127.0.0.1 或 localhost 可用 HTTP。'),
    field('API 密钥',key),field('模型 ID',model));
  {
    const models=group('');
    const discover=btn('获取模型列表',async()=>{
      discover.disabled=true;
      models.replaceChildren(hint('正在读取…'));try{
        const items=await rpc('models',{profile:formData()});
        models.replaceChildren();
        const q=input('filter','','搜索模型'),result=group('menu');models.append(q,result);
        function refresh(){
          const hits=items.filter(s=>s.toLowerCase().includes(q.value.toLowerCase())).slice(0,60);
          result.replaceChildren(...hits.map(s=>row(s,'',()=>{model.value=s;models.replaceChildren()})));
          if(!hits.length)result.append(hint('无匹配模型，可手动填写'));
        }
        q.oninput=refresh;refresh();
      }catch(e){models.replaceChildren(hint(e.message))}finally{discover.disabled=false}
    },'link');
    sheet.append(discover,models);
    if(p.hasKey)sheet.append(label(clear,'清除保存的密钥'));
  }
  if(index.default!==p.id || !p.id)sheet.append(label(def,'设为新对话的默认来源'));
  const actions=group('actions',save);
  if(p.id)actions.prepend(btn('移除',()=>confirmAction('移除 '+p.name+'？','同时移除其密钥。历史对话和本机文件保留。',async()=>{
    ensureIdle(p.id);profiles=await rpc('forget',{profileId:p.id});if(index.default===p.id)index.default=profiles[0]?.id||'';
    for(const t of index.threads){if(t.provider===p.id)t.provider='';if(t.reviewer===p.id)t.reviewer=''}
    await persist();go(tab);
  },'移除'),'danger'));
  sheet.append(actions);
}
function tool(p,name,args,job,chunk){return rpc('tool',{project:p.id,name,args},job,chunk)}
function parentDir(d){return d.split('/').slice(0,-1).join('/')}
function openDir(d){dir=d;go('files')}
function size(n){return n>=1073741824?(n/1073741824).toFixed(2)+' GiB':n>=1048576?(n/1048576).toFixed(1)+' MiB':n>=1024?(n/1024).toFixed(1)+' KiB':n+' B'}
async function listDir(serial){
  const p=project(),base=dir,at=name=>(base?base+'/':'')+name;
  main.append(heading('项目文件',btn('导入',async()=>{
    const path=await rpc('import',{project:p.id,path:base});if(path){toast('已导入 '+path);if(serial===viewId)go('files')}
  },'link','attach')));
  const path=btn(base?'‹  '+base:'项目根目录',()=>openDir(parentDir(base)),'secondary compact grow');
  main.append(group('row',path,btn('新建',()=>modal('新建',
    row('文本文件','',()=>editor(p,base),'doc'),
    row('文件夹','',()=>promptText('文件夹名称','',async name=>{
      await tool(p,'mkdir',{path:at(name)});go('files')
    }),'files')),'tint compact','plus'),
    btn('搜索',()=>searchFiles(p,base),'secondary compact')));
  if(p.dev)main.append(group('chips',btn('Git 变更',()=>gitPanel(p)),btn('新建 Python',()=>editor(p,base,null,'main.py')),
    btn('新建 JavaScript',()=>editor(p,base,null,'index.js'))));
  const wait=hint('正在读取文件…');main.append(wait);
  let res;
  try{res=await tool(p,'list_files',{path:base||'.'})}
  catch(e){wait.textContent=e.message;main.append(btn('返回根目录',()=>openDir(''),'link'));return}
  if(serial!==viewId)return;wait.remove();
  const list=group('menu');
  for(const entry of res.entries){
    if(entry.dir)list.append(row(entry.name,'文件夹',()=>openDir(entry.path),'files'));
    else {
      const r=row(entry.name,size(entry.size)+' · '+date(entry.mtime),()=>openText(p,entry.path),'doc',null);
      r.classList.add('grow');
      const out=btn('',()=>exportFile(p,entry.path),'iconbtn','export');out.ariaLabel='导出 '+entry.name;
      list.append(group('row',r,out));
    }
  }
  if(!res.entries.length)list.append(hint('目录是空的。可以在这里新建文件，或从手机导入副本。'));
  main.append(list);
  if(res.truncated)main.append(hint('条目过多，当前仅显示一部分。'));
  main.append(btn('在此目录打开终端',async()=>{p.cwd=base;await persist();go('term')},'link','term'),
    hint('对话工具、终端和编辑器共用这些文件。点右侧箭头可导出副本。'));
}
async function exportFile(p,path){
  if(await rpc('export',{project:p.id,path}))toast('已导出副本');
}
function searchFiles(p,base){
  const n=input('query','','搜索文本内容'),result=group('menu');
  modal('搜索当前目录',group('row',n,btn('搜索',async()=>{
    const data=await tool(p,'search_files',{path:base||'.',query:n.value});
    result.replaceChildren(...data.matches.map(hit=>row(hit.path+' · 第 '+hit.line+' 行',hit.text,()=>openText(p,hit.path),'doc')));
    if(!data.matches.length)result.append(hint('无匹配结果'));
    if(data.truncated||data.skipped)result.append(hint('部分文件未检索，已跳过 '+data.skipped+' 项'));
  },'primary')),result);n.focus();
}
async function openText(p,path){
  const serial=viewId;
  if(isImage(path)){
    const data=await rpc('image',{project:p.id,path});
    if(serial!==viewId)return;
    const preview=el('img','preview');preview.src=data.url;preview.alt=path;
    modal('图片预览',hint(path+' · '+data.width+' × '+data.height),preview,
      group('actions',btn('导出原图',()=>exportFile(p,path),'secondary','export'),
        btn('附加到对话',async()=>{
          if(jobs.has(thread().id))throw Error('请先等待当前对话结束');
          thread().attached=path;await persist();go('chat');
        },'primary','attach')));
    return;
  }
  const data=await tool(p,'read_file',{path,limit:1048576});
  if(serial===viewId)editor(p,'',data);
}
function isImage(path){return /\.(png|jpe?g|webp)$/i.test(path||'')}
function shellQuote(s){return "'"+s.replaceAll("'","'\\''")+"'"}
function editor(p,base,data,suggested=''){
  const path=input('filename',data?.path|| (base?base+'/':'')+suggested,'文件名，例如 notes.md'),n=input('edit',data?.content||'','请输入内容','area');
  path.readOnly=!!data;n.readOnly=!!data?.truncated;n.className='mono';
  const actions=group('actions');
  if(data)actions.append(btn('导出',()=>exportFile(p,data.path),'secondary','export'));
  const save=btn('保存文件',async()=>{
    if(!path.value.trim())throw Error('请填写文件名');
    save.disabled=true;
    try{
      const content=data?.content.includes('\r\n')?n.value.replace(/\n/g,'\r\n'):n.value;
      await tool(p,'write_file',{path:path.value,content,sha256:data?.sha256});
      toast('已保存 '+path.value);go('files');
    } finally{save.disabled=false}
  },'primary');
  if(!n.readOnly)actions.append(save);
  modal(data?'查看与编辑':'新建文本文件',path,el('p'),n,actions);
  const initial=n.value;
  if(data && !n.readOnly && (/\.sh$/i.test(data.path)||p.dev&&/\.(py|[cm]?js)$/i.test(data.path))){
    sheet.append(btn('在终端运行脚本',async()=>{
      if(n.value!==initial)throw Error('请先保存修改');
      if(jobs.has('term-'+p.id))throw Error('项目终端当前正在运行');
      if(p.command?.trim())throw Error('请先处理终端中未执行的命令');
      const interpreter=/\.py$/i.test(data.path)?'python':/\.[cm]?js$/i.test(data.path)?'node':'sh';
      p.cwd='';p.command=interpreter+' '+shellQuote('./'+data.path);await persist();go('term');
      toast('已放入终端，核对后点发送运行');
    },'link block','term'));
  }
  dismiss=()=>{
    if(n.value===initial)return true;
    if(!$('discard')){const b=btn('放弃未保存内容并关闭',()=>close(true),'danger block');b.id='discard';sheet.append(b);b.scrollIntoView()}
    return false;
  };
  if(n.readOnly)sheet.append(hint('仅预览开头 1 Mi 个字符，已禁用覆盖。'));
  if(!data)path.focus();
}
function compose(placeholder,value,oninput,send,controls,busy=false){
  composer.hidden=false;
  const n=input('prompt',value||'',placeholder,'area');
  let resize;
  n.rows=1;n.oninput=()=>{
    oninput(n.value);
    if(!resize)resize=requestAnimationFrame(()=>{
      resize=0;if(!n.isConnected)return;
      n.style.height='auto';n.style.height=Math.min(n.scrollHeight+1,innerHeight*.24)+'px';
    });
  };
  n.onkeydown=e=>{if(e.key==='Enter'&&e.ctrlKey&&!e.isComposing&&!busy){e.preventDefault();action.click()}};
  const action=btn('',()=>send(n.value),busy?'danger':'primary',busy?'stop':'up');
  // Keep the IME from moving the send button between touch and click.
  action.onmousedown=e=>e.preventDefault();
  action.id=busy?'stop':'send';action.ariaLabel=busy?'停止':'发送';
  composer.append(group('compose',n,group('controls',...controls,el('div','grow'),action)));
  if(n.value)n.oninput();
}
function stopJob(job){
  job.stopped=true;job.approve?.(false);if(job.request)rpc('cancel',{target:job.request});
  toast('正在停止');
}
function setPrompt(s){const n=$('prompt');n.value=s;n.oninput();n.focus()}
function renderTerm(p,term){
  const job=jobs.get(term.id);
  bar.hidden=false;
  bar.append(btn('~/'+(p.cwd||''),()=>promptText('工作目录 · 相对项目根目录',p.cwd||'.',async d=>{
    const data=await tool(p,'list_files',{path:d});p.cwd=data.path==='.'?'':data.path;await persist();go('term');
  }),'secondary','files'),btn(p.dev?'Termux · Bash':'Android · sh',()=>devPanel(),'tint compact','term'));
  if(!term.items.length){
    main.append(group('terminal',el('div','caption',p.dev?'MW  /  TERMUX':'MW  /  ANDROID SHELL'),el('h2','',device.device),
      el('p','muted',p.dev?'开发项目 · 文件与 CLI 共用当前目录':'在此设备运行，工作目录为当前项目。'),el('div','cmd mono','$  _')),
      hint(p.dev?'每条命令启动独立 Bash。需要交互或登录时点「交互终端」。':'每条命令使用独立的 /system/bin/sh。点上方路径切换目录，多条命令可一起执行。'),
      hint(p.dev?'Termux 命令能访问其账户文件和网络，只运行你信任的内容。':device.integrated?'手动命令可访问本机文件和电脑连接口令。只运行你信任的命令。模型执行命令请用开发项目。':'命令以 MW 应用身份运行，可以联网并访问其他项目。请先核对粘贴的内容。'));
    main.append(p.dev?cliMenu(p):row('配置手机开发环境','Python、Git、Node.js 和订阅 CLI',()=>devPanel(),'term'));
  }
  for(const rec of term.items){
    const done=rec.result;
    const card=group('terminal',group('spread',el('span','caption','~/'+rec.cwd+' · '+date(rec.time)),
      btn('重用',()=>setPrompt(rec.command))),el('div','mono cmd','$ '+rec.command));
    const pre=el('pre','',done?.output??rec.live??'');card.append(pre);
    if(done){
      const status=done.cancelled?'已停止':done.timedOut?'超时':done.error?'执行失败':'退出码 '+done.exitCode;
      card.append(group('spread',el('small',done.ok?'':'fail',status+' · '+(done.durationMs||0)+' ms'+(done.truncated?' · 已截断':'')),
        group('row',btn('加入草稿',()=>appendSnapshot('终端输出',done.output)),btn('复制输出',()=>copy(done.output||'')))));
    }else card.append(el('small','',job?'执行中…':'上次执行已中断，未自动重跑'));
    main.append(card);
  }
  composer.hidden=false;
  const chips=group('chips');
  if(p.dev){
    for(const [name,s] of [['Python','python -V; python -c "import sys; print(sys.platform)"'],['Git','git status --short --branch'],['Node.js','node -v; npm -v'],['工具版本','python -V; git --version; node -v; npm -v; codex --version']])
      chips.append(btn(name,()=>setPrompt(s)));
  }
  chips.append(btn('手机状态',()=>setPrompt('mw-phone')));
  for(const [name,s] of [['设备信息','getprop ro.product.model; getprop ro.build.version.release; id; uname -m'],['当前目录','pwd; ls -la'],['可用命令','toybox'],['磁盘空间','df -h .']])
    chips.append(btn(name,()=>setPrompt(s)));
  composer.append(chips);
  compose(p.dev?'输入 Bash 命令':'输入 Android 命令',p.command,v=>{p.command=v;saveSoon()},text=>job?stopJob(job):runTerminal(p,term,text),[
    btn('历史',()=>modal('命令历史',...term.items.slice().reverse().map(x=>row(x.command,date(x.time),()=>{close();setPrompt(x.command)},'term'))),'','clock'),
    btn(p.timeout+' 秒',()=>go('settings')),p.dev?btn('交互终端',()=>openNative(p,'bash','open')):btn('开发环境',()=>devPanel())
  ],!!job);
  endScroll();
}
async function runTerminal(p,term,command,confirmed=false){
  if(!command.trim()||jobs.has(term.id))return;
  if(device.integrated&&!p.dev&&!confirmed&&!/^mw-phone(?: +(device|battery|storage|memory))?$/.test(command.trim())){
    return confirmAction('在手机上运行这条命令？','以工作台身份运行，可访问电脑连接口令和其他项目。不要运行来源不明的命令。\n\n'+command,
      ()=>runTerminal(p,term,command,true),'运行一次');
  }
  const job={p,status:'执行中',label:command},rec={command,time:Date.now(),cwd:p.cwd||'',live:''};
  p.command='';term.items.push(rec);
  while(term.items.length>100 || term.items.length>1 && JSON.stringify(term.items).length>4000000)term.items.shift();
  jobs.set(term.id,job);
  const active=()=>project()===p&&tab==='term';
  try{
    go('term');await persist(term);
    const phone=command.trim().match(/^mw-phone(?: +(device|battery|storage|memory))?$/);
    if(phone){
      const value=await rpc('phone');
      rec.result={ok:true,exitCode:0,output:JSON.stringify(phone[1]?value[phone[1]]:value,null,2)};
      return;
    }
    rec.result=await rpc('tool',{project:p.id,name:'shell',manualTerminal:true,args:{command,cwd:rec.cwd||'.',timeout:p.timeout,includeDevice:p.dev&&/\bmw-phone\b/.test(command)}},job,s=>{
      rec.live+=s;if(active()){
        const pre=main.querySelector('.terminal:last-child pre');
        if(pre){pre.textContent=rec.live;endScroll()}
      }
    });
  }catch(e){rec.result={error:true,output:e.message,cancelled:job.stopped}}
  finally{
    delete rec.live;jobs.delete(term.id);updateHeader();if(active())go('term',true);
    await persist(term);
  }
}
