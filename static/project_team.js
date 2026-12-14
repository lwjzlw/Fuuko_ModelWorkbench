"use strict";
/* Project-team views reuse the main chat. All model/provider content is text, never HTML. */
(() => {
const view={team:null,chatId:'',tab:'tasks',taskId:'',serial:0,poll:null,fetching:false};
const config={scope:'',data:null,routes:[],dirty:false,busy:false,serial:0,selected:new Set(),profiles:{},roles:{},scores:null};
const selections=new Map(),selectionWrites=new Map(),catalogues=new Map();let selectionSequence=0;
const settingKeys=['strategy','allowed_routes','coordinator','role_bindings','route_profiles','review_policy','delivery_policy','workspace_policy','max_cash','cash_currency','max_runtime','max_steps'];
const deliveryLabels={classic:'常规',wish:'许愿式',verified:'许愿式 · 逐项验收'};
const deliveryHelp={
  classic:'',
  wish:'负责人补全需求，成员同步已确认的补充。分项通过后可交付。',
  verified:'成员同步已确认的补充，项目标准须逐项通过验收。'
};
const promptLabels={auto:'通用',selective:'按需委派',structured:'分步核对'};
const promptHelp={
  auto:'',
  selective:'简单任务自行完成，复杂任务按需分工。',
  structured:'逐步检查工具返回，逐项核对要求。'
};
function describeChoice(select,id,descriptions,container){
  const help=note('');help.id=id;help.setAttribute('aria-live','polite');
  select.setAttribute('aria-describedby',id);
  const paint=()=>{help.textContent=descriptions[select.value]||'';help.hidden=!help.textContent;};
  select.addEventListener('change',paint);paint();container.append(help);
}
function selectionKey(chat=state.chat){return chat?.id||'draft:'+(state.project?.id||'');}
function normalizeSelection(value){
  if(!value||!['auto','preset','history','chat'].includes(value.mode))return null;
  if(value.mode==='chat')return {mode:'chat',name:'本聊天配置',settings:value.settings};
  return {mode:value.mode,...(value.id?{id:value.id}:{}),...(value.name?{name:value.name}:{})};
}
function selectionPayload(value){
  if(!value)return null;
  return {mode:value.mode,...(value.id?{id:value.id}:{}),...(value.mode==='chat'?{settings:cleanSettings(value.settings)}:{})};
}
function savedSelection(chat){if(!chat)return null;if(Object.hasOwn(chat,'team_selection'))return normalizeSelection(chat.team_selection);return chat.team||chat.team_id?{mode:'auto'}:null;}
function selection(){const key=selectionKey();return selections.has(key)?selections.get(key):savedSelection(state.chat);}
function selectionBusy(){return selectionWrites.has(selectionKey());}
function cleanSettings(value){return Object.fromEntries(settingKeys.filter(key=>Object.hasOwn(value||{},key)).map(key=>[key,structuredClone(value[key])]));}
function catalogue(project=state.project?.id||''){return catalogues.get(project)?.data;}
function selectionEntry(value=selection()){if(!value||value.mode==='auto')return null;if(value.mode==='chat')return value;return (catalogue()?.[value.mode==='preset'?'presets':'history']||[]).find(item=>item.id===value.id);}
function selectionName(value=selection()){if(!value)return '';if(value.mode==='auto')return '自动配置';return selectionEntry(value)?.name||value.name||(value.mode==='preset'?'命名预设':'历史配置');}
function selectedSettings(){const value=selection();return value?.mode==='auto'?catalogue()?.settings:selectionEntry(value)?.settings;}
function requestRoute(){const team=selection(),settings=team?selectedSettings():null,owner=settings?.coordinator;if(owner?.route_id){const parts=owner.route_id.split('::');try{if(parts.length===2)return {provider:decodeURIComponent(parts[0]),model:decodeURIComponent(parts[1])};}catch{}}if(owner?.provider&&owner?.model)return {provider:owner.provider,model:owner.model};if(team&&(!state.model||!state.providers.find(p=>p.id===state.provider)?.configured)){const allowed=settings?.allowed_routes||[],route=(catalogue()?.routes||[]).find(r=>usable(r,settings?.route_profiles)&&(!allowed.length||allowed.includes(r.route_id)));if(route)return {provider:route.provider,model:route.model};}return {provider:state.provider,model:state.model};}
function inputProvider(){if(!selection())return selectedProvider();const settings=selectedSettings();if(!settings)return null;const owner=settings.coordinator||{};if(owner.route_id){const parts=owner.route_id.split('::');try{return state.providers.find(p=>p.id===decodeURIComponent(parts[0]))||null;}catch{return null;}}if(owner.provider)return state.providers.find(p=>p.id===owner.provider)||null;const current=encodeURIComponent(state.provider)+'::'+encodeURIComponent(state.model);return !(settings.allowed_routes||[]).length||settings.allowed_routes.includes(current)?selectedProvider():null;}
function decorateProvider(){if(!selection())return;$('selectedModelName').textContent='项目组';$('selectedSourceName').textContent=selectionName();$('modelPickerTrigger').title='项目组 · '+selectionName();$('providerDot').style.background='var(--accent)';$('cliSettingsButton').hidden=true;$('cliCommandsButton').hidden=true;renderEffort();}
function newDraft(){overrides.delete(overrideKey());selections.set(selectionKey(),null);$('modeSelect').value='full';}
const effortNames={none:'关闭',minimal:'最低',low:'低',medium:'中',high:'高',xhigh:'超高',max:'极限',ultra:'Ultra',auto:'按任务调整'};
const overrides=new Map(),pendingOverrides=new WeakMap();
const configuredID=owner=>owner?.route_id||(owner?.provider&&owner.model?encodeURIComponent(owner.provider)+'::'+encodeURIComponent(owner.model):'');
function usable(route,profiles){
  if(route.configured==null)return route.available!==false;
  return route.configured&&profiles?.[route.route_id]?.enabled!==false;
}
const editorAvailable=route=>usable(route,config.profiles);
function teamRoute(settings,rows=catalogue()?.routes||[]){
  const id=configuredID(settings?.coordinator);
  if(id)return rows.find(r=>r.route_id===id);
  const allowed=settings?.allowed_routes||[];
  const current=rows.find(r=>r.provider===state.provider&&r.model===state.model&&usable(r,settings?.route_profiles));
  if(current&&(!allowed.length||allowed.includes(current.route_id)))return current;
  const candidates=rows.filter(r=>usable(r,settings?.route_profiles)&&(!allowed.length||allowed.includes(r.route_id)));
  return candidates.length===1?candidates[0]:null;
}
function ownerEffort(settings,mode,route){
  const owner=settings?.coordinator||{};
  if(mode==='history'&&Object.hasOwn(owner,'effort'))return owner.effort;
  return owner.effort||settings?.route_profiles?.[configuredID(owner)||route?.route_id]?.effort||'';
}
// An automatic selection may move to another eligible model for a requested level.
function candidateLevels(rows){
  if(!rows.length||rows.some(r=>!r.effort_capability))return null;
  if(rows.length===1)return rows[0];
  const items=new Map(),rank={verified:4,declared:3,unverified:2,doubtful:1};
  for(const row of rows)for(const option of row.effort_capability.options||[]){
    const previous=items.get(option.value);
    if(!previous||(rank[option.status]||0)>(rank[previous.status]||0))items.set(option.value,option);
  }
  const options=Object.keys(effortNames).filter(v=>items.has(v)).map(v=>items.get(v));
  return {effort_capability:{mode:options.length?'level':'none',options}};
}
function ownerLevels(settings,route){
  const allowed=settings?.allowed_routes||[];
  if(configuredID(settings?.coordinator)||!allowed.length)return route;
  return candidateLevels((catalogue()?.routes||[]).filter(r=>usable(r,settings?.route_profiles)&&allowed.includes(r.route_id)));
}
function effortOptions(route,kind,value){
  const cap=route?.effort_capability,options=[];
  const source='来源默认'+(cap?.default?' · '+(effortNames[cap.default]||cap.default):'');
  if(kind==='turn')options.push(['inherit','按项目组设置']);
  if(kind==='role')options.push(['inherit','跟随模型设置']);
  options.push(['auto','按任务调整'],['',kind==='owner'&&config.editor?.mode!=='history'?'跟随模型设置':source]);
  const levels=cap?.options||Object.keys(effortNames).filter(v=>v!=='auto').map(value=>({value}));
  for(const item of levels){
    if(!item.value||!effortNames[item.value])continue;
    const detail={doubtful:' · 可能无效',unverified:' · 未实测'}[item.status]||'';
    options.push([item.value,effortNames[item.value]+detail]);
  }
  if(value&&!options.some(o=>o[0]===value))options.push([value,(effortNames[value]||value)+' · 原设置，当前不可用']);
  return options;
}
function fillEffort(select,route,kind,value,{changed=false}={}){
  const choices=effortOptions(route,kind,changed?'':value);
  const next=choices.some(([v])=>v===value)?value:'auto';
  if(kind==='role')for(const row of choices)row[1]='思考 · '+row[1].replace('跟随模型设置','随模型');
  const signature='team:'+JSON.stringify(choices);
  if(select._sig!==signature){
    select.replaceChildren(...choices.map(([v,label])=>new Option(label,v)));
    select._sig=signature;
  }
  select.value=next;
  select.title=route?.effort_capability?.mode==='none'?'该模型由来源控制强度':select.selectedOptions[0]?.textContent||'';
  return next;
}
function overrideKey(){
  const s=selection();return JSON.stringify([selectionKey(),s?.mode,s?.id||'']);
}
function renderTeamEffort(wrap,select){
  const project=state.project?.id||'',settings=selectedSettings(),route=teamRoute(settings);
  if(!catalogue()&&!catalogues.has(project))loadCatalogue(project).then(()=>{
    if(selection()&&(state.project?.id||'')===project){renderEffort();decorateProvider();}
  }).catch(()=>{});
  const key=overrideKey(),override=overrides.get(key);
  const mode=selection()?.mode,configured=ownerEffort(settings,mode,route),levels=ownerLevels(settings,route);
  fillEffort(select,levels,'turn',override?.value??'inherit');
  const same=mode==='auto'&&!configuredID(settings?.coordinator)&&route?.provider===state.provider&&route?.model===state.model;
  const inherited=same&&state.chat?.effort&&route?.effort_capability?.options?.some(o=>o.value===state.chat.effort)?state.chat.effort:'';
  const description=configured?(effortNames[configured]||configured):inherited?'沿用对话 · '+effortNames[inherited]:route?.effort_capability?.default_label||'来源默认';
  select.options[0].textContent='负责人 · '+description;
  for(const option of Array.from(select.options).slice(1)){
    if(!option.textContent.startsWith('本轮 · '))option.textContent='本轮 · '+option.textContent;
  }
  select.setAttribute('aria-label','本轮负责人思考强度');
  wrap.title=select.title='本轮负责人思考强度 · '+(route?routeName(route):'自动选择模型')+'，发送后恢复项目组设置';
  wrap.hidden=levels?.effort_capability?.mode==='none'&&!configured&&!override;
  wrap.classList.toggle('is-set',Boolean(override));
}
function changeTeamEffort(){
  const key=overrideKey(),value=$('effortSelect').value;
  if(value==='inherit')overrides.delete(key);else overrides.set(key,{value});
  renderEffort();
}
function sendField(){
  const value=selection();if(!value)return {};
  const fields={team_config:value.mode==='chat'&&state.chat?{mode:'chat'}:selectionPayload(value)};
  const key=overrideKey(),override=overrides.get(key);
  if(override){
    fields.team_effort=override.value;
    pendingOverrides.set(fields,{key,override});
  }
  return fields;
}
function sent(fields){
  const pending=pendingOverrides.get(fields);if(!pending)return;
  const {key,override}=pending;pendingOverrides.delete(fields);
  if(overrides.get(key)===override)overrides.delete(key);
  if(selection()&&overrideKey()===key)renderEffort();
}
async function chooseSelection(value,{close=true,keepVersion=false}={}){if(selectionBusy())throw new Error('正在保存本聊天的模型选择，请稍候。');const chosen=normalizeSelection(value),key=selectionKey(),chat=state.chat,projectId=state.project?.id,previous=selection(),serial=++selectionSequence;if(!keepVersion)state.chatVersion++;const priorKey=overrideKey();selections.set(key,chosen);if(chat)chat.team_selection=chosen;if(chat)selectionWrites.set(key,serial);$('modeSelect').value=chosen?'team':'full';if(close)$('modelDialog').close();renderProvider();contextChanged();try{if(chat){const result=await api('/api/team/selection',{chat_id:chat.id,selection:selectionPayload(chosen)});if(selectionWrites.get(key)!==serial)return;const confirmed=Object.hasOwn(result,'selection')?normalizeSelection(result.selection):chosen;selections.set(key,confirmed);if(state.chat?.id===chat.id&&state.project?.id===projectId)state.chat.team_selection=confirmed;}if(chosen?.mode==='chat'||priorKey!==JSON.stringify([key,chosen?.mode,chosen?.id||'']))overrides.delete(priorKey);}catch(error){if(selectionWrites.get(key)===serial){selections.set(key,previous);if(state.chat?.id===chat?.id)state.chat.team_selection=previous;}throw error;}finally{if(selectionWrites.get(key)===serial)selectionWrites.delete(key);if(selectionKey()===key&&state.project?.id===projectId){renderProvider();contextChanged();}}}
async function ordinary(commit){
  if(!commit)return chooseSelection(null,{close:false,keepVersion:true});
  if(selectionBusy())throw new Error('正在保存本聊天的模型选择，请稍候。');
  const key=selectionKey(),prior=overrideKey(),chat=state.chat,team=selection(),serial=++selectionSequence;
  selectionWrites.set(key,serial);updateComposer();
  try{
    const result=await commit(Boolean(team));
    if(selectionWrites.get(key)!==serial)return result;
    overrides.delete(prior);selections.set(key,null);
    if(chat)chat.team_selection=null;
    if(state.chat&&state.chat.id===chat?.id)state.chat.team_selection=null;
    return result;
  }finally{
    if(selectionWrites.get(key)===serial)selectionWrites.delete(key);
    if(selectionKey()===key){$('modeSelect').value=selection()?'team':'full';updateComposer();}
  }
}
async function loadCatalogue(project=state.project?.id||'',force=false){let entry=catalogues.get(project);if(entry?.promise)return entry.promise;if(entry?.data&&!force)return entry.data;entry={...(entry||{}),error:null};catalogues.set(project,entry);entry.promise=Promise.all([api('/api/team/presets'+(project?'?'+new URLSearchParams({project_id:project}):'')),api('/api/team/settings'+(project?'?'+new URLSearchParams({project_id:project}):''))]).then(([listing,settings])=>{entry.data={...listing,presets:listing.presets||[],history:listing.history||[],settings:settings.settings||{},routes:settings.routes||[]};return entry.data;}).catch(error=>{entry.error=error;throw error;}).finally(()=>{entry.promise=null;});return entry.promise;}
async function loadPicker(){const project=state.project?.id||'';try{await loadCatalogue(project,true);}catch{}if((state.project?.id||'')!==project)return;if($('modelDialog').open)renderModelCatalog();decorateProvider();}
function pickerCount(){const data=catalogue();if(!data)return null;return 1+Number(selection()?.mode==='chat')+(data?.presets.length||0)+(data?.history.length||0);}
const timeFormatter=new Intl.DateTimeFormat('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
function configTime(value){const date=new Date(value||'');return Number.isNaN(date.getTime())?'时间未记录':timeFormatter.format(date);}
function configSummary(settings){
  const strategy={balanced:'均衡',quality:'质量优先',cash:'现金优先',subscription:'节约订阅',time:'时间优先'}[settings?.strategy]||'均衡';
  const count=settings?.allowed_routes?.length||0;
  return [deliveryLabels[settings?.delivery_policy]||'常规',strategy,count?count+' 个成员模型':'成员跟随负责人'].join(' · ');
}
function ownerDescription(settings,mode,rows=catalogue()?.routes||[],byId){
  const owner=settings?.coordinator||{},id=configuredID(owner);
  const route=id&&byId?byId.get(id):teamRoute(settings,rows),label=route?routeName(route):owner.model||id;
  const level=ownerEffort(settings,mode,route);
  return ['负责人',id?label:label?'自动 · '+label:'自动选择',effortNames[level]||(mode==='history'?'来源默认':''),route&&(!usable(route,settings?.route_profiles)?'暂不可用':route.catalog_notice)].filter(Boolean).join(' · ');
}
let historyExpanded=false;
$('modelDialog').addEventListener('close',()=>{historyExpanded=false;});
function renderPicker(list,{kind,query,source,family}){
  if(!['all','team'].includes(kind)||source||(kind!=='team'&&family!=='全部'))return 0;
  const data=catalogue(),current=selection(),all=kind==='all'&&!query;
  if(query&&!data&&!catalogues.has(state.project?.id||''))loadPicker();
  const automatic={mode:'auto',name:'自动配置',settings:data?.settings};
  const selected=item=>current?.mode===item.mode&&(current?.id||'')===(item.id||'');
  const routes=all?null:new Map((data?.routes||[]).map(r=>[r.route_id,r]));
  const terms=query?query.split(/\s+/):[];
  const history=node('details','team-picker-history'),past=node('div');
  const recent=node('summary');history.append(recent,past);
  history.open=!!query||historyExpanded||current?.mode==='history';
  let count=0;
  function appendItem(item){
    const category=item.mode==='chat'?'仅本聊天':item.mode==='auto'?'项目设置':item.mode==='preset'?'预设':'历史配置';
    const settings=item.settings,owner=ownerDescription(settings,item.mode,data?.routes,routes),summary=configSummary(settings);
    if(query){
    const members=Object.entries(settings?.role_bindings||{}).map(([id,b])=>[roleName(id),routes.get(b?.route_id)?.label,b?.route_id,effortNames[b?.effort]].join(' '));
    const keywords=['项目组',item.name,category,summary,owner,configuredID(settings?.coordinator),...members,...(settings?.allowed_routes||[]).map(id=>[id,routes.get(id)?.label].join(' '))].join(' ').toLowerCase();
    if(!terms.every(q=>keywords.includes(q)))return;
    }
    const row=action('',()=>chooseSelection(item.mode==='chat'?item:{mode:item.mode,...(item.id?{id:item.id}:{}),name:item.name}),'model-option team-model-option'+(selected(item)?' selected':''));
    row.dataset.teamMode=item.mode;if(item.id)row.dataset.teamId=item.id;
    const main=node('div','model-option-main'),heading=node('strong','',all?'项目组 · '+item.name:item.name);
    const subtitle=item.mode==='history'?[configTime(item.created_at),owner]:[owner];
    main.append(heading,node('span','model-option-source',subtitle.join(' · ')));
    if(!all)main.append(node('span','team-picker-summary',summary));
    row.append(node('span','model-family-icon',item.mode==='history'?'录':'组'),main);
    if(selected(item))row.append(node('span','model-tag default','当前'));
    else if(!all&&item.mode!=='history')row.append(node('span','model-tag',category));
    row.title=[item.name,owner,summary].join('\n');
    (item.mode==='history'&&!all?past:list).append(row);count++;
  }
  if(all){
    const active=selectionEntry(current);
    appendItem(active?{...active,mode:current.mode}:automatic);
  }else{
    if(current?.mode==='chat')appendItem(current);
    appendItem(automatic);
    for(const item of data?.presets||[])appendItem({...item,mode:'preset'});
    const entries=data?.history||[];
    function expand(){
      for(const item of entries)appendItem({...item,mode:'history'});
    }
    if(history.open)expand();
    if(entries.length&&(!query||past.childElementCount)){
      recent.textContent='历史配置 · '+(query?past.childElementCount:entries.length);
      history.addEventListener('toggle',()=>{
        if(!history.isConnected||query)return;
        historyExpanded=history.open;
        if(history.open&&!past.childElementCount)expand();
      });
      list.append(history);
    }
  }
  if(kind==='team'&&(!data||catalogues.get(state.project?.id||'')?.error)){
    const error=catalogues.get(state.project?.id||'')?.error;
    list.append(note(error?(data?'刷新失败，显示上次配置 · ':'项目组设置读取失败 · ')+error.message:'读取中…'));
  }
  if(kind==='team'){
    if(data&&!count)list.append(note('没有匹配的项目组。'));
    const manage=action('管理项目组',()=>{$('modelDialog').close();openSettings('team');},'caption-button team-model-manage');
    list.append(manage);
  }
  return count||Number(kind==='team');
}
const statusNames={active:'进行中',paused:'已暂停派发',cancelling:'正在停止',cancelled:'已停止',withdrawn:'已移出',completed:'已交付',planned:'等待派发',starting:'正在启动',running:'执行中',returned:'已返回 · 待验收',accepted:'标准通过',needs_revision:'需要修订',needs_review:'等待审核',rejected:'未通过',failed:'执行失败',interrupted:'执行中断',stopping:'正在停止',pending:'未开始',needs_input:'等待用户处理',budget_exhausted:'达到已设预算',passed:'通过',not_run:'未执行',unknown:'未知'};
const origins={official:'官方服务',proxy:'第三方代理',relay:'第三方中转',local:'本地',unknown:'来源未说明'};
const node=(tag,cls,text)=>el(tag,cls,text);
const action=(text,fn,cls='secondary-button')=>button(text,null,()=>guarded(fn),cls);
const note=text=>node('p','field-hint',text);
const status=value=>statusNames[value]||String(value||'未知');
const textOf=value=>typeof value==='string'?value:value==null?'':JSON.stringify(value,null,2);
function createDialog(id,title){const dialog=node('dialog','app-dialog team-dialog');dialog.id=id;dialog.setAttribute('aria-labelledby',id+'Title');const heading=node('div','dialog-heading'),h=node('h2','',title);h.id=id+'Title';heading.append(h,action('关闭',()=>{if(!dialog.canClose||dialog.canClose())dialog.close();}));dialog.append(heading);document.body.append(dialog);return dialog;}
const settings=createDialog('settingsDialog','设置'),settingTabs=node('div','team-tabs'),general=node('section','team-general'),teamSettings=node('section','team-settings');
settings.append(settingTabs,general,teamSettings);
const settingsError=node('p','team-error');settingsError.setAttribute('role','alert');settingsError.hidden=true;teamSettings.append(settingsError);
const settingsBody=node('div','team-settings-body');teamSettings.append(settingsBody);
const settingsClose=settings.querySelector('.dialog-heading button');
settingsClose.className='icon-button';settingsClose.setAttribute('aria-label','关闭设置');settingsClose.replaceChildren(icon('close'));
function setSettingsPage(name){
  settings.dataset.page=name;general.hidden=name!=='general';teamSettings.hidden=name!=='team';
  settings.scrollTop=0;
  for(const b of settingTabs.children)b.setAttribute('aria-selected',String(b.dataset.page===name));
  if(name==='team'&&!config.data)loadSettings({followSelection:true});
}
settingTabs.setAttribute('role','tablist');settingTabs.setAttribute('aria-label','设置分类');
for(const [key,label]of[['general','常规'],['team','项目组']]){const b=action(label,()=>setSettingsPage(key),'team-tab');b.dataset.page=key;b.setAttribute('role','tab');b.setAttribute('aria-controls',key==='general'?'settingsGeneralPage':'settingsTeamPage');settingTabs.append(b);}
general.id='settingsGeneralPage';teamSettings.id='settingsTeamPage';general.setAttribute('role','tabpanel');teamSettings.setAttribute('role','tabpanel');
function openExisting(fn){
  if(!settings.canClose())return;
  settings.close();return fn();
}
const generalLinks=node('div','team-settings-links');general.append(generalLinks);
// Keep the original controls and their handlers, including disabled state.
const maintenance=node('details','conversation-maintenance');
maintenance.id='conversationMaintenance';
maintenance.append(node('summary','','对话管理'));
for(const id of ['openMemories','openHandoff','organizeCurrentChat','openChapterNavigation']){
  const item=$(id);
  if(!item)continue;
  item.classList.add('maintenance-action');
  maintenance.append(item);
}
general.append(maintenance);
maintenance.addEventListener('click',event=>{
  if(!event.target.closest('.maintenance-action'))return;
  if(!settings.canClose()){event.preventDefault();event.stopPropagation();return;}
  settings.close();
  closeSidebar();
},true);
function renderGeneral(){
  maintenance.open=false;
  $('openHandoff').disabled=!state.chat?.id||state.chat.origin==='delegation';
  generalLinks.replaceChildren();
  const link=(label,glyph,open)=>{
    const b=button(label,glyph,()=>guarded(()=>openExisting(open)),'team-settings-link');
    b.append(icon('chevron'));generalLinks.append(b);
  };
  link('模型与来源','share',()=>openProviderSettings(state.provider));
  link('工作插件','plugins',openPlugins);
  link('界面配色','palette',openPalette);
  const sources=state.providers.filter(p=>sourceKind(p)!=='api');
  const cli=sources.find(p=>p.id===state.provider)||sources[0];
  if(cli)link('CLI 设置','terminal',()=>openCliSettings(cli.id));
}
function unsaved(){return !config.dirty||window.confirm('项目组设置有未保存的修改。放弃这些修改？');}
settings.canClose=()=>!config.busy&&unsaved();
settings.addEventListener('cancel',e=>{if(!settings.canClose())e.preventDefault();});
settings.addEventListener('close',()=>{if(!settings.open&&!config.busy){config.data=null;config.dirty=false;config.serial++;}});
function field(container,label,id,value,{type='text',choices=null,placeholder='',min=null,step=null}={}){const wrap=node('label','team-field',label);const input=node(choices?'select':'input','text-input');input.id=id;if(choices){for(const [key,name]of choices){const option=node('option','',name);option.value=key;input.append(option);}}else{input.type=type;input.placeholder=placeholder;if(min!==null)input.min=String(min);if(step!==null)input.step=String(step);}input.value=value??'';wrap.append(input);container.append(wrap);return input;}
function settingSection(id,title){
  const section=node('details','team-fold'),summary=node('summary'),value=node('span','team-fold-value');
  section.id=id;value.id=id+'Value';summary.append(node('span','',title),value,icon('chevron'));
  section.append(summary);settingsBody.append(section);return section;
}
function updateSummaries(){
  updateUseButton();
  const bindings=boundRoutes(),routes=new Set([...config.selected,...bindings]);
  const limits=['teamMaxCash','teamMaxRuntime','teamMaxSteps'].filter(id=>$(id)?.value.trim());
  const roles=Object.keys(config.roles).length;
  $('teamRolesGroupValue').textContent=roles?'已配置 '+roles+' 个岗位':'按需分工';
  const hint=$('teamPoolHelp');
  if(hint)hint.textContent=routes.size?'依次采用任务指定、岗位绑定或自动选型。取消勾选会解除岗位绑定。':'未额外选择模型，成员沿用负责人模型。';
  $('teamRoutesGroupValue').textContent=routes.size?'已选 '+routes.size+' 个':'跟随负责人';
  $('teamBudgetGroupValue').textContent=limits.length?'已设 '+limits.length+' 项':'未设置';
}
function showSettingsError(error){
  settingsError.textContent=error.message||String(error);settingsError.hidden=false;
  settingsError.scrollIntoView({block:'nearest'});
}
function revealSetting(input){
  for(let n=input.parentElement;n&&n!==settingsBody;n=n.parentElement){
    if(n.tagName==='DETAILS')n.open=true;
    if(n.id==='teamRouteEditor')n.hidden=false;
  }
  input.scrollIntoView({block:'center'});input.focus({preventScroll:true});
}
function settingsEdited(event){
  if(!settingsBody.contains(event.target)||!event.target.matches('input,select')||
      ['teamSettingsScope','teamPresetSelect','teamRouteSearch'].includes(event.target.id))return;
  config.dirty=true;updateUseButton();$('teamSettingsSaved').textContent='未保存';updateSummaries();
}
settingsBody.addEventListener('input',settingsEdited);
settingsBody.addEventListener('change',settingsEdited);
async function loadSettings({followSelection=false}={}){
  const serial=++config.serial;
  config.scores=null;settingsError.hidden=true;settingsBody.replaceChildren(note('正在读取项目组设置…'));
  try{
    const data=await loadCatalogue(config.scope,true);
    if(serial!==config.serial||!settings.open)return;
    config.base=structuredClone(data.settings);config.listing=data;config.routes=data.routes;
    const current=selection();
    config.local=current?.mode==='chat'&&config.scope===(state.project?.id||'')?current:null;
    const preferred=followSelection?current:config.editor;
    const found=preferred?.mode==='chat'?config.local:['preset','history'].includes(preferred?.mode)&&data[preferred.mode==='preset'?'presets':'history']?.find(item=>item.id===preferred.id);
    setEditor(found?(preferred.mode==='chat'?'chat':preferred.mode+':'+preferred.id):'auto');
    if($('teamRolesGroup')?.open)loadScores(serial);
  }catch(error){
    if(serial===config.serial){settingsBody.replaceChildren(action('重试读取设置',()=>loadSettings({followSelection})));showSettingsError(error);}
  }
}
function scopeOptions(){return [['','全局默认'],...(state.project?[ [state.project.id,'当前项目 · '+state.project.name] ]:[])];}
function editorEntry(){const editor=config.editor||{mode:'auto'};return editor.mode==='chat'?config.local:editor.mode==='auto'?null:(config.listing?.[editor.mode==='preset'?'presets':'history']||[]).find(item=>item.id===editor.id);}
function setEditor(value){const split=value.indexOf(':'),mode=split<0?value:value.slice(0,split),id=split<0?'':value.slice(split+1);config.editor={mode,...(id?{id}:{})};const entry=editorEntry();config.data={...structuredClone(config.base),...(entry?structuredClone(entry.settings):{})};config.selected=new Set(config.data.allowed_routes||[]);config.profiles=structuredClone(config.data.route_profiles||{});config.roles=structuredClone(config.data.role_bindings||{});config.dirty=false;renderSettings();}
function renderPresetSelect(grid){
  const options=[['auto','自动配置'],...(config.local?[['chat','本聊天配置']]:[]),...(config.listing?.presets||[]).map(item=>['preset:'+item.id,'预设 · '+item.name]),
    ...(config.listing?.history||[]).map(item=>['history:'+item.id,'历史 · '+item.name+' · '+configTime(item.created_at)+' · '+ownerDescription(item.settings,'history',config.routes,config.routeMap)+' · '+configSummary(item.settings)])];
  const value=config.editor.id?config.editor.mode+':'+config.editor.id:config.editor.mode;
  const selected=field(grid,'配置','teamPresetSelect',value,{choices:options});
  selected.addEventListener('change',()=>{if(!unsaved()){selected.value=value;return;}setEditor(selected.value);});
}
function renderPresetSettings(){
  const section=settingSection('teamPresetsGroup','预设管理');
  $('teamPresetsGroupValue').textContent=(config.listing?.presets||[]).length+' 份预设';
  field(section,'预设名称','teamPresetName',config.editor.mode==='chat'?'':editorEntry()?.name||'',{placeholder:'填写预设名称'});
  const actions=node('div','team-actions team-preset-actions');
  actions.append(action('另存为预设',()=>savePreset(false)));
  if(config.editor.mode==='preset')actions.append(action('删除预设',()=>{if(unsaved())return removePreset();}));
  if(config.scope&&config.editor.mode==='auto')actions.append(action('恢复全局继承',restoreInheritance));
  section.append(actions);
}
function forThisChat(){
  return config.dirty||config.editor.mode==='chat'||(config.editor.mode==='auto'&&!config.scope&&!!state.project?.id);
}
function updateUseButton(){
  const use=$('teamUseConfig');
  if(use)use.textContent=forThisChat()?'仅用于本聊天':'使用这份配置';
}
async function useConfig(){
  if(config.busy||invalidSetting())return;
  const editor=config.editor,local=forThisChat();
  const value=local?{mode:'chat',settings:cleanSettings(captureSettings())}:
    {mode:editor.mode,...(editor.id?{id:editor.id}:{}),name:editorEntry()?.name};
  const controls=[...settingsBody.querySelectorAll('button,input,select')],disabled=controls.map(e=>e.disabled);
  config.busy=true;controls.forEach(e=>e.disabled=true);
  try{
    await chooseSelection(value);
    config.dirty=false;settings.close();
  }catch(error){showSettingsError(error);}
  finally{config.busy=false;controls.forEach((e,i)=>e.disabled=disabled[i]);}
}
function captureSettings(){const route=$('teamCoordinator').value,effort=$('teamCoordinatorEffort').value,runtime=optionalNumber('teamMaxRuntime');
const owner=config.data.coordinator||{};
const coordinator=configuredID(owner)===route&&(owner.effort||'')===effort?structuredClone(owner):{...(route?{route_id:route}:{}),...(effort?{effort}:{})};
return {strategy:$('teamStrategy').value,delivery_policy:$('teamDeliveryPolicy').value,review_policy:$('teamReviewPolicy').value,workspace_policy:$('teamWorkspacePolicy').value,coordinator,allowed_routes:[...new Set([...config.selected,...boundRoutes()])],role_bindings:roleBindings(),route_profiles:structuredClone(config.profiles),max_cash:optionalNumber('teamMaxCash'),cash_currency:$('teamCashCurrency').value,max_runtime:runtime==null?null:runtime*60,max_steps:optionalNumber('teamMaxSteps')};}
function invalidSetting(container=settingsBody){
  const invalid=[...container.querySelectorAll('input')].find(input=>!input.checkValidity());
  if(invalid){revealSetting(invalid);invalid.reportValidity();}
  return Boolean(invalid);
}
function rememberPresets(listing){
  const updates={revision:listing.revision,presets:listing.presets,history:listing.history};
  Object.assign(config.listing,updates);
  // Named presets are shared. History stays scoped to this project.
  for(const [scope,entry] of catalogues){
    if(!entry.data)continue;
    Object.assign(entry.data,scope===config.scope?updates:{presets:updates.presets,revision:updates.revision});
  }
  return updates;
}
async function writePreset(fields){
  const scope=config.scope,request={...fields,...(scope?{project_id:scope}:{})};
  const read=()=>api('/api/team/presets'+(scope?'?'+new URLSearchParams({project_id:scope}):''));
  const write=revision=>api('/api/team/presets',{...request,revision});
  let result;
  try{result=await write(config.listing.revision);}
  catch(error){
    if(error.status!==409)throw error;
    const fresh=await read();
    const find=list=>list.presets.find(p=>p.id===request.id);
    // Sending any team's message also changes the history revision. Only retry
    // on a confirmed conflict when the specific preset has not been edited.
    if(request.id&&(!find(fresh)||JSON.stringify(find(fresh))!==JSON.stringify(find(config.listing)))){
      throw new Error('这份预设已被更改或移除。你的修改仍在，可另存为预设或仅用于本聊天。');
    }
    result=await write(fresh.revision);
  }
  const listing=Array.isArray(result.presets)&&Array.isArray(result.history)?result:await read();
  rememberPresets(listing);
  return result;
}
async function savePreset(update){
  if(config.busy||invalidSetting())return;
  settingsError.hidden=true;
  const name=$('teamPresetName').value.trim();
  if(!name){showSettingsError(new Error('请填写预设名称。'));revealSetting($('teamPresetName'));return;}
  const editor=config.editor,previous=new Set(config.listing.presets.map(item=>item.id)),snapshot=captureSettings();
  const controls=[...settingsBody.querySelectorAll('button,input,select')],disabled=controls.map(e=>e.disabled);
  config.busy=true;controls.forEach(e=>e.disabled=true);
  try{
    const result=await writePreset({action:'save',name,settings:cleanSettings(snapshot),...(update?{id:editor.id}:{})});
    const id=result.preset?.id||result.saved_id||(update?editor.id:config.listing.presets.find(item=>!previous.has(item.id))?.id);
    if(!id)throw new Error('预设已保存，请重新读取。');
    setEditor('preset:'+id);$('teamSettingsSaved').textContent='预设已保存';decorateProvider();
  }catch(error){showSettingsError(error);}
  finally{config.busy=false;controls.forEach((e,i)=>e.disabled=disabled[i]);}
}
async function removePreset(){
  if(config.busy||config.editor?.mode!=='preset')return;
  const id=config.editor.id;
  config.busy=true;settingsError.hidden=true;
  try{
    await writePreset({action:'remove',id});
    setEditor('auto');$('teamSettingsSaved').textContent=selection()?.id===id?'原预设已删除，请选择新配置':'预设已删除，已有交付记录保留';
    decorateProvider();
  }catch(error){showSettingsError(error);}
  finally{config.busy=false;}
}
function routeName(route){
  const label=route.label||route.model||route.route_id||'',source=route.provider_label||(!label.includes(' · ')?route.provider:'');
  return source&&!label.includes(source)?label+' · '+source:label;
}
function executionName(route){
  const harness=typeof route.harness==='object'?(route.harness.label||route.harness.name||route.harness.id):route.harness;
  if(route.source_kind==='cli_api')return (harness||'CLI')+' + API';
  if(route.source_kind==='cli'||route.protocol?.startsWith('cli_'))return harness||'本机 CLI';
  return harness&&harness!=='MW'?harness:'MW API';
}
function routeDescription(route,showStyle=false){
  const profile=config.profiles[route.route_id]||{},service=profile.service_origin||route.service_origin||'unknown';
  const effort=profile.effort,style=profile.prompt_style;
  return [...new Set([executionName(route),service!=='unknown'&&(origins[service]||service),
    profile.operator||route.operator,effortNames[effort],showStyle&&style&&style!=='auto'&&promptLabels[style]].filter(Boolean))].join(' · ');
}
function routeById(id){return config.routeMap.get(id);}
function searchModels(select,label){
  const dialog=createDialog('teamModelSearchDialog','选择'+label),query=node('input','text-input');
  query.type='search';query.placeholder='搜索模型、来源或调用方式';query.setAttribute('aria-label',query.placeholder);
  const list=node('div','team-search-results');
  dialog.append(query,list);dialog.addEventListener('close',()=>dialog.remove(),{once:true});
  function render(){
    const terms=query.value.toLowerCase().trim().split(/\s+/);
    list.replaceChildren();
    for(const option of select.options){
      const route=config.routeMap.get(option.value);
      const detail=route?[routeDescription(route,true),!editorAvailable(route)?'暂不可用':route.catalog_notice].filter(Boolean).join(' · '):'';
      if(!terms.every(q=>[option.text,option.title,detail,option.value].join(' ').toLowerCase().includes(q)))continue;
      const row=action('',()=>{
        dialog.close();
        if(select.isConnected&&!select.disabled&&select.value!==option.value){
          select.value=option.value;select.dispatchEvent(new Event('change',{bubbles:true}));
        }
      },'team-search-item');
      row.disabled=option.disabled;row.setAttribute('aria-pressed',String(option.selected));
      row.append(node('strong','',option.text));
      if(detail)row.append(node('span','',detail));
      list.append(row);
    }
    if(!list.childElementCount)list.append(note('没有匹配的模型。'));
  }
  query.addEventListener('input',render);
  query.addEventListener('keydown',event=>{
    if(event.isComposing)return;
    const first=list.querySelector('button:enabled');
    if(event.key==='Enter'){event.preventDefault();first?.click();}
    if(event.key==='ArrowDown'){event.preventDefault();first?.focus();}
  });
  render();dialog.showModal();query.focus();
}
function modelSetting(grid,label,id,current,automatic){
  const slot=node('div','team-model-field'),select=field(slot,label,id,'',{choices:[['',automatic]]});
  const find=button('','search',()=>searchModels(select,label),'icon-button');
  find.title='搜索'+label;find.setAttribute('aria-label',find.title);find.id=id+'Search';
  slot.append(find);grid.append(slot);
  const describe=()=>{select.title=select.selectedOptions[0]?.title||automatic;};
  function refresh(value=select.value){
    const groups=new Map();
    select.replaceChildren(new Option(automatic,''));
    const bySource=[...config.routes].sort((a,b)=>Number(!editorAvailable(a))-Number(!editorAvailable(b))||
      Number(!!a.catalog_notice)-Number(!!b.catalog_notice)||
      Number(config.selected.has(b.route_id))-Number(config.selected.has(a.route_id))||
      (a.provider_label||a.provider||'').localeCompare(b.provider_label||b.provider||'','zh-CN',{numeric:true}));
    for(const route of bySource){
      const source=route.provider_label||route.provider||'其他';
      const groupName=!editorAvailable(route)?'暂不可用':route.catalog_notice||(config.selected.has(route.route_id)?'成员模型':source+' · '+executionName(route));
      if(!groups.has(groupName)){const group=node('optgroup');group.label=groupName;groups.set(groupName,group);select.append(group);}
      const option=new Option(routeName(route),route.route_id);
      option.title=[route.model,source,routeDescription(route,true),route.catalog_notice].filter(Boolean).join(' · ');
      option.disabled=!editorAvailable(route)&&route.route_id!==value;
      groups.get(groupName).append(option);
    }
    if(value&&!routeById(value))select.append(new Option(value+' · 未在目录中',value));
    select.value=value;find.hidden=config.routes.length<=8;describe();
  }
  select.addEventListener('change',describe);refresh(current);
  config.refreshModels.push(()=>refresh());
  return select;
}
function refreshModelOptions(){
  for(const refresh of config.refreshModels)refresh();
}
function cliAction(section){
  const sources=state.providers.filter(p=>sourceKind(p)==='cli'&&p.models_loaded===false&&eligiblePickerSource(p));
  if(!sources.length)return;
  const load=action('加载本机 CLI 模型',async()=>{
    const scope=config.scope,serial=config.serial;
    load.disabled=true;load.textContent='正在加载…';
    try{
      const results=await Promise.allSettled(sources.filter(p=>!p.models_loaded).map(p=>loadModelCatalog(p)));
      const data=await api('/api/team/routes'+(scope?'?'+new URLSearchParams({project_id:scope}):''));
      if(!settings.open||config.serial!==serial||!load.isConnected)return;
      config.routes=data.routes;config.routeMap=new Map(config.routes.map(r=>[r.route_id,r]));
      config.listing.routes=config.routes;
      refreshModelOptions();config.paintPool();decorateProvider();
      const failed=results.find(r=>r.status==='rejected');
      if(failed)throw failed.reason;
      load.remove();
    }finally{load.disabled=false;load.textContent='加载本机 CLI 模型';}
  },'caption-button');
  load.id='teamLoadCli';load.title=sources.map(p=>p.label||p.id).join('、');section.append(load);
}
function reasoningSetting(grid,id,select,kind,stored){
  const level=field(grid,'思考强度',id,'',{choices:[]});
  const choices=()=>select.value?routeById(select.value):candidateLevels(config.routes.filter(editorAvailable));
  fillEffort(level,choices(),kind,stored);
  config.refreshModels.push(()=>fillEffort(level,choices(),kind,level.value));
  select.addEventListener('change',()=>{
    const route=choices();
    const before=level.value,after=fillEffort(level,route,kind,before,{changed:true});
    if(before!==after)toast('新模型没有原档位，已改为按任务调整');
  });
  return level;
}
function memberLabels(id){
  return ROLE_INFO.filter(([role])=>config.roles[role]?.route_id===id).map(([,name])=>name);
}
function renderMemberPool(section){
  cliAction(section);
  const search=field(section,'可供成员使用的模型','teamRouteSearch','',{type:'search',placeholder:'搜索模型、来源、调用方式或账户'});
  const list=node('div','team-route-list'),editor=node('div','team-route-editor');
  list.id='teamRouteList';editor.id='teamRouteEditor';editor.hidden=true;
  const hint=note('');hint.id='teamPoolHelp';section.append(hint,list,editor);
  function render(){
    const terms=search.value.trim().toLowerCase().split(/\s+/);
    const matches=text=>terms.every(q=>text.toLowerCase().includes(q));
    const pool=new Set([...config.selected,...boundRoutes()]);
    const rows=[...config.routes].sort((a,b)=>Number(pool.has(b.route_id))-Number(pool.has(a.route_id))||
      Number(!editorAvailable(a))-Number(!editorAvailable(b)));
    list.replaceChildren();
    for(const route of rows){
      const id=route.route_id,roles=memberLabels(id),owner=$('teamCoordinator').value===id;
      if(!matches([routeName(route),routeDescription(route,true),route.provider,route.model,route.account_pool,
        config.profiles[id]?.account_pool,...roles,owner?'负责人':''].join(' ')))continue;
      const row=node('div','team-route-row');row.dataset.routeId=id;
      const label=node('label','team-route-choice'),check=node('input');
      check.type='checkbox';check.value=id;check.checked=pool.has(id);check.disabled=!editorAvailable(route)&&!check.checked;
      check.addEventListener('change',()=>{
        if(check.checked)config.selected.add(id);
        else{
          config.selected.delete(id);
          for(const [role] of ROLE_INFO){
            if(config.roles[role]?.route_id!==id)continue;
            const select=$('teamRole_'+role);
            select.value='';select.dispatchEvent(new Event('change',{bubbles:true}));
          }
        }
        config.dirty=true;refreshModelOptions();updateSummaries();$('teamSettingsSaved').textContent='未保存';
      });
      const body=node('span','team-route-name'),title=node('strong','',routeName(route));
      body.append(title,node('small','team-route-description',routeDescription(route,true)));
      const tags=[owner?'负责人':'',...roles,!editorAvailable(route)?'暂不可用':route.catalog_notice].filter(Boolean);
      if(tags.length)body.append(node('small','team-route-labels',tags.join(' · ')));
      label.append(check,body);row.append(label,action('来源信息',()=>{editRoute(route,editor);editor.scrollIntoView({block:'nearest'});},'caption-button'));
      list.append(row);
    }
    for(const id of pool){
      if(routeById(id)||!matches(id))continue;
      const label=node('label','team-route-choice team-route-missing'),check=node('input');
      check.type='checkbox';check.checked=true;check.value=id;
      check.addEventListener('change',()=>{
        config.selected.delete(id);
        for(const [role] of ROLE_INFO)if(config.roles[role]?.route_id===id){
          const select=$('teamRole_'+role);select.value='';select.dispatchEvent(new Event('change',{bubbles:true}));
        }
        label.remove();updateSummaries();config.dirty=true;updateUseButton();$('teamSettingsSaved').textContent='未保存';
      });
      label.append(check,node('span','',id+' · 未在目录中'));list.append(label);
    }
    if(!list.childElementCount)list.append(note('没有匹配的模型。'));
  }
  config.paintPool=render;search.addEventListener('input',render);render();
}
function renderSettings(){
  const expanded=[...settingsBody.querySelectorAll('.team-fold[open]')].map(n=>n.id);
  settingsBody.replaceChildren();settingsError.hidden=true;
  config.routeMap=new Map(config.routes.map(r=>[r.route_id,r]));config.refreshModels=[];
  const data=config.data,basics=node('section','team-basics'),grid=node('div','team-form-grid');
  basics.append(grid);settingsBody.append(basics);
  const scope=field(grid,'应用范围','teamSettingsScope',config.scope,{choices:scopeOptions()});
  scope.addEventListener('change',()=>{if(!unsaved()){scope.value=config.scope;return;}config.scope=scope.value;config.editor=null;loadSettings();});
  renderPresetSelect(grid);
  const owner=data.coordinator||{};
  const coordinator=modelSetting(grid,'负责人模型','teamCoordinator',configuredID(owner),'自动选择负责人');
  reasoningSetting(grid,'teamCoordinatorEffort',coordinator,'owner',owner.effort||'');
  coordinator.addEventListener('change',()=>config.paintPool?.());
  const lead=node('p','team-lead-duty','负责人确认目标、决定分工、验收成果并向你交付。');
  grid.append(lead);
  const delivery=field(grid,'交付方式','teamDeliveryPolicy',data.delivery_policy||'classic',{choices:Object.entries(deliveryLabels)});
  field(grid,'选型偏好','teamStrategy',data.strategy||'balanced',{choices:[['balanced','平衡质量与成本'],['quality','质量优先'],['cash','现金支出优先'],['subscription','节约订阅额度'],['time','交付时间优先']]});
  describeChoice(delivery,'teamDeliveryHelp',deliveryHelp,basics);
  const roles=settingSection('teamRolesGroup','分工与审核'),policy=node('div','team-form-grid');roles.append(policy);
  field(policy,'审核方式','teamReviewPolicy',data.review_policy||'adaptive',{choices:[['adaptive','按需审核'],['independent','独立成员审核'],['self','执行者自检'] ]});
  field(policy,'工作目录','teamWorkspacePolicy',data.workspace_policy||'shared',{choices:[['shared','共享目录，按冲突协调'],['serial','共享目录，串行写入']]});
  renderRoles(roles);
  roles.addEventListener('toggle',()=>{
    if(roles.open&&roles.isConnected&&!config.scores&&config.scoresRequest!==config.serial)loadScores(config.serial);
  });
  renderMemberPool(settingSection('teamRoutesGroup','成员模型与来源'));
const budgets=settingSection('teamBudgetGroup','预算'),budgetGrid=node('div','team-form-grid');budgets.append(budgetGrid);
field(budgetGrid,'现金预算（含估算）','teamMaxCash',data.max_cash,{type:'number',placeholder:'不设置',min:0,step:'any'});field(budgetGrid,'币种','teamCashCurrency',data.cash_currency||'CNY',{choices:[['CNY','CNY · 人民币'],['USD','USD · 美元'],['EUR','EUR · 欧元']]});
field(budgetGrid,'累计时间（分钟）','teamMaxRuntime',data.max_runtime==null?'':Number(data.max_runtime)/60,{type:'number',placeholder:'不设置',min:0.01,step:'any'});field(budgetGrid,'模型步骤数','teamMaxSteps',data.max_steps,{type:'number',placeholder:'不设置',min:1,step:1});
  renderPresetSettings();updateSummaries();
  for(const id of expanded)if($(id))$(id).open=true;
  const footer=node('div','dialog-footer'),saved=node('span','field-hint');
  saved.id='teamSettingsSaved';saved.setAttribute('role','status');
  footer.append(saved,action('重新读取',()=>{if(unsaved())return loadSettings();},'caption-button'));
  const use=action('',useConfig,config.editor.mode==='chat'?'primary-button':'secondary-button');use.id='teamUseConfig';footer.append(use);
  if(config.editor.mode==='auto')footer.append(action('保存设置',saveSettings,'primary-button'));
  else if(config.editor.mode==='preset')footer.append(action('更新预设',()=>savePreset(true),'primary-button'));
  else if(config.editor.mode==='history')footer.append(action('另存历史配置',()=>revealSetting($('teamPresetName')),'primary-button'));
  settingsBody.append(footer);updateUseButton();
}
function routeListDescription(id){
  return document.querySelector('#teamRouteList [data-route-id="'+CSS.escape(id)+'"] .team-route-description');
}
function editRoute(route,box){if(invalidSetting(box))return;box.hidden=false;box.replaceChildren();const id=route.route_id,profile=config.profiles[id]||{},head=node('div','team-inline-heading');head.append(node('h4','',routeName(route)),action('收起',()=>box.hidden=true,'caption-button'));box.append(head);const grid=node('div','team-form-grid');box.append(grid);const bind=(name,label,value,options)=>{const input=field(grid,label,'teamRouteProfile'+name,value,options);input.addEventListener('change',()=>{const changed=config.profiles[id]||(config.profiles[id]={});changed[name]=name==='preferred_for'?input.value.split(/[，,\n]/).map(s=>s.trim()).filter(Boolean):input.value;config.dirty=true;updateUseButton();$('teamSettingsSaved').textContent='未保存';});return input;};
if(profile.enabled===false&&route.configured!==false){
  const enable=action('重新启用此模型',()=>{
    profile.enabled=true;config.dirty=true;updateUseButton();$('teamSettingsSaved').textContent='未保存';
    refreshModelOptions();config.paintPool();enable.remove();
  },'caption-button');
  head.append(enable);
}
const style=bind('prompt_style','提示风格',profile.prompt_style||'auto',{choices:Object.entries(promptLabels)});
describeChoice(style,'teamRoutePromptHelp',promptHelp,grid);
style.addEventListener('change',()=>{
  const description=routeListDescription(id);
  if(description)description.textContent=routeDescription(route,true);
});
bind('service_origin','服务来源',profile.service_origin||route.service_origin||'unknown',{choices:Object.entries(origins)});bind('operator','服务运营方',profile.operator||route.operator||'',{});bind('upstream','已知上游',profile.upstream||route.upstream||'',{placeholder:'未知可留空'});bind('account_pool','共享账户 / 额度池',profile.account_pool||route.account_pool||'',{});const modelLevel=profile.effort??'';
const level=bind('effort','模型思考强度',modelLevel,{choices:effortOptions(route,'profile',modelLevel)});
level.addEventListener('change',()=>{const description=routeListDescription(id);if(description)description.textContent=routeDescription(route,true);});
bind('preferred_for','适合任务（逗号分隔）',(profile.preferred_for||[]).join('，'),{placeholder:'例如：代码、文档、实验分析'});
editRoutePrice(route,box,profile);
const observations=Array.isArray(route.observations)?route.observations:[];if(observations.length){const detail=node('details','team-record');detail.append(node('summary','','实际使用记录（'+observations.length+'）'));for(const item of observations)detail.append(note([item.capability,status(item.outcome||item.status),item.created_at||item.updated_at,item.evidence].map(textOf).filter(Boolean).join(' · ')));box.append(detail);}}
function editRoutePrice(route,box,profile){const current=(Object.hasOwn(profile,'price')?profile.price:route.price)||{},detail=node('details','team-record'),grid=node('div','team-form-grid'),inputs={};detail.id='teamRoutePrice';detail.open=Boolean(Object.keys(current).length);detail.append(node('summary','','价格'),grid);box.append(detail);
inputs.currency=field(grid,'币种（ISO 三字母）','teamRoutePricecurrency',current.currency||config.data.cash_currency||'CNY',{placeholder:'CNY / USD'});inputs.currency.maxLength=3;
for(const [key,label]of[['input_per_million','输入 · 每百万 Token'],['output_per_million','输出 · 每百万 Token'],['cached_input_per_million','缓存读取 · 每百万 Token'],['per_request','每次请求']])inputs[key]=field(grid,label,'teamRoutePrice'+key,current[key],{type:'number',min:0,step:'any',placeholder:'未知'});
inputs.source=field(grid,'价格出处（用户填写）','teamRoutePricesource',(current.source||'').replace(/^用户填写[：:]?\s*/,''),{placeholder:'价格页链接或说明'});inputs.checked_at=field(grid,'核对日期（自行填写）','teamRoutePricechecked_at',current.checked_at||'',{placeholder:'YYYY-MM-DD'});
const changed=()=>{config.dirty=true;const amounts={};let invalid=false;for(const key of ['input_per_million','output_per_million','cached_input_per_million','per_request']){const input=inputs[key],raw=input.value.trim();input.setCustomValidity('');if(!raw)continue;const number=Number(raw);if(!Number.isFinite(number)||number<0){input.setCustomValidity('价格须为非负数字；未知请留空。');invalid=true;}else amounts[key]=number;}const hasPrice=Object.keys(amounts).length>0,currency=inputs.currency.value.trim().toUpperCase();inputs.currency.setCustomValidity(hasPrice&&!/^[A-Z]{3}$/.test(currency)?'币种须为三个英文字母。':'');if(invalid||!inputs.currency.checkValidity())return;const target=config.profiles[route.route_id]||(config.profiles[route.route_id]={});if(!hasPrice){delete target.price;return;}target.price={currency,...amounts,source:'用户填写'+(inputs.source.value.trim()?'：'+inputs.source.value.trim():'')};if(inputs.checked_at.value.trim())target.price.checked_at=inputs.checked_at.value.trim();};
for(const input of Object.values(inputs))input.addEventListener('input',changed);detail.append(action('清空价格',()=>{for(const [key,input]of Object.entries(inputs)){input.value=key==='currency'?config.data.cash_currency||'CNY':'';input.setCustomValidity('');}const target=config.profiles[route.route_id]||(config.profiles[route.route_id]={});delete target.price;config.dirty=true;updateUseButton();$('teamSettingsSaved').textContent='未保存';},'caption-button'));}
function optionalNumber(id){const value=$(id).value.trim();if(!value)return null;const parsed=Number(value);if(!Number.isFinite(parsed))throw new Error('请输入有效的预算数字。');return parsed;}
// Only freeze an inherited route when it was actually edited. A style-only
// override stays independent of the global route's availability and price.
function projectProfiles(profiles,base){
  if(!base.route_profile_overrides)return profiles;
  const result={},preferences=['prompt_style','effort'];
  for(const [id,current] of Object.entries(profiles)){
    const existing=base.route_profile_overrides[id],previous=base.route_profiles?.[id]||{};
    const changed=key=>JSON.stringify(current[key])!==JSON.stringify(previous[key]);
    const otherChanged=[...new Set([...Object.keys(previous),...Object.keys(current)])].some(key=>!preferences.includes(key)&&changed(key));
    const full=otherChanged||existing?.some(key=>!preferences.includes(key));
    const profile=full?{...current}:{};
    for(const key of preferences){
      if(changed(key)||existing?.includes(key))profile[key]=current[key];
      else if(!full||key==='prompt_style')delete profile[key];
    }
    if(existing||Object.keys(profile).length)result[id]=profile;
  }
  return result;
}
async function saveSettings(){if(config.busy||invalidSetting())return;const draftName=$('teamPresetName').value;config.busy=true;settingsError.hidden=true;const controls=[...settingsBody.querySelectorAll('button,input,select')],disabled=controls.map(e=>e.disabled);controls.forEach(e=>e.disabled=true);try{const patch={revision:config.base.revision,...captureSettings()};if(config.scope)for(const key of Object.keys(patch)){if(key!=='revision'&&JSON.stringify(patch[key])===JSON.stringify(config.base[key]))delete patch[key];}if(config.scope&&patch.route_profiles)patch.route_profiles=projectProfiles(patch.route_profiles,config.base);const result=await api('/api/team/settings',{...(config.scope?{project_id:config.scope}:{}),settings:patch});config.base=structuredClone(result.settings||result);config.data=structuredClone(config.base);config.routes=Array.isArray(result.routes)?result.routes:config.routes;config.selected=new Set(config.data.allowed_routes||[]);config.profiles=structuredClone(config.data.route_profiles||{});config.roles=structuredClone(config.data.role_bindings||{});const cached=catalogues.get(config.scope);if(cached?.data)Object.assign(cached.data,{settings:config.base,routes:config.routes});refreshActiveTeam();config.dirty=!!draftName.trim();renderSettings();$('teamPresetName').value=draftName;$('teamSettingsSaved').textContent=config.dirty?'已保存设置，预设未保存':'已保存';toast('项目组设置已保存');}catch(error){showSettingsError(error);if(error.status===409)settingsError.textContent='设置已被其他窗口更新；你的输入仍保留。请重新读取后合并，未自动覆盖。';}finally{config.busy=false;controls.forEach((e,i)=>e.disabled=disabled[i]);}}
function refreshActiveTeam(){
  if(!config.scope&&state.project?.id){
    const project=state.project.id;catalogues.delete(project);
    if(selection())loadCatalogue(project).then(()=>{if(state.project?.id===project)decorateProvider();}).catch(()=>{});
  }else decorateProvider();
}
async function restoreInheritance(){if(config.busy||!config.scope||!unsaved())return;config.busy=true;settingsError.hidden=true;try{const result=await api('/api/team/settings',{project_id:config.scope,settings:{revision:config.data.revision,inherit:config.data.overrides||[]}});config.data=result.settings||result;config.base=structuredClone(config.data);config.routes=result.routes||config.routes;const cached=catalogues.get(config.scope);if(cached?.data)Object.assign(cached.data,{settings:config.base,routes:config.routes});config.selected=new Set(config.data.allowed_routes||[]);config.profiles=structuredClone(config.data.route_profiles||{});config.roles=structuredClone(config.data.role_bindings||{});config.dirty=false;renderSettings();refreshActiveTeam();$('teamSettingsSaved').textContent='当前项目已恢复继承全局设置';}catch(error){showSettingsError(error);}finally{config.busy=false;}}
function openSettings(page='general'){if(settings.open){setSettingsPage(page);return;}renderGeneral();config.scope=state.project?.id||'';config.data=null;config.dirty=false;settingsError.hidden=true;if(!settings.open)settings.showModal();setSettingsPage(page);}

const panel=createDialog('projectTeamDialog','项目组'),panelHeader=node('div','team-overview-head'),panelStatus=node('p','field-hint'),panelActions=node('div','team-actions'),panelTabs=node('div','team-tabs'),panelBody=node('div','team-content'),panelError=node('p','team-error');panelError.setAttribute('role','alert');panelError.hidden=true;panelHeader.append(panelStatus,panelActions);panel.append(panelHeader,panelTabs,panelError,panelBody);
panelTabs.setAttribute('role','tablist');panelTabs.setAttribute('aria-label','项目组工作视图');
for(const [key,label]of[['tasks','任务与分工'],['messages','合作记录'],['artifacts','成果与验收'],['review','评价与历史'],['cost','成本与用量']]){const b=action(label,()=>{view.tab=key;renderTeam();},'team-tab');b.dataset.tab=key;b.setAttribute('role','tab');panelTabs.append(b);}
const trigger=button('项目组','share',()=>guarded(openTeam),'toolbar-button');trigger.id='openProjectTeam';trigger.hidden=true;trigger.title='查看项目组的分工、协作和交付证据';$('openDelegations')?.parentElement?.prepend(trigger);
function teamSnapshot(chat){return chat?.team&&typeof chat.team==='object'?chat.team:null;}
function contextChanged(){
  if(state.chat&&!selectionWrites.has(selectionKey()))selections.set(selectionKey(),savedSelection(state.chat));
  const current=selection(),id=state.chat?.id||'';
  $('modeSelect').value=current?'team':'full';
  if(current)decorateProvider();else renderEffort();
  if(view.chatId!==id){
    view.serial++;view.chatId=id;view.team=teamSnapshot(state.chat);view.taskId='';
    view.scores=null;view.scoresLoading=false;view.paintKey=null;view.scoreRequest=null;
    if(panel.open){panelBody.replaceChildren();refreshTeam();}
  }else if(teamSnapshot(state.chat))view.team=teamSnapshot(state.chat);
  trigger.hidden=!(id&&(view.team||state.chat?.team_id||composerMode()==='team'));
  if(panel.open)renderTeam(false);
  schedulePoll();
}
function restoreMode(chat){const key=selectionKey(chat);if(chat&&!selectionWrites.has(key))selections.set(key,savedSelection(chat));$('modeSelect').value=(selections.has(key)?selections.get(key):savedSelection(chat))?'team':'full';renderMode();}
async function refreshTeam(){
  const id=state.chat?.id;if(!id)return;
  if(view.fetching?.id===id&&view.fetching.serial===view.serial)return view.fetching.promise;
  const serial=++view.serial,request={id,serial};
  view.fetching=request;panelError.hidden=true;
  request.promise=api('/api/team?'+new URLSearchParams({chat_id:id})).then(data=>{
    if(serial!==view.serial||state.chat?.id!==id)return;
    const previousRun=teamSnapshot(state.chat)?.coordinator?.run_id;
    view.team=data.team||null;state.chat.team=view.team;
    const currentRun=view.team?.coordinator?.run_id;
    if(selection()&&currentRun&&currentRun!==previousRun&&!state.runs.has(id))startPolling(currentRun,id);
    contextChanged();
  }).catch(error=>{
    if(serial===view.serial&&panel.open){panelError.textContent=error.message;panelError.hidden=false;}
  }).finally(()=>{
    if(view.fetching===request){view.fetching=null;schedulePoll();}
  });
  return request.promise;
}
function schedulePoll(){
  clearTimeout(view.poll);
  const active=state.chat?.team?.status;
  if(!state.chat||view.controlling||['completed','cancelled'].includes(active))return;
  if((panel.open&&view.team)||(selection()&&active==='active'&&!state.runs.has(state.chat.id))){
    view.poll=setTimeout(refreshTeam,2500);
  }
}
async function openTeam(){view.chatId=state.chat?.id||'';if(!view.chatId)return;view.team=teamSnapshot(state.chat)||view.team;if(!panel.open)panel.showModal();renderTeam();await refreshTeam();}
panel.addEventListener('close',()=>{view.serial++;schedulePoll();});
async function controlTeam(actionName){const id=state.chat?.id;if(!id)return;if(actionName==='cancel'&&!window.confirm('停止这个项目组的当前工作？已完成的产物和证据会保留。'))return;view.controlling=true;view.serial++;clearTimeout(view.poll);panelActions.querySelectorAll('button').forEach(b=>b.disabled=true);try{const result=await api('/api/team',{chat_id:id,action:actionName,args:{}});if(state.chat?.id!==id)return;view.team=result.team||result;state.chat.team=view.team;if(actionName==='resume'){const loaded=await api('/api/chat?'+new URLSearchParams({id}));if(state.chat?.id!==id)return;state.chat.team_selection=loaded.chat.team_selection;restoreMode(state.chat);renderProvider();}renderTeam();}catch(error){panelError.textContent=error.message;panelError.hidden=false;}finally{view.controlling=false;panelActions.querySelectorAll('button').forEach(b=>b.disabled=false);schedulePoll();}}
function taskLabel(id){if(!id)return '负责人';return (view.team?.tasks||[]).find(t=>t.id===id)?.title||id;}
function record(title,value){const row=node('div','team-record');row.append(node('span','team-record-label',title),node('div','team-record-value',textOf(value)||'未记录'));return row;}
function renderTeam(force=true){if(!panel.open)return;const typing=document.activeElement;if(typing&&panelBody.contains(typing)&&typing.matches('textarea,input'))return;
  const team=view.team;
  // Live elapsed time belongs to the cost tab. Ignore it while reading tasks.
  const key=JSON.stringify([view.chatId,view.tab,view.taskId,team&&{...team,cost:view.tab==='cost'?team.cost:undefined}]);
  if(!force&&view.paintKey===key)return;
  const sameTask=view.lastTab===view.tab&&view.lastTask===view.taskId&&view.lastChat===view.chatId;
  const attempts=sameTask?new Map([...panelBody.querySelectorAll('.team-attempt')].map(el=>[el.dataset.attempt,el.open])):null;
  panelBody.replaceChildren();panelActions.replaceChildren();view.paintKey=key;
for(const b of panelTabs.children)b.setAttribute('aria-selected',String(b.dataset.tab===view.tab));if(!team){panelStatus.textContent='在模型选择中选择“项目组”，发送目标后开始。';panelBody.append(note('这里会保留任务分工、成员协作、产物和验收证据。'));return;}panelStatus.textContent=[team.goal,status(team.status)].filter(Boolean).join(' · ');if(!['completed','cancelled'].includes(team.status)){panelActions.append(action(team.status==='paused'?'继续派发':'暂停派发',()=>controlTeam(team.status==='paused'?'resume':'pause')),action('停止项目组',()=>controlTeam('cancel')));}panelActions.append(action('刷新',refreshTeam));
if(view.tab==='tasks'||view.tab==='artifacts')renderDelivery(team.delivery);
if(view.tab==='tasks')renderTasks(team);else if(view.tab==='messages')renderMessages(team);else if(view.tab==='artifacts')renderArtifacts(team);else if(view.tab==='review')renderReview(team);else renderCost(team);
  if(attempts)for(const row of panelBody.querySelectorAll('.team-attempt'))if(attempts.has(row.dataset.attempt))row.open=attempts.get(row.dataset.attempt);
  view.lastTab=view.tab;view.lastTask=view.taskId;view.lastChat=view.chatId;
}
function renderDelivery(delivery){
  if(!delivery||!['wish','verified'].includes(delivery.policy))return;
  const section=node('section','team-delivery-context');
  const parts=[deliveryLabels[delivery.policy]];
  if(Number.isInteger(delivery.criteria_count))parts.push('项目标准 '+delivery.criteria_count+' 项');
  if(delivery.project_review==='accepted')parts.push('项目验收已通过');
  section.append(node('h3','',parts.join(' · ')));
  if(delivery.current_request)section.append(record('本轮要求',delivery.current_request));
  if(delivery.latest_update?.text)section.append(record('最新补充',delivery.latest_update.text));
  if(delivery.warning)section.append(node('p','field-hint team-warning',delivery.warning));
  panelBody.append(section);
}
function appendScopeChange(container,task){
  const withdrawn=task.status==='withdrawn',restored=task.scope_change?.action==='restore';
  if(withdrawn||restored){
    const label=withdrawn?'已移出本轮交付 · 移出原因':'已恢复 · 原移出原因';
    const change=record(label,task.scope_change?.reason);
    change.classList.add('team-scope-change');container.append(change);
  }
}
function appendTaskRecords(container,task,withAttempts){
  const previous=task.status==='withdrawn'||(task.scope_change?.action==='restore'&&task.status==='needs_review'&&task.review?.current===false);
  if(previous){
    if(!task.publication&&!task.review&&!task.criteria?.length&&!(withAttempts&&task.attempts?.length))return;
    const history=node('details','team-record team-scope-history');
    history.append(node('summary','','移出前的记录，仅供回看'));
    container.append(history);container=history;
  }
  if(withAttempts)appendAttempts(container,task);
  if(task.publication)appendPublication(container,task.publication);
  appendCriteria(container,task.criteria,task.review);
}
function renderTasks(team){
  const owner=team.coordinator;
  if(owner?.model){
    const level=team.settings?.coordinator_effort;
    const source=state.providers.find(p=>p.id===owner.provider)?.label||owner.provider;
    panelBody.append(record('负责人',[owner.model,source,level!=null?'请求强度 · '+(effortNames[level]||level||'来源默认'):''].filter(Boolean).join(' · ')));
  }
  const tasks=Array.isArray(team.tasks)?team.tasks:[];if(!tasks.length){panelBody.append(note('负责人正在处理，暂未分派成员任务。'));return;}const layout=node('div','team-task-layout'),list=node('div','team-task-list'),detail=node('div','team-task-detail');layout.append(list,detail);panelBody.append(layout);if(!tasks.some(t=>t.id===view.taskId))view.taskId=(tasks.find(task=>task.status!=='withdrawn')||tasks[0]).id;for(const task of tasks){const b=action('',()=>{view.taskId=task.id;renderTeam();},'team-task-button');b.dataset.taskId=task.id;b.setAttribute('aria-pressed',String(task.id===view.taskId));b.append(node('strong','',task.title||task.goal||task.id),node('span','',[roleName(task.role),status(task.status)].filter(Boolean).join(' · ')));if(task.status!=='withdrawn'&&task.input_stale)b.append(node('small','team-warning','依赖产物已变化，需要复核'));list.append(b);}const task=tasks.find(t=>t.id===view.taskId);detail.append(node('h3','',task.title||task.id));
appendScopeChange(detail,task);
if(task.scope_change?.action==='restore')detail.append(record('当前状态',status(task.status)));
detail.append(record('任务目标',task.goal),record('依赖',(task.dependencies||[]).map(taskLabel).join('、')||'无'),record('写入范围',(task.write_scope||[]).join('、')||'未指定'),record('资源协调',(task.resources||[]).join('、')||'无专用资源'),record('岗位',roleName(task.role)||'未指定'));if(Array.isArray(task.review_targets)&&task.review_targets.length)detail.append(record('审查对象',task.review_targets.map(t=>taskLabel(t.task_id)+(t.manifest_sha256?' · 版本 '+String(t.manifest_sha256).slice(0,12):'')).join('、')));appendTaskRecords(detail,task,true);
if(task.status!=='withdrawn'&&(['accepted','needs_revision','rejected','failed'].includes(task.status)||task.rating))detail.append(ratingWidget(task.rating,task.id));}
function appendAttempts(detail,task){
const attempts=Array.isArray(task.attempts)?task.attempts:[];for(const attempt of attempts){const route=attempt.route||{},entry=node('details','team-attempt');entry.dataset.attempt=attempt.id||String(attempt.number);entry.open=attempt===attempts[attempts.length-1];entry.append(node('summary','','尝试 '+(attempt.number||'?')+' · '+status(attempt.status)),record('模型与来源',typeof route==='string'?route:[routeName(route),executionName(route),origins[route.service_origin]||route.service_origin,route.operator,route.account_pool,route.prompt_style!=='auto'?promptLabels[route.prompt_style]:''].filter(Boolean).join(' · ')));if(attempt.selection)entry.append(record('选型依据',selectionText(attempt.selection)));
const level=attempt.selection?.effective_effort??route.effort;
if(level!=null)entry.append(record('请求强度',[effortNames[level]||level||'来源默认',attempt.selection?.effort_reason].filter(Boolean).join(' · ')));if(attempt.permission)entry.append(record('权限',permissionText(attempt.permission,task.role)));const result=attempt.result;if(result)entry.append(record('返回结果',typeof result==='string'?result:result.text||result.summary||result));if(attempt.steps!=null)entry.append(record('可观测步骤',attempt.steps));detail.append(entry);}}
function renderMessages(team){const messages=Array.isArray(team.messages)?team.messages:[];if(!messages.length){panelBody.append(note('尚无成员间消息或提议。任务输入、结果与依赖仍可直接共享。'));return;}for(const message of messages){const item=node('article','team-message');item.append(node('div','team-message-heading',(message.kind==='user_update'?'用户补充':taskLabel(message.from_task_id))+' → '+(message.to_task_id?taskLabel(message.to_task_id):'项目组')+(message.kind==='proposal'?' · 提议':'')),node('p','team-message-text',message.text||''),node('small','',message.created_at||''));panelBody.append(item);}}
function appendPublication(container,publication){const box=node('section','team-publication');box.append(node('h4','','产物版本 '+(publication.version??'待登记')));if(publication.summary)box.append(node('p','',publication.summary));for(const artifact of publication.artifacts||[]){const row=node('div','team-artifact');row.append(node('strong','',artifact.label||artifact.path||'产物'));if(artifact.path){row.append(node('code','',artifact.path),action('打开',()=>api('/api/open',{project_id:state.project?.id,path:artifact.path}),'caption-button'));}if(artifact.sha256)row.append(node('small','','SHA256 '+artifact.sha256));box.append(row);}if(publication.manifest_sha256)box.append(record('清单指纹',publication.manifest_sha256));if(publication.evidence?.length){const e=node('details','team-record');e.append(node('summary','','验证证据（'+publication.evidence.length+'）'));for(const item of publication.evidence)e.append(node('pre','team-evidence',textOf(item)));box.append(e);}container.append(box);}
function appendCriteria(container,criteria,review){if((criteria||[]).length){const section=node('section','team-criteria');section.append(node('h4','','验收标准'));for(const criterion of criteria){const result=(review?.criteria||[]).find(c=>c.id===criterion.id||c.criterion_id===criterion.id);section.append(record(criterion.description||criterion.id,result?status(result.verdict||result.status)+(result.reason||result.note?' · '+(result.reason||result.note):''):'尚无该条验收结论'));}container.append(section);}if(review){container.append(record('审核结论',status(review.verdict)),record('依据与说明',review.note));if(review.manifest_sha256)container.append(record('审核所见版本指纹',review.manifest_sha256));}}
function renderArtifacts(team){panelBody.append(note('标准通过、已交付和用户确认分别记录。返回结果本身不等于验收。'));let found=false;if(team.publication){appendPublication(panelBody,team.publication);found=true;}
if(team.delivery&&team.review?.current===false){
  appendCriteria(panelBody,team.criteria,null);
  const history=node('details','team-record team-review-history');
  history.append(node('summary','','上次项目验收已失效，查看原记录'));
  appendCriteria(history,[],team.review);
  panelBody.append(history);found=true;
}else appendCriteria(panelBody,team.criteria,team.review);
for(const task of team.tasks||[]){
  const changed=task.status==='withdrawn'||task.scope_change?.action==='restore';
  if(!changed&&!task.publication&&!task.review&&!task.criteria?.length)continue;
  found=true;
  const section=node('details','team-delivery');
  section.open=changed||task.review?.verdict==='needs_revision';
  section.append(node('summary','',(task.title||task.id)+' · '+status(task.status)));
  appendScopeChange(section,task);
  appendTaskRecords(section,task,false);
  panelBody.append(section);
}
if(!found)panelBody.append(note('尚未登记产物与验收证据。'));}
function renderCost(team){
const unlimited=unlimitedText(team.budget_unlimited);
if(unlimited)panelBody.append(node('p','field-hint team-budget-line','未设上限 · '+unlimited));
const cost=team.cost||team.costs||{},money=value=>typeof value==='number'?value.toLocaleString('zh-CN',{maximumFractionDigits:6}):'未知';panelBody.append(note('现金费用、订阅消耗和人工投入分别记录。缺少渠道账单、价格或完整用量时保留未知，不折算为零成本。'));
const runtime=Number.isFinite(cost.wall_seconds)?Math.round(cost.wall_seconds):null;panelBody.append(record('累计项目时间',runtime==null?'未知':Math.floor(runtime/3600)+' 小时 '+Math.floor(runtime%3600/60)+' 分 '+runtime%60+' 秒（包含暂停和接续间隔）'),record('可观测模型步骤',cost.steps??(cost.known_steps!=null?'已记录 '+cost.known_steps+' · 完整总数未知':'未知')),record('未回报用量的运行',cost.runs_without_usage??cost.unknown_usage_attempts??'未知'));if(cost.runs_with_unknown_steps)panelBody.append(record('步骤未知的运行',cost.runs_with_unknown_steps));if(cost.active_runs!=null)panelBody.append(record('正在执行',cost.active_runs));
const cash=node('section','team-cost-cash');cash.append(node('h3','','现金费用'));if(Array.isArray(cost.cash)&&cost.cash.length){for(const item of cost.cash){const box=node('section','team-record');box.append(node('h4','',item.currency||'币种未说明'),record('已确认',money(item.confirmed)),record('估算',money(item.estimated)),record(item.complete?'合计':'已知部分小计',money(item.complete?item.amount:item.known_total)));if(!item.complete)box.append(note('完整费用未知'+(item.unknown_requests?' · '+item.unknown_requests+' 次请求尚不能定价':'')));cash.append(box);}}else cash.append(note('尚无可确认或估算的现金金额。未知费用不会显示为 0。'));if(cost.unknown_requests)cash.append(record('费用未知的请求',cost.unknown_requests));cash.append(note('不同币种分开统计；设置的现金停止阈值包含估算，在途费用可能尚未回报。'));panelBody.append(cash);
const subscriptions=node('section','team-cost-subscriptions');subscriptions.append(node('h3','','订阅消耗'));if(Array.isArray(cost.subscriptions)&&cost.subscriptions.length){for(const item of cost.subscriptions){const box=node('section','team-record');box.append(node('h4','',item.account_pool||'账户池未说明'),record('关联运行',(item.run_ids||[]).length),record('剩余额度',item.remaining??'未知'));appendUsage(box,item.usage);box.append(note(item.note||'订阅用量单列；不能推算剩余额度或按项目折现。'));subscriptions.append(box);}}else subscriptions.append(note('尚无订阅用量回执。'));panelBody.append(subscriptions,record('人工投入','尚未自动计量'));
if(cost.runs?.length){const detail=node('details','team-record');detail.append(node('summary','','按运行查看用量（'+cost.runs.length+'）'));for(const run of cost.runs){const box=node('section','team-record');box.append(node('h4','',run.route_id||run.run_id),record('职责 / 状态',[run.role,status(run.status)].filter(Boolean).join(' · ')),record('模型步骤',run.steps??'未知'));appendUsage(box,run.usage);detail.append(box);}panelBody.append(detail);}else if(cost.usage_records?.length){const detail=node('details','team-record');detail.append(node('summary','','实际用量回执（'+cost.usage_records.length+'）'));for(const usage of cost.usage_records)detail.append(node('pre','team-evidence',textOf(usage)));panelBody.append(detail);}}
function appendUsage(container,usage){if(!usage)return;for(const [key,label]of[['requests','请求记录'],['input_tokens','输入 Token'],['output_tokens','输出 Token'],['cache_read_tokens','缓存读取 Token']]){const known=usage.known_totals?.[key];container.append(record(label,usage[key]??(known!=null?'已记录 '+known+' · 完整总数未知':'未知')));}}
/* ---- 岗位分工、历史评分与评价（2026-12-11） ---- */
const ROLE_INFO=[['secretary','秘书','按需整理需求、跟进变更和交接'],['frontend','前端','实现界面与交互，验证使用流程'],
  ['backend','后端','实现接口与数据处理，验证行为'],['reviewer','审查','独立核对成果，指出缺口和依据']];
const ROLE_NAMES={coordinator:'负责人',director:'负责人',...Object.fromEntries(ROLE_INFO.map(([id,name])=>[id,name]))};
const RATING_TAGS=['一次到位','理解准确','返工较多','偏慢','偏贵','越界修改','沟通好'];
const ratingDrafts=new Map();
function roleName(role){if(!role)return '';return ROLE_NAMES[role]||String(role);}
function routeLabel(id){const route=(config.routes.length?config.routes:catalogue()?.routes||[]).find(r=>r.route_id===id);return route?routeName(route):String(id||'');}
function roleBindings(){return structuredClone(config.roles);}
function boundRoutes(){return Object.values(config.roles).map(item=>item?.route_id).filter(Boolean);}
function percent(value){return typeof value==='number'&&Number.isFinite(value)?Math.round(value*100)+'%':'未知';}
function historyText(stat){if(!stat)return '';const parts=[stat.samples+' 次'];if(stat.first_pass_rate!=null)parts.push('首次通过 '+percent(stat.first_pass_rate));if(stat.accept_rate!=null)parts.push('最终通过 '+percent(stat.accept_rate));if(stat.user_samples)parts.push('用户 '+Number(stat.user_stars).toFixed(1)+'★（'+stat.user_samples+'）');if(stat.low_sample)parts.push('样本不足');return parts.join(' · ');}
function roleStats(role){const group=(config.scores?.roles||[]).find(item=>item.role===role);return group?.routes||[];}
function roleCard(section,id){
  const card=node('section','team-role-card');card.dataset.role=id;
  const grid=node('div','team-form-grid'),history=node('p','team-role-history');
  card.append(grid,history);section.append(card);return {grid,history};
}
function paintRoleHistory(id,box,routeId){box.replaceChildren();if(!config.scores){return;}if(config.scores.error){return;}const stats=roleStats(id),current=stats.find(item=>item.route_id===routeId);if(current)box.append(document.createTextNode(historyText(current)));for(const tip of (config.scores.suggestions||[]).filter(item=>item.role===id&&item.suggested_route_id&&item.suggested_route_id!==routeId)){const line=node('span','team-role-tip','建议使用 '+routeLabel(tip.suggested_route_id)+(tip.reason?' · '+tip.reason:''));line.append(action('改用该模型',()=>{const select=$('teamRole_'+id);if(select){select.value=tip.suggested_route_id;select.dispatchEvent(new Event('change',{bubbles:true}));}},'caption-button'));box.append(line);}}
function renderRoles(section){
  config.roleHistory={};
  for(const [id,name,duty] of ROLE_INFO){
    const {grid,history}=roleCard(section,id);
    const heading=node('div','team-role-duty');heading.append(node('strong','',name),node('span','',duty));grid.before(heading);
    config.roleHistory[id]=history;
    const binding=config.roles[id]||{},current=binding.route_id||'';
    const select=modelSetting(grid,name+'模型','teamRole_'+id,current,'按任务选模型');
    const effort=reasoningSetting(grid,'teamRoleEffort_'+id,select,'role',binding.effort??'inherit');
    function changed(){
      const value=select.value;
      const next={...(value?{route_id:value}:{}),...(effort.value!=='inherit'?{effort:effort.value}:{})};
      if(Object.keys(next).length)config.roles[id]=next;else delete config.roles[id];
      if(value)config.selected.add(value);
      config.dirty=true;paintRoleHistory(id,history,value);
      refreshModelOptions();config.paintPool?.();updateSummaries();
    }
    select.addEventListener('change',changed);effort.addEventListener('change',changed);
    paintRoleHistory(id,history,current);
  }
}
async function loadScores(serial=config.serial){config.scoresRequest=serial;const project=config.scope;try{const data=await api('/api/team/scores'+(project?'?'+new URLSearchParams({project_id:project}):''));if(serial!==config.serial)return;config.scores=data||{};}catch(error){if(serial!==config.serial)return;config.scores={error:error.message||String(error)};}for(const [id]of ROLE_INFO){const box=config.roleHistory?.[id];if(!box)continue;paintRoleHistory(id,box,config.roles[id]?.route_id||'');}}
function unlimitedText(value){if(!value)return '';const names={cash:'现金',max_cash:'现金',runtime:'运行时间',max_runtime:'运行时间',steps:'模型步骤',max_steps:'模型步骤'};if(value===true)return '现金、运行时间、模型步骤';if(Array.isArray(value))return [...new Set(value.map(item=>names[item]||String(item)))].join('、');if(typeof value==='object')return [...new Set(Object.entries(value).filter(([,v])=>v).map(([k])=>names[k]||k))].join('、');return '';}
function selectionText(selection){const sources={task:'任务指定',role:'岗位绑定',recommend:'系统推荐',coordinator:'负责人'};const reasons=Array.isArray(selection.reasons)?selection.reasons.filter(r=>r&&!(selection.source==='role'&&/^岗位绑定[：:]/.test(r))):[];return [sources[selection.source]||selection.source||'未记录',selection.role?roleName(selection.role):''].filter(Boolean).join(' · ')+(reasons.length?' · '+reasons.join(' '):'');}
function permissionText(permission,role){const text=permission==='full'?'完全访问':permission==='read'?'只读':String(permission);return role==='reviewer'&&permission==='full'?text+' · 审查成员可写入':text;}
function ratingWidget(current,taskId){const chatId=view.chatId,key=JSON.stringify([chatId,view.team?.id,taskId??null]),draft=ratingDrafts.get(key)||{stars:current?.stars||0,tags:new Set(current?.tags||[]),note:current?.note||''};ratingDrafts.set(key,draft);const box=node('section','team-rating');box.append(node('h4','',taskId?'评价这个任务':'评价这次项目组交付'));if(current?.stars)box.append(note('当前评价：'+current.stars+'★'+(current.tags?.length?' · '+current.tags.join('、'):'')+(current.updated_at||current.created_at?' · '+configTime(current.updated_at||current.created_at):'')));const stars=node('div','team-stars');stars.setAttribute('role','radiogroup');stars.setAttribute('aria-label','星级');const paint=()=>{[...stars.children].forEach((b,i)=>{b.setAttribute('aria-checked',String(i+1===draft.stars));b.classList.toggle('on',i<draft.stars);});};for(let i=1;i<=5;i++){const b=node('button','team-star','★');b.type='button';b.setAttribute('role','radio');b.setAttribute('aria-label',i+' 星');b.addEventListener('click',()=>{draft.stars=i;paint();});stars.append(b);}const tags=node('div','team-rating-tags');for(const tag of RATING_TAGS){const t=node('button','team-rating-tag',tag);t.type='button';t.setAttribute('aria-pressed',String(draft.tags.has(tag)));t.addEventListener('click',()=>{if(draft.tags.has(tag))draft.tags.delete(tag);else draft.tags.add(tag);t.setAttribute('aria-pressed',String(draft.tags.has(tag)));});tags.append(t);}const text=node('textarea','text-input team-rating-note');text.rows=2;text.placeholder='可选：补充说明';text.value=draft.note;text.addEventListener('input',()=>{draft.note=text.value;});const result=node('span','field-hint');const row=node('div','team-rating-actions');const save=action(current?.stars?'更新评价':'保存评价',async()=>{if(!draft.stars){result.textContent='请先选择星级。';return;}save.disabled=true;try{await api('/api/team/rate',{chat_id:chatId,stars:draft.stars,tags:[...draft.tags],note:draft.note.trim(),...(taskId?{task_id:taskId}:{})});ratingDrafts.delete(key);if(view.chatId!==chatId)return;view.scoreRequest=null;view.scoresLoading=false;view.scores=null;view.serial++;view.paintKey=null;result.textContent='已保存';text.blur();await refreshTeam();}catch(error){result.textContent='没有保存：'+(error.message||String(error));}finally{save.disabled=false;}});row.append(save,result);paint();box.append(stars,tags,text,row,note(taskId?'任务评价计入该岗位所用模型与来源。':'整体评价只计入这份配置。'));return box;}
async function loadTeamScores(){
  const project=state.chat?.project_id||state.project?.id||'',token={};
  view.scoreRequest=token;view.scoresLoading=true;
  let scores;
  try{scores=await api('/api/team/scores'+(project?'?'+new URLSearchParams({project_id:project}):''))||{};}
  catch(error){scores={error:error.message||String(error)};}
  if(token!==view.scoreRequest)return;
  view.scores=scores;view.scoresLoading=false;
  if(panel.open&&view.tab==='review')renderTeam();
}
function renderReview(team){panelBody.append(ratingWidget(team.rating,null));const history=node('section','team-history');history.append(node('h3','','岗位历史表现'),note('按“岗位 × 模型与来源”汇总负责人验收、返工与用户评价。样本少于 3 次只作记录；提示不会自动修改配置。'));panelBody.append(history);if(!view.scores){history.append(note('正在读取历史记录…'));if(!view.scoresLoading)loadTeamScores();return;}if(view.scores.error){history.append(note('历史评分暂不可用：'+view.scores.error));return;}const groups=view.scores.roles||[];if(!groups.length){history.append(note('还没有历史记录。项目组任务经负责人验收后会自动记录。'));return;}for(const group of groups){const box=node('section','team-score-group');box.append(node('h4','',group.role?roleName(group.role):'未指定岗位'));const table=node('table','team-score-table'),head=node('tr');for(const label of ['模型与来源','样本','首次通过','最终通过','平均返工','耗时中位数','用户评价'])head.append(node('th','',label));const thead=node('thead');thead.append(head);const body=node('tbody');for(const stat of group.routes||[]){const row=node('tr');row.append(node('td','',routeLabel(stat.route_id)||stat.label||stat.route_id),node('td','',String(stat.samples??0)+(stat.low_sample?' · 不足':'')),node('td','',percent(stat.first_pass_rate)),node('td','',percent(stat.accept_rate)),node('td','',typeof stat.avg_revisions==='number'?stat.avg_revisions.toFixed(1):'未知'),node('td','',typeof stat.median_duration_ms==='number'?Math.round(stat.median_duration_ms/60000)+' 分钟':'未知'),node('td','',stat.user_samples?Number(stat.user_stars).toFixed(1)+'★（'+stat.user_samples+'）':'无'));body.append(row);}table.append(thead,body);const wrap=node('div','team-score-wrap');wrap.append(table);box.append(wrap);history.append(box);}for(const tip of view.scores.suggestions||[])history.append(note('提示 · '+roleName(tip.role)+'：'+routeLabel(tip.suggested_route_id)+(tip.reason?'（'+tip.reason+'）':'')+'。可在“设置 → 项目组 → 分工与审核”中改用。'));}
globalThis.MWTeam={openSettings,open:openTeam,contextChanged,restoreMode,refresh:refreshTeam,selection,selectionBusy,sendField,sent,renderTeamEffort,changeTeamEffort,ordinary,newDraft,decorateProvider,inputProvider,requestRoute,loadPicker,renderPicker,pickerCount};
setSettingsPage('general');contextChanged();
})();
