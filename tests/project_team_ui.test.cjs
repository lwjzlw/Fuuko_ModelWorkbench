// Local HTTP fixture and real browser: no credentials, model calls, or production data.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),path=require('path'),http=require('http'),assert=require('assert');
const root=path.resolve(__dirname,'..'),output=env.outputDir('project-team-ui');
const projectId='a'.repeat(32),chatId='b'.repeat(32),requests=[],errors=[];
const provider={id:'official_fixture',label:'官方测试来源',protocol:'responses',configured:true,model:'model-x',models:[{id:'model-x',capabilities:{text:true,tools:false,image_input:false}}],supports_images:true};
const relay={id:'relay_fixture',label:'测试中转站',protocol:'chat_completions',configured:true,model:'model-x',models:['model-x']};
const project={id:projectId,name:'项目组界面验证',path:'D:/Synthetic/Team',kind:'regular',archived:false};
const chat={team_selection:null,id:chatId,title:'项目组界面验证',project_id:projectId,provider:provider.id,model:provider.model,origin:'human',messages:[],links:[],archived:false};
const defaults={revision:0,project_id:projectId,overrides:[],inherited:[],strategy:'balanced',allowed_routes:[],coordinator:{},route_profiles:{},review_policy:'adaptive',workspace_policy:'shared',max_cash:null,cash_currency:'CNY',max_runtime:null,max_steps:null};
let saved=structuredClone(defaults),conflict=false,remoteRuns=[],automaticRun='',automaticStatus='complete';
const routes=[{route_id:'official_fixture::model-x',provider:provider.id,model:'model-x',label:'模型 X · 官方测试',harness:'MW',service_origin:'official',operator:'官方测试服务',account_pool:'账户甲',available:true,allowed:true,observations:[]},{route_id:'relay_fixture::model-x',provider:relay.id,model:'model-x',label:'模型 X · 中转测试',harness:'MW',service_origin:'relay',operator:'中转站 B',available:true,allowed:false,capabilities:[],observations:[]}];
for(const route of routes)route.effort_capability={mode:'level',options:[{value:'low',status:'declared'},{value:'high',status:'verified'}]};
const team={id:'team-fixture',chat_id:chatId,project_id:projectId,goal:'增加批量导出',status:'active',revision:2,tasks:[{id:'task-a',title:'导出实现',goal:'同名文件不能覆盖',status:'needs_revision',dependencies:[],write_scope:['src/export.py'],resources:['build-output'],attempts:[{id:'attempt-a',number:1,status:'returned',route:routes[1],result:{text:'候选已返回，等待验收'},steps:5}],criteria:[{id:'a1',description:'同名文件不得静默覆盖'}],publication:{version:1,summary:'导出候选',manifest_sha256:'abc123',artifacts:[{path:'out/result.txt',label:'导出结果',sha256:'def456'}],evidence:[{call_id:'test-a',exit_code:1,note:'覆盖行为不符合要求'}]},review:{verdict:'needs_revision',note:'只修复覆盖行为',criteria:[{id:'a1',verdict:'failed'}],manifest_sha256:'abc123'}},{id:'task-b',title:'使用说明',goal:'说明错误处理',status:'running',dependencies:[],write_scope:['docs/export.md'],attempts:[],criteria:[]}],messages:[{id:'message-a',from_task_id:'task-b',to_task_id:'task-a',kind:'message',text:'<img src=x onerror="window.__injected=true"> 请确认错误提示。',created_at:'2026-12-01T08:00:00Z'}],cost:{steps:null,known_steps:5,runs_with_unknown_steps:1,runs_without_usage:1,active_runs:1,wall_seconds:125,cash:[{currency:'USD',confirmed:1.2,estimated:0.3,known_total:1.5,amount:null,complete:false,unknown_requests:1},{currency:'CNY',confirmed:null,estimated:2.4,known_total:2.4,amount:2.4,complete:true,unknown_requests:0}],unknown_requests:1,subscriptions:[{account_pool:'official-cli-pool',run_ids:['a'],usage:{requests:1,input_tokens:100,output_tokens:null,known_totals:{output_tokens:20}},remaining:null}],runs:[{run_id:'a',route_id:routes[1].route_id,status:'running',steps:null,usage:{requests:1,input_tokens:100,output_tokens:20}}]}};
const otherChat={...chat,id:'c'.repeat(32),title:'另一个聊天',provider:relay.id,team_selection:null,messages:[]};const chats=new Map([[chat.id,chat],[otherChat.id,otherChat]]);let newChatIndex=0,selectionDelay=0;
const baseConfig=Object.fromEntries(Object.entries(defaults).filter(([key])=>!['revision','project_id','overrides','inherited'].includes(key)));
let presetListing={revision:1,presets:[{id:'preset-a',name:'研发项目组',settings:{...baseConfig,coordinator:{route_id:'relay_fixture::model-x',effort:'high'},allowed_routes:['relay_fixture::model-x']}}],history:[{id:'history-a',name:'昨日配置',project_id:projectId,created_at:'2026-12-01T12:00:00Z',settings:{...baseConfig,strategy:'time',coordinator:{route_id:'official_fixture::model-x',effort:'low'}}}]};
let server,browser,page;
function reply(res,value,code=200){res.writeHead(code,{'Content-Type':'application/json; charset=utf-8'});res.end(JSON.stringify(value));}
async function handle(req,res){const url=new URL(req.url,'http://fixture');let text='';for await(const part of req)text+=part;const body=text?JSON.parse(text):null;requests.push({path:url.pathname,query:url.search,body});
if(url.pathname==='/api/run-preferences')return reply(res,{run_preferences:{parallel_limit:body.parallel_limit,exclude_auto_sources:body.exclude_auto_sources},default:{provider:provider.id,model:provider.model,source:'auto'}});
if(url.pathname==='/api/bootstrap')return reply(res,{run_preferences:{parallel_limit:null,exclude_auto_sources:[]},providers:[provider,relay],projects:[project],default_provider:provider.id,default_model:provider.model,default_mode:'full'});
if(url.pathname==='/api/chats'){if(body){const created={...otherChat,id:String(++newChatIndex).padStart(32,'d'),provider:body.provider,model:body.model,messages:[],team_selection:null};chats.set(created.id,created);return reply(res,{chat:created});}return reply(res,{chats:[...chats.values()]});}
if(url.pathname==='/api/chat')return reply(res,{chat:chats.get(url.searchParams.get('id'))||chat});
if(url.pathname==='/api/chat/update'){const target=chats.get(body.id);Object.assign(target,body);if(body.select_ordinary)target.team_selection=null;return reply(res,{chat:target});}
if(url.pathname==='/api/team/presets'){let saved_id;if(body){if(body.revision!==presetListing.revision)return reply(res,{error:'conflict'},409);if(body.action==='remove')presetListing.presets=presetListing.presets.filter(p=>p.id!==body.id);else{saved_id=body.id||'preset-copy-'+presetListing.revision;const entry={id:saved_id,name:body.name,settings:body.settings,created_at:'2026-12-02T00:00:00Z'};presetListing.presets=presetListing.presets.filter(p=>p.id!==saved_id).concat(entry);}presetListing.revision++;}return reply(res,{...presetListing,...(saved_id?{saved_id}:{})});}
if(url.pathname==='/api/team/selection'){const target=chats.get(body.chat_id),entry=body.selection?.mode==='preset'?presetListing.presets.find(p=>p.id===body.selection.id):body.selection?.mode==='history'?presetListing.history.find(p=>p.id===body.selection.id):null;target.team_selection=body.selection?{...body.selection,...(entry?{name:entry.name}:{})}:null;const selection=structuredClone(target.team_selection);if(selectionDelay)await new Promise(r=>setTimeout(r,selectionDelay));return reply(res,{selection});}
if(url.pathname==='/api/team/settings'){if(body){if(conflict)return reply(res,{error:'revision conflict'},409);if(body.settings.revision!==saved.revision)return reply(res,{error:'revision conflict'},409);const patch={...body.settings};delete patch.revision;if(patch.inherit){saved={...structuredClone(defaults),revision:saved.revision+1};}else{saved={...saved,...patch,revision:saved.revision+1,overrides:[...new Set([...saved.overrides,...Object.keys(patch)])]};}}return reply(res,{settings:saved,routes});}
if(url.pathname==='/api/models'&&url.searchParams.get('provider')==='cold_cli'){
  const models=Array.from({length:9},(_,i)=>({id:'cli-'+i,label:'本机 cli-'+i}));
  if(url.searchParams.get('refresh')==='1')models.push({id:'cli-9',label:'本机 cli-9'});
  for(let i=routes.length-1;i>=0;i--)if(routes[i].provider==='cold_cli')routes.splice(i,1);
  for(const model of models)routes.push({route_id:'cold_cli::'+model.id,provider:'cold_cli',provider_label:'本机测试',label:model.label,model:model.id,source_kind:'cli',available:true,effort_capability:{mode:'level',options:[{value:'medium',status:'declared'}]}});
  if(!routes.some(r=>r.provider==='relay_codex')) routes.push({
    route_id:'relay_codex::cli-8',provider:'relay_codex',provider_label:'测试中转站',model:'cli-8',label:'API cli-8',
    harness:'Codex',source_kind:'cli_api',available:true});
  return reply(res,{models});
}
if(url.pathname==='/api/team/routes')return reply(res,{routes});
if(url.pathname==='/api/team'&&body?.action==='resume'&&body.args?.retry_run_id){
  assert.equal(body.args.retry_run_id,team.coordinator.run_id);
  team.coordinator={run_id:'owner-retry'};team.cost.active_runs=1;
  team.cost.runs.push({run_id:'owner-retry',role:'coordinator',status:'running'});
}
if(url.pathname==='/api/team'){if(body){team.status={pause:'paused',resume:'active',cancel:'cancelled'}[body.action]||team.status;if(body.action==='resume')chat.team_selection={mode:'auto'};}return reply(res,{team:chat.team?team:null});}
if(url.pathname==='/api/send'){const target=chats.get(body.chat_id);if(body.mode==='team'){target.provider=body.provider;target.model=body.model;target.team=team;const entry=body.team_config?.mode==='preset'?presetListing.presets.find(p=>p.id===body.team_config.id):body.team_config?.mode==='history'?presetListing.history.find(p=>p.id===body.team_config.id):null;target.team_selection={...(body.team_config||{mode:'auto'}),...(entry?{name:entry.name}:{})};}return reply(res,{run_id:'team-run-fixture-'+requests.filter(r=>r.path==='/api/send').length,omitted_messages:0});}
if(url.pathname==='/api/runs/active')return reply(res,{runs:remoteRuns});
if(url.pathname==='/api/run')return reply(res,{status:url.searchParams.get('id')===automaticRun?automaticStatus:'complete',events:[],next:0});
if(url.pathname==='/api/memories')return reply(res,{global:'',project:'',model:''});
if(url.pathname==='/api/effort')return reply(res,{provider:url.searchParams.get('provider'),model:'model-x',mode:'level',options:[{value:'high'},{value:'low'}]});
if(url.pathname.startsWith('/api/'))return reply(res,{ok:true,items:[],chats:[],runs:[],next_offset:null,item:null});
const file=path.resolve(root,'static',url.pathname==='/'?'index.html':decodeURIComponent(url.pathname.slice(1))),base=path.resolve(root,'static')+path.sep;if(!file.startsWith(base)||!fs.existsSync(file))return res.writeHead(404).end();const mime={'.html':'text/html','.js':'text/javascript','.css':'text/css','.woff2':'font/woff2'}[path.extname(file)]||'application/octet-stream';res.writeHead(200,{'Content-Type':mime+'; charset=utf-8'});res.end(fs.readFileSync(file));}
async function main(){server=http.createServer((req,res)=>handle(req,res).catch(e=>{errors.push(e.message);reply(res,{error:e.message},500);}));await new Promise(r=>server.listen(0,'127.0.0.1',r));const base='http://127.0.0.1:'+server.address().port;
browser=await chromium.launch({channel:'msedge',headless:true});page=await browser.newPage({viewport:{width:1280,height:900}});page.setDefaultTimeout(15000);page.on('pageerror',e=>errors.push(e.message));await page.route('**/*',route=>new URL(route.request().url()).origin===base?route.continue():route.abort());await page.goto(base+'/#token=synthetic&chat='+chatId);await page.waitForFunction(id=>state.chat?.id===id,chatId);
const openTeamPicker=async()=>{
  await page.locator('#teamAssistGroup #teamModeButton').click();
  await page.locator('#teamModeMenu #teamManaged').click();
  await page.locator('#teamPickerDialog #teamSearch').waitFor();
  assert(await page.locator('#modelDialog').isHidden());
};
const openModelPicker=async()=>{
  await page.locator('#modelPickerTrigger').click();
  await page.locator('#modelCatalog .model-option').first().waitFor();
  assert.equal(await page.locator('#modelKindTabs button').filter({hasText:/托管|项目组/}).count(),0);
  assert.equal(await page.locator('#modelDialog .team-model-option, #modelDialog [data-team-mode]').count(),0);
};
const assertManaged=async(name,owner)=>{
  assert.equal(await page.evaluate(()=>composerMode()),'team');
  assert.match(await page.locator('#teamModeButton').textContent(),/项目托管/);
  assert.match(await page.locator('#selectedModelName').textContent(),owner);
  assert.equal(await page.locator('#selectedSourceName').textContent(),name);
};
const assertTaskButtonFits=async()=>{
  const button=page.locator('#openProjectTeam');
  await button.waitFor();
  const {label,width,content}=await button.evaluate(el=>({
    label:el.getAttribute('aria-label')||el.textContent,width:el.clientWidth,content:el.scrollWidth
  }));
  assert.match(label,/任务记录/);
  assert(content<=width+1,'task record button content '+content+'px exceeds clickable width '+width+'px');
};
// The send flag clears before loadChat finishes and polling starts. A quiet UI in
// that gap does not prove this particular run has completed.
const sendTeamAndWait=async()=>{
  const expected='team-run-fixture-'+(requests.filter(r=>r.path==='/api/send').length+1);
  const [poll]=await Promise.all([
    page.waitForResponse(response=>{
      const url=new URL(response.url());
      return url.pathname==='/api/run'&&url.searchParams.get('id')===expected;
    }),
    page.locator('#sendMessage').click()
  ]);
  assert(poll.ok(),expected+' poll failed');
  assert.equal((await poll.json()).status,'complete',expected);
  const body=requests.filter(r=>r.path==='/api/send').at(-1).body;
  assert.equal(body.mode,'team');
  assert(!('team_assist' in body||'team_assist_settings' in body),'managed requests exclude director settings');
  await page.waitForFunction(()=>state.chat?.team&&!state.runs.size&&!composerDraft().sending&&!document.getElementById('modelPickerTrigger').disabled);
};
const pickTeam=async(mode,id='')=>{
  await openTeamPicker();
  const history=page.locator('#teamPickerList .team-picker-history');
  if(mode==='history'&&!await history.evaluate(el=>el.open))await history.locator('summary').click();
  const row=page.locator('#teamPickerList .team-model-option[data-team-mode="'+mode+'"]'+(id?'[data-team-id="'+id+'"]':''));
  await row.click();
  await page.waitForFunction(()=>!MWTeam.selectionBusy()&&!document.querySelector('#teamPickerDialog').open);
};
assert.equal(await page.locator('#modeSelect').isVisible(),false,'permission picker stays hidden');
assert.equal(await page.evaluate(()=>composerMode()),'full');
await openModelPicker();
await page.fill('#modelSearch','项目组');
assert.equal(await page.locator('#modelCatalog .team-model-option').count(),0,'search does not reintroduce team entries');
assert.equal(requests.filter(r=>r.path==='/api/team/presets'||r.path==='/api/team/settings').length,0,'ordinary model list is independent of the team catalogs');
await page.locator('#modelDialog [data-close-dialog="modelDialog"]').click();
await openTeamPicker();
await page.locator('#teamPickerList [data-team-id="preset-a"]').waitFor();
assert.equal(await page.locator('#teamPickerList .team-picker-history').evaluate(el=>el.open),false);
assert.equal(await page.locator('#teamPickerList .team-picker-history .team-model-option').count(),0,'collapsed history builds no rows');
assert(await page.locator('#modelSourceFilter').isHidden());
await page.fill('#teamSearch','昨日配置');
await page.locator('#teamPickerList [data-team-mode="history"]').waitFor();
assert.equal(await page.locator('#teamPickerList .team-model-option').count(),1);
await page.fill('#teamSearch','');
await page.screenshot({path:path.join(output,'team-picker.png')});
await page.setViewportSize({width:390,height:844});
await page.screenshot({path:path.join(output,'team-picker-mobile.png')});
assert(await page.locator('#teamPickerDialog').evaluate(n=>n.scrollWidth<=n.clientWidth+1));
await page.setViewportSize({width:1280,height:900});
await page.locator('#teamPickerList .team-model-option[data-team-mode="auto"]').click();
await page.waitForFunction(()=>!MWTeam.selectionBusy()&&!document.querySelector('#teamPickerDialog').open);
await assertManaged('自动配置',/model-x|模型 X|自动选择负责人/i);
assert.equal(await page.locator('#effortWrap').isVisible(),true);
assert.equal(await page.locator('#effortSelect option[value=max]').count(),0);
await page.selectOption('#effortSelect','auto');assert.equal(await page.inputValue('#effortSelect'),'auto');assert(await page.evaluate(()=>modelCanUse(currentModel(),composerMode())));
await page.locator('#promptInput').fill('失败时保留选择');
await page.route('**/api/send',r=>r.fulfill({status:409,contentType:'application/json',body:JSON.stringify({error:'模拟请求冲突'})}),{times:1});
await page.locator('#sendMessage').click();
await page.waitForFunction(()=>!composerDraft().sending);
assert.equal(await page.inputValue('#effortSelect'),'auto');
const image=await page.evaluate(()=>{const d={attachments:[{kind:'image',status:'ready'}]};const allowed=draftAttachmentIssue(d);const p=selectedProvider();p.supports_images=false;const adapter=draftAttachmentIssue(d);p.supports_images=true;return {allowed,adapter};});assert.equal(image.allowed,'');assert.match(image.adapter,/图片传输/);
await page.locator('#promptInput').fill('增加批量导出并验证');await sendTeamAndWait();const firstSend=requests.find(r=>r.path==='/api/send').body;assert.equal(firstSend.mode,'team');assert.deepEqual(firstSend.team_config,{mode:'auto'});assert.equal(firstSend.provider,provider.id);assert.equal(firstSend.model,'model-x');assert(!('effort' in firstSend));assert.equal(firstSend.team_effort,'auto');
assert.equal(await page.inputValue('#effortSelect'),'inherit');
// A failed ordinary-model save cannot cancel the previous choice.
await page.selectOption('#effortSelect','high');
await page.route('**/api/chat/update',r=>r.fulfill({status:400,json:{error:'模拟保存失败'}}),{times:1});
const previousSelection=requests.filter(r=>r.path==='/api/team/selection').length;
assert.match(await page.evaluate(()=>changeModel('relay_fixture','model-x').catch(e=>e.message)),/模拟保存失败/);
assert.equal(await page.evaluate(()=>MWTeam.selection().mode),'auto');
assert.equal(await page.inputValue('#effortSelect'),'high');
assert.equal(requests.filter(r=>r.path==='/api/team/selection').length,previousSelection);
assert.equal(chat.team_selection.mode,'auto');
// A regular model explicitly clears team selection even when the chat retains team history.
await openModelPicker();assert.equal(await page.locator('#setDefaultModel').isEnabled(),false);assert.equal(await page.locator('#modelCatalog .model-option.selected').count(),0);await page.locator('#modelCatalog .model-option').filter({hasText:'测试中转站'}).first().click();await page.waitForFunction(()=>state.provider==='relay_fixture'&&!MWTeam.selectionBusy());await page.evaluate(()=>loadChat(state.chat.id));assert.equal(await page.evaluate(()=>composerMode()),'full');assert.equal(chat.team_selection,null);assert(chat.team);await page.goto(base+'/#token=synthetic&chat='+chatId);await page.reload();await page.waitForFunction(id=>state.chat?.id===id,chatId);assert.equal(await page.evaluate(()=>composerMode()),'full');assert.equal(await page.locator('#selectedModelName').textContent(),'model-x');
assert.doesNotMatch(await page.locator('#teamModeButton').textContent(),/项目托管/);
await assertTaskButtonFits();
assert(await page.locator('#openProjectTeam').isVisible(),'history remains accessible in direct mode');
await pickTeam('preset','preset-a');
await assertManaged('研发项目组',/model-x/i);
await page.evaluate(()=>{state.provider='missing-ordinary-source';state.model='';renderProvider();});
await assertManaged('研发项目组',/model-x/i);
await page.selectOption('#effortSelect','low');await page.locator('#promptInput').fill('按预设执行');assert.equal(await page.locator('#sendMessage').isEnabled(),true,'named coordinator works without a previous ordinary model');await sendTeamAndWait();const presetSend=requests.filter(r=>r.path==='/api/send').pop().body;assert.deepEqual(presetSend.team_config,{mode:'preset',id:'preset-a'});assert.equal(presetSend.provider,relay.id);assert.equal(presetSend.model,'model-x');assert.equal(presetSend.team_effort,'low');assert(!('effort' in presetSend),'old ordinary-model effort is not sent for a preset');
const snapshot=presetListing.history[0].settings;
snapshot.coordinator.effort='';snapshot.route_profiles={[routes[0].route_id]:{effort:'high'}};
await pickTeam('history','history-a');await page.evaluate(()=>loadChat(state.chat.id));
assert.match(await page.locator('#effortSelect option:checked').innerText(),/来源默认/);
snapshot.coordinator.effort='low';snapshot.route_profiles={};assert.equal(await page.locator('#selectedSourceName').textContent(),'昨日配置');
// A delayed response to a selection in one chat cannot replace another chat's UI.
selectionDelay=700;await openTeamPicker();await page.locator('#teamPickerList [data-team-id="preset-a"]').click();
const sendCount=requests.filter(r=>r.path==='/api/send').length;await page.locator('#promptInput').fill('选择尚未保存时不能提前提交');await page.evaluate(()=>sendMessage());await page.evaluate(()=>executeCliCommand('/reset'));assert.equal(requests.filter(r=>r.path==='/api/cli/command').length,0);assert.equal(requests.filter(r=>r.path==='/api/send').length,sendCount);assert.match(await page.evaluate(async()=>{try{await MWTeam.ordinary();return 'unexpected success';}catch(error){return error.message;}}),/正在保存/);await page.evaluate(id=>loadChat(id),otherChat.id);await page.waitForTimeout(800);selectionDelay=0;assert.equal(await page.evaluate(()=>state.chat.id),otherChat.id);assert.equal(await page.evaluate(()=>composerMode()),'full');assert.doesNotMatch(await page.locator('#teamModeButton').textContent(),/项目托管/);
await page.evaluate(id=>loadChat(id),chatId);assert.equal(await page.locator('#selectedSourceName').textContent(),'研发项目组');await page.locator('#newChat').click();await page.waitForFunction(()=>!state.chat);assert.equal(await page.evaluate(()=>composerMode()),'full','new chat starts with an ordinary model');await pickTeam('history','history-a');await page.locator('#promptInput').fill('新聊天复用历史配置');await sendTeamAndWait();assert.notEqual(await page.evaluate(()=>state.chat.id),chatId);assert.equal(await page.locator('#selectedSourceName').textContent(),'昨日配置');assert.deepEqual(requests.filter(r=>r.path==='/api/send').pop().body.team_config,{mode:'history',id:'history-a'});
await page.evaluate(id=>loadChat(id),chatId);await pickTeam('auto');assert(requests.filter(r=>r.path==='/api/send').every(r=>[provider.id,relay.id].includes(r.body.provider)&&r.body.model==='model-x'),'no synthetic group ID reaches provider/model');
// A new coordinator appears without the details dialog being opened.
automaticRun='automatic-running';automaticStatus='running';team.coordinator={run_id:automaticRun};remoteRuns=[{...chat,run_id:automaticRun,waiting:false}];await page.evaluate(()=>refreshActiveRuns());await page.waitForFunction(id=>state.runs.get(state.chat.id)?.id===id,automaticRun);assert.equal(await page.locator('#projectTeamDialog').evaluate(d=>d.open),false);assert(requests.some(r=>r.path==='/api/run'&&r.query.includes('automatic-running')));
automaticStatus='complete';remoteRuns=[];chat.messages.push({id:'automatic-message-one',role:'assistant',content:'Automatic coordinator result',status:'complete',provider:provider.id,model:provider.model});await page.waitForFunction(()=>!state.runs.size&&state.chat.messages.some(m=>m.id==='automatic-message-one'));
// Even a continuation completed between active-run polls is discovered from team state.
automaticRun='automatic-already-finished';team.coordinator={run_id:automaticRun};chat.messages.push({id:'automatic-message-two',role:'assistant',content:'Fast coordinator result',status:'complete',provider:provider.id,model:provider.model});await page.waitForFunction(()=>state.chat.messages.some(m=>m.id==='automatic-message-two'));assert(requests.some(r=>r.path==='/api/run'&&r.query.includes('automatic-already-finished')));assert.equal(await page.locator('#projectTeamDialog').evaluate(d=>d.open),false);
// One entry reuses the CLI source selector. Check both fallback and active source.
await page.evaluate(()=>{window._origCli=openCliSettings;window._origProvider=state.provider;window._cliCalls=[];openCliSettings=id=>window._cliCalls.push(id);state.providers.push({kind:'cli',id:'cli-1',label:'Demo A'},{kind:'cli_api',id:'cli-2',label:'Demo B'});});
await page.locator('#configure').click();
assert.deepEqual(await page.locator('#settingsGeneralPage .team-settings-link').allTextContents(),['模型与来源','工作插件','界面配色','CLI 设置']);
await page.screenshot({path:path.join(output,'settings-home.png')});
await page.locator('#runPreferences > summary').click();
await page.fill('#ordinaryParallelLimit','9');
await page.locator('#runPreferences input[value="relay_fixture"]').check();
await page.locator('#runPreferences button').click();
await page.waitForFunction(()=>state.runPreferences.parallel_limit===9);
assert.deepEqual(requests.find(row=>row.path==='/api/run-preferences').body.exclude_auto_sources,[relay.id]);
assert.equal(await page.evaluate(()=>{const old=[state.provider,state.model];state.provider='relay_fixture';state.model='model-x';applyDefaultSelection();const id=state.provider;[state.provider,state.model]=old;renderProvider();return id;}),provider.id);
await page.screenshot({path:path.join(output,'run-preferences.png')});
await page.fill('#ordinaryParallelLimit','');
await page.locator('#runPreferences input[value="relay_fixture"]').uncheck();
await page.locator('#runPreferences button').click();await page.waitForFunction(()=>state.runPreferences.parallel_limit===null);
await page.locator('#runPreferences > summary').click();
const cliLink=page.locator('#settingsGeneralPage').getByRole('button',{name:'CLI 设置',exact:true});await cliLink.click();
await page.evaluate(()=>{state.provider='cli-2'; MWTeam.openSettings();});await cliLink.click();
assert.deepEqual(await page.evaluate(()=>window._cliCalls),['cli-1','cli-2']);
await page.evaluate(()=>{state.providers.splice(-2);state.provider=window._origProvider;openCliSettings=window._origCli;});
await page.evaluate(()=>state.providers.push({id:'cold_cli',kind:'cli',configured:true,models_loaded:false,models:[],label:'本机测试'}));
await page.locator('#configure').click();assert.equal(await page.locator('#settingsDialogTitle').textContent(),'设置');await page.getByRole('tab',{name:'项目托管',exact:true}).click();await page.locator('#teamStrategy').waitFor();assert.equal(await page.locator('#teamRouteList input[type=checkbox]:disabled').count(),0,'unknown capabilities do not disable routes');assert.equal(await page.locator('#teamMaxRuntime').inputValue(),'');assert.equal(await page.locator('#teamMaxSteps').inputValue(),'');assert.equal(await page.locator('#settingsDialog input[id*=oncurr]').count(),0);
assert.equal(await page.locator('#settingsDialog .team-fold[open]').count(),0);
assert.equal(await page.locator('.team-basics .team-field select').count(),6);
assert.equal(await page.locator('#teamRouteFilters select').count(),1);
assert.equal(await page.locator('#teamLoadCli').isVisible(),true);
const filterKind=async (parent,kind)=>page.locator(parent+' [data-kind="'+kind+'"]').click();
await filterKind('#teamRouteFilters','cli');
assert.equal(await page.locator('#teamCoordinator option[value="official_fixture::model-x"]').count(),0);
await filterKind('#teamRouteFilters','api');
assert.equal(await page.locator('#teamCoordinator option[value="official_fixture::model-x"]').count(),1);
await filterKind('#teamRouteFilters','');
assert.equal(await page.locator('#teamSettingsSaved').textContent(),'','filters must not dirty an unmodified preset');
await page.screenshot({path:path.join(output,'team-basics.png')});
await page.setViewportSize({width:390,height:844});
assert(await page.locator('#settingsDialog').evaluate(d=>d.scrollWidth<=d.clientWidth+1));
await page.screenshot({path:path.join(output,'team-basics-mobile.png')});
await page.setViewportSize({width:1280,height:900});
await page.selectOption('#teamStrategy','time');await page.getByRole('tab',{name:'常规',exact:true}).click();
page.once('dialog',d=>d.dismiss());await page.locator('#settingsGeneralPage').getByRole('button',{name:'工作插件',exact:true}).click();
assert(await page.locator('#settingsDialog').evaluate(d=>d.open));
await page.getByRole('tab',{name:'项目托管',exact:true}).click();assert.equal(await page.inputValue('#teamStrategy'),'time');
await page.locator('#teamRoutesGroup > summary').click();
// Loading a cold CLI catalog retains the active form, and a long list can be searched.
assert.equal(await page.inputValue('#teamCoordinator'),'');
assert(await page.locator('#teamCoordinatorEffort').isEnabled());
await page.selectOption('#teamCoordinatorEffort','high');
await page.locator('#teamLoadCli').click();
await page.locator('#teamCoordinatorSearch').waitFor();
assert.equal(await page.inputValue('#teamStrategy'),'time');
assert.equal(await page.inputValue('#teamCoordinatorEffort'),'high');
assert.equal(requests.filter(r=>r.path==='/api/models'&&r.query.includes('cold_cli')).length,1);
await page.locator('#teamCoordinatorSearch').click();
await filterKind('#teamSearchFilters','cli');
assert.equal(await page.locator('#teamSearchFilters select').inputValue(),'');
await page.selectOption('#teamSearchFilters select','cold_cli');
assert.equal(await page.locator('#teamModelSearchDialog .team-search-item').count(),10);
await page.locator('#teamModelSearchDialog input').fill('本机 cli-8');
assert.equal(await page.locator('#teamModelSearchDialog .team-search-item').count(),1);
await page.screenshot({path:path.join(output,'team-model-search.png')});
await page.locator('#teamModelSearchDialog input').press('Enter');
assert.equal(await page.inputValue('#teamCoordinator'),'cold_cli::cli-8');
assert.equal(await page.inputValue('#teamCoordinatorEffort'),'auto','incompatible old level follows the new model');
assert.equal(await page.locator('#teamCoordinatorEffort option[value=high]').count(),0);
// A warm refresh is scoped to this CLI. No reload of drafts or user choices.
assert.equal(await page.locator('#teamLoadCli').textContent(),'刷新 CLI');
await page.selectOption('#teamCoordinatorEffort','medium');
await page.locator('#teamLoadCli').click();
await page.locator('#teamCoordinator option[value="cold_cli::cli-9"]').waitFor({state:'attached'});
assert.equal(await page.inputValue('#teamCoordinator'),'cold_cli::cli-8');
assert.equal(await page.inputValue('#teamCoordinatorEffort'),'medium');
assert.equal(await page.inputValue('#teamStrategy'),'time');
assert(requests.some(r=>r.path==='/api/models'&&r.query.includes('refresh=1')&&r.query.includes('cold_cli')));
await filterKind('#teamPoolFilters','cli_api');
assert.equal(await page.locator('#teamRouteList [data-route-id="relay_codex::cli-8"]').count(),1);
assert.equal(await page.locator('#teamRouteList [data-route-id="cold_cli::cli-8"]').count(),0);
await filterKind('#teamPoolFilters','selected');
assert.equal(await page.locator('#teamRouteList [data-route-id="cold_cli::cli-8"]').count(),1);
assert.equal(await page.locator('#teamRouteList [data-route-id="relay_codex::cli-8"]').count(),0);
await filterKind('#teamPoolFilters','api');
assert.equal(await page.inputValue('#teamCoordinator'),'cold_cli::cli-8','category changes retain the current value');
assert.equal(await page.locator('#teamRouteList [data-route-id^="cold_cli::"]').count(),0);
await filterKind('#teamPoolFilters','');
await page.selectOption('#teamCoordinator','');
await page.selectOption('#teamCoordinatorEffort','auto');
await page.locator('#teamRolesGroup > summary').click();
await page.selectOption('#teamReviewPolicy','upstream');
await page.selectOption('#teamRoleScores','no');
await page.selectOption('#teamRoleEffort_secretary','low');
await page.selectOption('#teamRole_secretary','official_fixture::model-x');
const member=page.locator('#teamRouteList input[value="official_fixture::model-x"]');
assert(await member.isChecked());
await member.uncheck();
assert.equal(await page.inputValue('#teamRole_secretary'),'');
assert.equal(await page.inputValue('#teamRoleEffort_secretary'),'low');
await page.selectOption('#teamRoleEffort_secretary','inherit');
await page.locator('#teamRolesGroup > summary').click();
await page.locator('#teamBudgetGroup > summary').click();
await page.selectOption('#teamUnknownCost','pause');
await page.locator('#teamRouteList input[value="relay_fixture::model-x"]').check();await page.selectOption('#teamStrategy','quality');await page.selectOption('#teamCoordinator','relay_fixture::model-x');await page.selectOption('#teamCoordinatorEffort','high');await page.locator('#teamMaxRuntime').fill('2.5');await page.locator('#teamRouteList .team-route-row').filter({hasText:'中转测试'}).getByRole('button',{name:'来源信息'}).click();await page.locator('#teamRouteProfileoperator').fill('中转站 B（已说明）');await page.locator('#teamRouteProfilepreferred_for').fill('代码，文档');await page.locator('#teamRoutePrice summary').click();await page.locator('#teamRoutePricecurrency').fill('USD');await page.locator('#teamRoutePriceinput_per_million').fill('1.25');await page.locator('#teamRoutePriceoutput_per_million').fill('5');await page.locator('#teamRoutePricecached_input_per_million').fill('0');await page.locator('#teamRoutePricesource').fill('https://synthetic.invalid/pricing');await page.locator('#teamRoutePricechecked_at').fill('2026-12-01');await page.getByRole('button',{name:'保存设置',exact:true}).click();await page.locator('#teamSettingsSaved',{hasText:'已保存'}).waitFor();
const save=requests.filter(r=>r.path==='/api/team/settings'&&r.body).pop().body;assert.equal(save.settings.review_policy,'upstream');assert.equal(save.settings.use_role_scores,false);assert.equal(save.settings.pause_on_unknown_cost,true);assert.equal(save.project_id,projectId);assert.equal(save.settings.strategy,'quality');assert.deepEqual(save.settings.coordinator,{route_id:'relay_fixture::model-x',effort:'high'});assert.equal(save.settings.max_runtime,150);assert.deepEqual(save.settings.allowed_routes,['relay_fixture::model-x']);assert.equal(save.settings.route_profiles['relay_fixture::model-x'].operator,'中转站 B（已说明）');assert.deepEqual(save.settings.route_profiles['relay_fixture::model-x'].price,{currency:'USD',input_per_million:1.25,output_per_million:5,cached_input_per_million:0,source:'用户填写：https://synthetic.invalid/pricing',checked_at:'2026-12-01'});assert(!('max_steps' in save.settings),'unchanged inherited settings are not frozen');assert(!Object.keys(save.settings).some(k=>/parallel|concurrent|max_members/.test(k)));
await page.locator('#settingsDialog').evaluate(n=>n.scrollTop=0);await page.screenshot({path:path.join(output,'team-settings-desktop.png')});await page.locator('#teamRouteList .team-route-row').filter({hasText:'中转测试'}).getByRole('button',{name:'来源信息'}).click();assert.equal(await page.locator('#teamRoutePriceinput_per_million').inputValue(),'1.25');assert.equal(await page.locator('#teamRoutePricecached_input_per_million').inputValue(),'0');assert.equal(await page.locator('#teamRoutePriceper_request').inputValue(),'');await page.locator('#teamRoutePrice').scrollIntoViewIfNeeded();await page.screenshot({path:path.join(output,'team-route-price.png')});const beforeInvalid=requests.filter(r=>r.path==='/api/team/settings'&&r.body).length;await page.locator('#teamRoutePriceinput_per_million').fill('-1');await page.locator('#teamRoutesGroup > summary').click();await page.getByRole('button',{name:'保存设置',exact:true}).click();assert.equal(requests.filter(r=>r.path==='/api/team/settings'&&r.body).length,beforeInvalid,'invalid price is not submitted');assert(await page.locator('#teamRoutePriceinput_per_million').isVisible());await page.getByRole('button',{name:'清空价格',exact:true}).click();await Promise.all([page.waitForResponse(r=>new URL(r.url()).pathname==='/api/team/settings'&&r.request().method()==='POST'),page.getByRole('button',{name:'保存设置',exact:true}).click()]);assert(!('price' in saved.route_profiles['relay_fixture::model-x']),'clearing removes the price snapshot');

conflict=true;await page.selectOption('#teamStrategy','cash');await page.getByRole('button',{name:'保存设置',exact:true}).click();await page.locator('.team-error',{hasText:'输入仍保留'}).waitFor();assert.equal(await page.locator('#teamStrategy').inputValue(),'cash');conflict=false;page.once('dialog',d=>d.accept());await page.getByRole('button',{name:'重新读取',exact:true}).click();await page.waitForFunction(()=>document.querySelector('#teamStrategy')?.value==='quality');await page.locator('#teamPresetsGroup > summary').click();await page.getByRole('button',{name:'恢复全局继承',exact:true}).click();await page.locator('#teamSettingsSaved',{hasText:'恢复继承'}).waitFor();assert.equal(saved.strategy,'balanced');await page.locator('#settingsDialog .dialog-heading button').click();
await page.locator('#configure').click();await page.getByRole('tab',{name:'项目托管',exact:true}).click();await page.locator('#teamPresetSelect').waitFor();await page.selectOption('#teamPresetSelect','history:history-a');assert.equal(await page.locator('#teamStrategy').inputValue(),'time');assert.equal(await page.locator('#teamCoordinator').inputValue(),'official_fixture::model-x');assert.equal(await page.inputValue('#teamDeliveryPolicy'),'classic');
await page.selectOption('#teamDeliveryPolicy','wish');
await page.locator('#teamRoutesGroup > summary').click();
await page.locator('#teamPresetsGroup > summary').click();
const routeEditor=name=>page.locator('#teamRouteList .team-route-row').filter({hasText:name}).getByRole('button',{name:'来源信息'}).click();
await routeEditor('中转测试');await page.selectOption('#teamRouteProfileprompt_style','structured');
assert.match(await page.locator('[data-route-id="relay_fixture::model-x"] .team-route-description').innerText(),/分步核对/);
await routeEditor('官方测试');assert.equal(await page.inputValue('#teamRouteProfileprompt_style'),'auto');
await page.selectOption('#teamRouteProfileprompt_style','selective');
await page.locator('#teamPresetName').fill('从历史另存');await page.getByRole('button',{name:'另存为预设',exact:true}).click();await page.locator('#teamSettingsSaved',{hasText:'预设已保存'}).waitFor();const copied=presetListing.presets.find(p=>p.name==='从历史另存');assert(copied);
assert.equal(copied.settings.delivery_policy,'wish');
assert.deepEqual(copied.settings.route_profiles,{'official_fixture::model-x':{prompt_style:'selective'},'relay_fixture::model-x':{prompt_style:'structured'}});
await routeEditor('中转测试');assert.equal(await page.inputValue('#teamRouteProfileprompt_style'),'structured');
assert.equal(await page.inputValue('#teamDeliveryPolicy'),'wish');
assert(!Object.keys(copied.settings).some(key=>['revision','project_id','overrides','inherited'].includes(key)));presetListing.revision++; // Another chat changed the history, not this preset.
await page.locator('#teamPresetName').fill('已命名的项目组');await page.getByRole('button',{name:'更新预设',exact:true}).click();await page.locator('#teamSettingsSaved',{hasText:'预设已保存'}).waitFor();assert.equal(presetListing.presets.find(p=>p.id===copied.id).name,'已命名的项目组');
assert.equal(requests.filter(r=>r.path==='/api/team/presets'&&r.body?.id===copied.id).length,2);
await page.getByRole('button',{name:'使用这份配置',exact:true}).click();await page.waitForFunction(()=>!document.querySelector('#settingsDialog').open);assert.equal(await page.locator('#selectedSourceName').textContent(),'已命名的项目组');await page.locator('#configure').click();await page.getByRole('tab',{name:'项目托管',exact:true}).click();await page.locator('#teamPresetSelect').waitFor();await page.selectOption('#teamPresetSelect','preset:'+copied.id);await page.locator('#teamPresetsGroup > summary').click();// A real edit to this very preset must not be overwritten by the history conflict retry.
const competing=presetListing.presets.find(p=>p.id===copied.id);
competing.name='另一个窗口的新名字';presetListing.revision++;
await page.locator('#teamPresetName').fill('这里有未保存改动');
await page.getByRole('button',{name:'更新预设',exact:true}).click();
await page.locator('.team-error',{hasText:'这份预设已被更改'}).waitFor();
assert.equal(await page.inputValue('#teamPresetName'),'这里有未保存改动');
assert.equal(competing.name,'另一个窗口的新名字');
page.once('dialog',d=>d.accept());
await page.getByRole('button',{name:'重新读取',exact:true}).click();
await page.waitForFunction(()=>document.querySelector('#teamPresetName')?.value==='另一个窗口的新名字');
if(!await page.locator('#teamPresetsGroup').evaluate(n=>n.open))await page.locator('#teamPresetsGroup > summary').click();
await page.getByRole('button',{name:'删除预设',exact:true}).click();await page.locator('#teamSettingsSaved',{hasText:'预设已删除'}).waitFor();assert(!presetListing.presets.some(p=>p.id===copied.id));await page.locator('#settingsDialog .dialog-heading button').click();await pickTeam('auto');
await page.locator('#openProjectTeam').click();await page.locator('#projectTeamDialog [data-task-id="task-a"]').waitFor();assert.match(await page.locator('.team-task-detail').textContent(),/需要修订|只修复覆盖行为/);assert.match(await page.locator('.team-task-detail').textContent(),/abc123/);const attempt=page.locator('.team-attempt').first();
team.tasks[0].required_artifacts=['out/result.txt'];
team.cost.dispatch_paused=true;team.cost.dispatch_pause_reason='费用不明，已暂停派发';
await page.evaluate(()=>MWTeam.refresh());
assert.match(await page.locator('.team-required-files').first().textContent(),/out\/result.txt/);
assert.match(await page.locator('.team-cost-warning').textContent(),/暂停派发/);
team.cost.dispatch_paused=false;await page.evaluate(()=>MWTeam.refresh());
assert.equal(await page.locator('.team-cost-warning').count(),0);
await attempt.locator('summary').first().click();
assert.equal(await attempt.evaluate(n=>n.open),false);
await page.evaluate(()=>MWTeam.refresh());
assert.equal(await attempt.evaluate(n=>n.open),false,'manual or background refresh retains disclosure state');
await page.getByRole('button',{name:'暂停派发',exact:true}).click();await page.getByRole('button',{name:'继续派发',exact:true}).waitFor();assert.equal(team.status,'paused');assert.equal(await attempt.evaluate(n=>n.open),false);await page.getByRole('button',{name:'继续派发',exact:true}).click();await page.getByRole('button',{name:'暂停派发',exact:true}).waitFor();assert.equal(team.status,'active');
// A failed coordinator does not imply that its members are done.
team.cost.runs.push({run_id:team.coordinator.run_id,role:'coordinator',status:'error'});
await page.evaluate(()=>MWTeam.refresh());
const overview=page.locator('.team-overview-head');
assert.match(await overview.textContent(),/负责人执行失败，成员仍在运行/);
team.tasks[1].status='returned';team.cost.active_runs=0;team.cost.runs[0].status='complete';
const retryOwner=page.getByRole('button',{name:'重试负责人',exact:true});
await retryOwner.waitFor({timeout:9000}); // last member settlement is still polled
assert.match(await overview.textContent(),/负责人执行失败，等待重试/);
const teamReads=()=>requests.filter(r=>r.path==='/api/team'&&!r.body).length;
const beforeIdle=teamReads();
await page.waitForTimeout(2900);
assert.equal(teamReads(),beforeIdle,'idle failed team must stop polling');
await page.screenshot({path:path.join(output,'failed-owner.png')});
await Promise.all([page.waitForResponse(r=>new URL(r.url()).searchParams.get('id')==='owner-retry'),retryOwner.click()]);
await page.waitForFunction(()=>!state.runs.size);
assert.equal(requests.filter(r=>r.path==='/api/team'&&r.body?.args?.retry_run_id).length,1);
assert.doesNotMatch(await overview.textContent(),/负责人执行失败/);
await page.getByRole('tab',{name:'合作记录',exact:true}).click();assert.match(await page.locator('.team-message-text').textContent(),/<img/);assert.equal(await page.locator('.team-message img').count(),0);assert.equal(await page.evaluate(()=>window.__injected),undefined);
await page.getByRole('tab',{name:'成果与验收',exact:true}).click();await Promise.all([page.waitForResponse(r=>new URL(r.url()).pathname==='/api/open'),page.getByRole('button',{name:'打开',exact:true}).click()]);assert.equal(requests.filter(r=>r.path==='/api/open').pop().body.path,'out/result.txt');await page.getByRole('tab',{name:'成本与用量',exact:true}).click();assert.match(await page.locator('.team-content').textContent(),/未知/);assert.equal(await page.locator('.team-cost-cash > section').count(),2);assert.match(await page.locator('.team-cost-cash').textContent(),/USD.*已确认1.2.*估算0.3.*已知部分小计1.5/);assert.match(await page.locator('.team-cost-subscriptions').textContent(),/official-cli-pool.*剩余额度未知/);assert.match(await page.locator('.team-content').textContent(),/包含暂停和接续间隔/);assert.match(await page.locator('.team-content').textContent(),/已记录 5.*完整总数未知/);await page.getByRole('tab',{name:'任务与分工',exact:true}).click();
await page.screenshot({path:path.join(output,'team-work-desktop.png')});await page.setViewportSize({width:390,height:844});await page.screenshot({path:path.join(output,'team-work-mobile.png')});assert(await page.locator('#projectTeamDialog').evaluate(n=>n.getBoundingClientRect().left>=0&&n.getBoundingClientRect().right<=innerWidth&&n.scrollWidth<=n.clientWidth+1),'mobile panel fits without horizontal clipping');await page.locator('#projectTeamDialog .dialog-heading button').click();
await page.goto(base+'/#token=synthetic&chat='+chatId);await page.reload();await page.waitForFunction(id=>state.chat?.id===id,chatId);assert.equal(await page.locator('#modeSelect').inputValue(),'team','persisted team chat restores its mode');
await assertTaskButtonFits();
await page.locator('#openProjectTeam').click();page.once('dialog',d=>d.accept());await page.getByRole('button',{name:'停止项目组',exact:true}).click();await page.waitForFunction(()=>state.chat.team?.status==='cancelled');assert.equal(requests.filter(r=>r.path==='/api/team'&&r.body).pop().body.action,'cancel');assert.match(await page.locator('.team-overview-head').textContent(),/已停止/);assert.deepEqual(errors,[]);console.log('project_team_ui OK: separate team picker auto/preset/history, ordinary/null, cross-chat/draft/async restore, preset CRUD, coordinator, source settings/optional price, CAS conflict, inheritance, image capability, task/evidence, messages, pause/resume/cancel, automatic continuation, mobile; '+output);}
main().catch(async error=>{console.error(error);if(page)console.error(await page.evaluate(()=>({url:location.pathname+location.hash.replace(/token=[^&]+/,'token=fixture'),chat:state.chat?.id,project:state.project?.id,provider:state.provider,selection:MWTeam.selection(),error:document.querySelector('#errorText')?.textContent})));if(errors.length)console.error(errors);process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();if(server)await new Promise(r=>server.close(r));});
