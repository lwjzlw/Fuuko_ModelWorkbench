// Actual isolated Workbench HTTP service + synthetic worker processes + real Edge UI.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const cp=require('child_process'),path=require('path'),assert=require('assert');
const root=path.resolve(__dirname,'..'),output=env.outputDir('project-team-http-ui');
let child,browser;const errors=[],sent=[];const delay=ms=>new Promise(r=>setTimeout(r,ms));
async function main(){
 child=cp.spawn(env.pythonExe(),['-B',path.join(root,'tests','test_team_runtime_integration.py'),'--serve-ui'],{windowsHide:true,stdio:['pipe','pipe','pipe'],env:{...process.env,PYTHONIOENCODING:'utf-8',MW_TEAM_RUNTIME_FIXTURE:''}});let stdout='',stderr='';child.stdout.on('data',b=>stdout+=b);child.stderr.on('data',b=>stderr+=b);let session;for(let i=0;i<200;i++){const line=stdout.split(/\r?\n/).find(x=>x.startsWith('{')&&x.includes('chat_id'));if(line){session=JSON.parse(line);break;}if(child.exitCode!==null)throw new Error(stderr||stdout);await delay(50);}assert(session,stderr||'isolated backend did not start');
 const base='http://127.0.0.1:'+session.port;browser=await chromium.launch({channel:'msedge',headless:true});const page=await browser.newPage({viewport:{width:1280,height:900}});page.setDefaultTimeout(20000);page.on('pageerror',e=>errors.push(e.message));page.on('request',r=>{if(new URL(r.url()).pathname==='/api/send')sent.push(r.postDataJSON());});await page.route('**/*',route=>new URL(route.request().url()).origin===base?route.continue():route.abort());await page.goto(base+'/#token='+session.token+'&chat='+session.chat_id);await page.waitForFunction(id=>state.chat?.id===id,session.chat_id);
 const openTeamPicker=async()=>{
   await page.locator('#teamAssistGroup #teamModeButton').click();
   await page.locator('#teamModeMenu #teamManaged').click();
   await page.locator('#teamPickerDialog #teamSearch').waitFor();
   assert(await page.locator('#modelDialog').isHidden());
 };
 const assertManaged=async()=>{
   assert.match(await page.locator('#teamModeButton').textContent(),/项目托管/);
   assert.match(await page.locator('#selectedModelName').textContent(),/fixture-model/);
 };
 await page.locator('#configure').click();await page.getByRole('tab',{name:'项目托管',exact:true}).click();await page.locator('#teamStrategy').waitFor();assert.equal(await page.locator('#teamRouteList input[value="team_b::fixture-model"]').isChecked(),true);assert.equal(await page.locator('#teamMaxRuntime').inputValue(),'');assert.equal(await page.locator('#teamMaxSteps').inputValue(),'');await page.selectOption('#teamStrategy','quality');await page.selectOption('#teamCoordinator','team_b::fixture-model');await page.selectOption('#teamCoordinatorEffort','medium');await page.locator('#teamRoutesGroup > summary').click();await page.locator('#teamRouteList .team-route-row').first().getByRole('button',{name:'来源信息'}).click();await page.locator('#teamRoutePrice summary').click();await page.locator('#teamRoutePricecurrency').fill('USD');await page.locator('#teamRoutePriceinput_per_million').fill('1.25');await page.locator('#teamRoutePriceoutput_per_million').fill('5');await page.locator('#teamRoutePricecached_input_per_million').fill('0');await page.getByRole('button',{name:'保存设置',exact:true}).click();await page.locator('#teamSettingsSaved',{hasText:'已保存'}).waitFor();const actualSettings=await page.evaluate(project=>api('/api/team/settings?'+new URLSearchParams({project_id:project})),session.project_id);const actualPrice=Object.values(actualSettings.settings.route_profiles).find(p=>p.price)?.price;assert.deepEqual(actualPrice,{currency:'USD',input_per_million:1.25,output_per_million:5,cached_input_per_million:0,source:'用户填写'});await page.locator('#teamPresetsGroup > summary').click();await page.locator('#teamPresetName').fill('合成验证组');await page.getByRole('button',{name:'另存为预设',exact:true}).click();await page.locator('#teamSettingsSaved',{hasText:'预设已保存'}).waitFor();await page.getByRole('button',{name:'使用这份配置',exact:true}).click();await page.waitForFunction(()=>!document.querySelector('#settingsDialog').open);
 assert.equal(await page.locator('#modeSelect').isVisible(),false);await assertManaged();assert.equal(await page.locator('#selectedSourceName').textContent(),'合成验证组');assert.equal(await page.locator('#effortWrap').isVisible(),true);await page.selectOption('#effortSelect','high');await page.locator('#promptInput').fill('TEAM_FULL');await page.locator('#sendMessage').click();await page.waitForFunction(()=>state.chat?.messages?.some(m=>m.content?.includes('TEAM_VERIFIED_COMPLETE')),{},{timeout:90000});/* four worker subprocesses: ~10 s idle, slower under load */assert.equal(await page.locator('#modeSelect').inputValue(),'team');assert.equal(sent.length,1);assert.equal(sent[0].provider,'team_b');assert.equal(sent[0].model,'fixture-model');assert.equal(sent[0].team_config.mode,'preset');assert(!('effort' in sent[0]));assert.equal(sent[0].team_effort,'high');assert.equal(await page.inputValue('#effortSelect'),'inherit');const actualTeam=await page.evaluate(chat=>api('/api/team?'+new URLSearchParams({chat_id:chat})),session.chat_id);assert.equal(actualTeam.team.coordinator.provider,'team_b');assert.equal(actualTeam.team.settings.coordinator_effort,'high');
 assert.equal(sent[0].mode,'team');
 assert(!('team_assist' in sent[0]||'team_assist_settings' in sent[0]));
 assert(await page.locator('#openProjectTeam').and(page.getByRole('button',{name:/任务记录/})).isVisible());
 await page.locator('#openProjectTeam').click();await page.locator('#projectTeamDialog [data-task-id="member-0"]').waitFor();assert.equal(await page.locator('.team-task-button').count(),4);assert.match(await page.locator('.team-overview-head').textContent(),/已交付/);assert.match(await page.locator('.team-task-detail').textContent(),/标准通过/);assert.match(await page.locator('.team-task-detail').textContent(),/team_a|fixture-model/);
 await page.getByRole('tab',{name:'合作记录',exact:true}).click();assert((await page.locator('.team-message').count())>=5);await page.getByRole('tab',{name:'成果与验收',exact:true}).click();assert.equal(await page.locator('.team-publication').count(),5);assert.match(await page.locator('.team-content').textContent(),/SHA256/);await page.screenshot({path:path.join(output,'actual-team-delivered.png')});await page.getByRole('tab',{name:'成本与用量',exact:true}).click();assert.match(await page.locator('.team-content').textContent(),/未知|用量/);await page.getByRole('tab',{name:'任务与分工',exact:true}).click();await page.setViewportSize({width:390,height:844});await page.screenshot({path:path.join(output,'actual-team-mobile.png')});assert(await page.locator('#projectTeamDialog').evaluate(n=>n.scrollWidth<=n.clientWidth+1));await page.locator('#projectTeamDialog .dialog-heading button').click();await page.setViewportSize({width:1280,height:900});await page.locator('#modelPickerTrigger').click();
 assert.equal(await page.locator('#modelKindTabs button').filter({hasText:/托管|项目组/}).count(),0);
 assert.equal(await page.locator('#modelDialog .team-model-option, #modelDialog [data-team-mode]').count(),0);
 await page.locator('#modelCatalog .model-option').filter({hasText:'team_a'}).first().click();await page.waitForFunction(()=>!MWTeam.selectionBusy()&&!MWTeam.selection());const ordinary=await page.evaluate(chat=>api('/api/chat?'+new URLSearchParams({id:chat})),session.chat_id);assert.equal(ordinary.chat.team_selection,null);assert(ordinary.chat.team);await page.goto(base+'/#token='+session.token+'&chat='+session.chat_id);await page.reload();await page.waitForFunction(id=>state.chat?.id===id,session.chat_id);assert.equal(await page.evaluate(()=>composerMode()),'full');
 assert.doesNotMatch(await page.locator('#teamModeButton').textContent(),/项目托管/);
 assert(await page.locator('#openProjectTeam').isVisible(),'history remains accessible in direct mode');
 await openTeamPicker();
await page.locator('#teamPickerList .team-picker-history summary').click();await page.locator('#teamPickerList .team-model-option[data-team-mode="history"]').first().click();await page.waitForFunction(()=>!MWTeam.selectionBusy());assert.equal(await page.evaluate(()=>MWTeam.selection().mode),'history');await assertManaged();
await page.screenshot({path:path.join(output,'actual-team-history-selected.png')});
// A history edit applies directly to this chat without writing a preset or project setting.
const getListing=()=>page.evaluate(id=>api('/api/team/presets?'+new URLSearchParams({project_id:id})),session.project_id);
const getSettings=()=>page.evaluate(id=>api('/api/team/settings?'+new URLSearchParams({project_id:id})),session.project_id);
const before=await getListing(),beforeSettings=(await getSettings()).settings;
await page.evaluate(()=>MWTeam.openSettings('team'));
await page.locator('#teamCoordinator').waitFor();
assert((await page.inputValue('#teamPresetSelect')).startsWith('history:'));
await page.selectOption('#teamStrategy','time');
await page.selectOption('#teamCoordinatorEffort','auto');
await page.getByRole('button',{name:'仅用于本聊天',exact:true}).click();
await page.waitForFunction(()=>!document.querySelector('#settingsDialog').open&&!MWTeam.selectionBusy());
assert.equal(await page.evaluate(()=>MWTeam.selection()?.mode),'chat');
assert.deepEqual(await getListing(),before);
assert.deepEqual((await getSettings()).settings,beforeSettings);
const reopened=await page.evaluate(id=>api('/api/chat?'+new URLSearchParams({id})),session.chat_id);
assert.equal(reopened.chat.team_selection.mode,'chat');
await page.reload();
await page.waitForFunction(id=>state.chat?.id===id,session.chat_id);
assert.equal(await page.evaluate(()=>MWTeam.selection()?.mode),'chat');
assert.equal(await page.locator('#selectedSourceName').innerText(),'本聊天配置');
assert.equal(await page.evaluate(()=>MWTeam.selection().settings.strategy),'time');
assert.deepEqual(await page.evaluate(()=>MWTeam.sendField()),{team_config:{mode:'chat'}});
await page.evaluate(()=>MWTeam.openSettings('team'));
await page.locator('#teamCoordinator').waitFor();
assert.equal(await page.inputValue('#teamPresetSelect'),'chat');
assert.equal(await page.inputValue('#teamCoordinatorEffort'),'auto');
await page.screenshot({path:path.join(output,'chat-local.png')});
await page.locator('#settingsDialog .dialog-heading button').click();
await openTeamPicker();
const current=page.locator('#teamPickerList .team-model-option[data-team-mode=chat]');
await current.waitFor();
assert.equal(await current.count(),1);
await current.click();
await page.waitForFunction(()=>!MWTeam.selectionBusy());
assert.equal(await page.evaluate(()=>MWTeam.selection().settings.strategy),'time');
// Existing, completed work stays readable across all six changes of next-turn mode.
const chatSnapshot=async()=>page.evaluate(async id=>(await api('/api/chat?'+new URLSearchParams({id}))).chat,session.chat_id);
const savedChat=await chatSnapshot();
const modeButtons={direct:'#teamDirect',assist:'#teamAssistToggle',managed:'#teamManaged'};
for(const mode of ['assist','direct','managed','direct','assist','managed']){
  if(mode==='managed'){
    await openTeamPicker();
    await page.locator('#teamPickerList [data-team-mode="auto"]').click();
  }else{
    await page.locator('#teamModeButton').click();
    await page.locator('#teamModeMenu '+modeButtons[mode]).click();
  }
  await page.waitForFunction(mode=>!MWTeam.selectionBusy()&&document.querySelector('#teamAssistGroup').dataset.mode===mode,mode);
  const saved=await chatSnapshot();
  assert.equal(saved.team_assist,mode==='assist');
  if(mode==='managed')assert.equal(saved.team_selection.mode,'auto');
  else assert.equal(saved.team_selection,null);
  assert.equal(saved.provider,savedChat.provider);
  assert.equal(saved.model,savedChat.model);
  assert.deepEqual(saved.messages.map(m=>m.id),savedChat.messages.map(m=>m.id));
  await page.reload();
  await page.waitForFunction(id=>state.chat?.id===id,session.chat_id);
  assert.equal(await page.locator('#teamModeMenu [aria-pressed=true]').count(),1);
  assert.equal(await page.locator(modeButtons[mode]).getAttribute('aria-pressed'),'true');
  assert.equal(await page.evaluate(()=>composerMode()),mode==='managed'?'team':'full');
  assert.deepEqual(await page.evaluate(()=>MWTeam.sendField()),mode==='managed'?{team_config:{mode:'auto'}}:{team_assist:mode==='assist'});
  await page.locator('#openProjectTeam').click();
  await page.locator('#projectTeamDialog [data-task-id="member-0"]').waitFor();
  assert.equal(await page.locator('.team-task-button').count(),4);
  assert.match(await page.locator('.team-overview-head').textContent(),/已交付/);
  await page.getByRole('tab',{name:'成果与验收',exact:true}).click();
  assert.equal(await page.locator('.team-publication').count(),5);
  await page.locator('#projectTeamDialog .dialog-heading button').click();
  assert.equal(await page.locator(modeButtons[mode]).getAttribute('aria-pressed'),'true');
}
assert.equal(sent.length,1,'mode changes and viewing records must not submit new work');
const retained=await page.evaluate(async chat_id=>(await api('/api/team?'+new URLSearchParams({chat_id}))).team,session.chat_id);
assert.equal(retained.id,actualTeam.team.id);
assert.equal(retained.coordinator.run_id,actualTeam.team.coordinator.run_id);
assert.deepEqual(errors,[]);console.log('project_team_http_ui OK: actual backend picker/presets/history/coordinator/ordinary restore, all six mode switches in completed chat, four cross-route subprocesses, retained artifacts, collaboration, costs, mobile; '+output);
}
main().catch(e=>{console.error(e);if(errors.length)console.error(errors);process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();if(child){child.stdin.end('stop\n');for(let i=0;i<100&&child.exitCode===null;i++)await delay(50);if(child.exitCode===null){child.kill();await delay(200);}}});
