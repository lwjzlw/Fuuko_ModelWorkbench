// The production composer and optional team control, with offline fixture data.
const {chromium}=require('./browser_env.cjs').loadPlaywright();
const assert=require('node:assert/strict'),path=require('node:path'),fs=require('node:fs');
const root=path.resolve(__dirname,'../static'),base='http://127.0.0.1:8123';
const project={id:'a'.repeat(32),name:'界面验证',path:'D:/Synthetic/Director',kind:'regular'};
const providers=['codex_cli','fixture_gateway'].map((id,i)=>({
  id,label:i?'本机网关':'Codex CLI',configured:true,kind:i?'cli_api':'cli',protocol:'cli_codex',
  model:'gpt-test-model',models:['gpt-test-model','gpt-test-alternative']
}));
const chat={id:'b'.repeat(32),project_id:project.id,title:'会话一',origin:'human',team_assist:false,
  provider:providers[0].id,model:providers[0].model,team_selection:null,effort:'high',messages:[],links:[]};
const other={...chat,id:'c'.repeat(32),title:'会话二'};
const chats=new Map([[chat.id,chat],[other.id,other]]),sent=[],errors=[];
const routes=[
  {provider:'codex_cli',model:'gpt-6.3-astra',efforts:['high','ultra']},
  {provider:'codex_cli',model:'gpt-test-model',efforts:['high']},
  {provider:'qoder_cli',model:'kmodel_latest',efforts:[]},
  {provider:'fixture_gateway',model:'nova',efforts:['low','high']},
  {provider:'fixture_gateway',model:'offline',efforts:[],available:false},
].map(r=>({route_id:r.provider+'::'+r.model,available:true,label:r.model,...r}));
const templates=['general','development','research','creative'].map((id,i)=>({
  id,name:['综合交付','开发与排障','研究与汇报','内容创作'][i],description:id+' description',guide:id+' <b>guide</b>'
}));
const defaults={mode:'coordinate',budget:'quality',subagents:'auto',template:'general',note:'',members:[
  {route_id:routes[0].route_id,effort:'ultra',enabled:true},
  {route_id:routes[2].route_id,effort:'',enabled:true},
]};
const custom=new Map(),saved=[];
let globalSettings=defaults,revision=1,fail=false,delay=null,previewRequests=0,failSend=false,legacy=false,pollDelay=null;
const queries=[];
async function respond(route){
  const request=route.request(),url=new URL(request.url()),name=url.pathname;
  if(url.origin!==base)return route.abort();
  const body=request.postDataJSON(),reply=(json,status=200)=>route.fulfill({json,status});
  switch(name){
    case '/api/bootstrap':return reply({providers,projects:[project],default_provider:chat.provider,default_model:chat.model});
    case '/api/chats':
      if(!body)return reply({chats:[...chats.values()]});
      const created={...other,...body,id:'d'.repeat(32),team_assist:false};
      chats.set(created.id,created);
      return reply({chat:created});
    case '/api/chat':return reply({chat:chats.get(url.searchParams.get('id'))});
    case '/api/chat/update':{
      if(fail){fail=false;return reply({error:'保存失败'},409);}
      const target=chats.get(body.id);
      if(delay)await delay;
      Object.assign(target,body);
      if(body.select_ordinary||Object.hasOwn(body,'team_assist'))target.team_selection=null;
      return reply({chat:target});
    }
    case '/api/team/director':{
      const id=body?.chat_id||url.searchParams.get('chat_id');
      const provider=body?.provider||url.searchParams.get('provider');
      if(!body){previewRequests++;queries.push(Object.fromEntries(url.searchParams));}
      else{
        if(body.revision!==revision)return reply({error:'revision conflict'},409);
        saved.push(body);revision++;
        if(body.scope==='global')globalSettings=body.settings||defaults;
        else if(body.settings)custom.set(id,body.settings);
        else custom.delete(id);
      }
      if(legacy)return reply({settings:{mode:'coordinate',budget:'save',note:'',members:[]},defaults,
        revision,tools:[],guide:'旧模板',description:'旧版',scope:'global',routes});
      return reply({name:'总监模板',description:'由当前模型统筹',guide:'按需分工\n<em>协作建议</em>',tools:['mw new --aux','Qoder Kimi'],
        templates,agent_policy:{prefer_external:provider==='fixture_gateway',reason:provider==='fixture_gateway'?'优先外部成员，减少计费来源开销。':'按需使用订阅来源。'},
        defaults,global_settings:globalSettings,settings:custom.get(id)||globalSettings,
        scope:custom.has(id)?'chat':'global',revision,routes});
    }
    case '/api/team/selection':{
      const target=chats.get(body.chat_id);
      target.team_selection=body.selection;
      target.team_assist=false;
      return reply({selection:body.selection});
    }
    case '/api/team/presets':return reply({history:[],presets:[]});
    case '/api/team/settings':return reply({settings:{},routes:[]});
    case '/api/effort':return reply({...Object.fromEntries(url.searchParams),mode:'level',options:[{value:'high'}]});
    case '/api/send':
      sent.push(body);
      if(failSend){failSend=false;return reply({error:'本次未发送'},409);}
      chats.get(body.chat_id).team_assist=body.team_assist;
      if(body.team_assist_settings)custom.set(body.chat_id,body.team_assist_settings);
      return reply({run_id:'fixture-'+sent.length,omitted_messages:0});
    case '/api/run':
      if(pollDelay)await pollDelay;
      return reply({status:'complete',events:[],next:0});
    case '/api/memories':return reply({global:'',project:'',model:''});
    default:
      if(name.startsWith('/api/'))return reply({ok:true,items:[],chats:[],runs:[],next_offset:null,item:null});
      const file=path.resolve(root,name==='/'?'index.html':name.slice(1));
      if(!file.startsWith(root+path.sep)||!fs.existsSync(file))return route.fulfill({status:404});
      return route.fulfill({path:file});
  }
}
async function run(){
  const browser=await chromium.launch({channel:'msedge',headless:true});
  try{
    const page=await browser.newPage({viewport:{width:1280,height:840}});
    const snapshot=async name=>{
      if(!process.env.WORKBENCH_UI_OUTPUT_DIR)return;
      const dir=path.join(process.env.WORKBENCH_UI_OUTPUT_DIR,'director');
      fs.mkdirSync(dir,{recursive:true});
      await page.locator('#teamDirectorDialog').screenshot({path:path.join(dir,name+'.png'),animations:'disabled'});
    };
    page.setDefaultTimeout(9000);
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',respond);
    await page.goto(base+'/#token=synthetic&chat='+chat.id);
    await page.waitForFunction(id=>state.chat?.id===id,chat.id);
    const trigger=page.locator('#teamModeButton'),menu=page.locator('#teamModeMenu');
    const openMenu=async()=>{
      if(!await menu.isVisible())await trigger.click();
      await menu.waitFor();
    };
    const choose=async id=>{
      await openMenu();
      await menu.locator('#'+id).click();
      await menu.waitFor({state:'hidden'});
    };
    const edit=()=>choose('teamDirectorPreview');
    const manage=async()=>{
      await choose('teamManaged');
      await page.locator('#teamPickerDialog .team-model-option[data-team-mode="auto"]').click();
      await page.locator('#teamPickerDialog').waitFor({state:'hidden'});
      await page.waitForFunction(()=>!MWTeam.selectionBusy()&&MWTeam.selection()?.mode==='auto');
      assert.equal((await trigger.innerText()).trim(),'项目托管');
      assert.equal(await page.locator('#teamAssistToggle').getAttribute('aria-pressed'),'false');
      assert.equal(await page.evaluate(()=>composerMode()),'team');
      assert.equal(chat.team_assist,false);
      assert(!('team_assist' in await page.evaluate(()=>MWTeam.sendField())));
    };
    const check=async enabled=>{
      await page.waitForFunction(()=>!MWTeam.selectionBusy());
      assert.deepEqual(await menu.locator('[aria-pressed=true]').evaluateAll(nodes=>nodes.map(n=>n.id)),
        [enabled?'teamAssistToggle':'teamDirect']);
      assert.equal((await trigger.innerText()).trim(),enabled?'总监建议':'直接对话');
      assert.equal(await page.evaluate(()=>MWTeam.selection()),null);
      assert(await trigger.isEnabled());
    };
    const load=id=>page.evaluate(id=>loadChat(id),id);
    await check(false);
    assert.equal(previewRequests,0);
    assert.equal(await page.locator('#modelPickerTrigger + #teamAssistGroup').isVisible(),true);
    assert.equal(await page.locator('#teamAssistGroup>button').count(),1);
    await trigger.press('Enter');
    await menu.waitFor();
    await page.waitForFunction(()=>document.activeElement.id==='teamDirect');
    const checkmark=menu.locator('[data-icon=check]:visible');
    assert.equal(await checkmark.count(),1);
    assert.notEqual(await checkmark.innerHTML(),await menu.locator('[data-icon=chat]').innerHTML(),
      'the selected mode must not fall back to the default chat icon');
    await page.keyboard.press('ArrowUp');
    assert.equal(await page.evaluate(()=>document.activeElement.id),'teamManaged');
    await page.keyboard.press('ArrowDown');
    assert.equal(await page.evaluate(()=>document.activeElement.id),'teamDirect');
    await page.keyboard.press('Escape');
    await menu.waitFor({state:'hidden'});
    assert.equal(await page.evaluate(()=>document.activeElement.id),'teamModeButton');
    await edit();
    await page.locator('#directorMode').waitFor();
    assert.equal(await page.inputValue('#directorMode'),'coordinate');
    assert.equal(await page.inputValue('#directorBudget'),'quality');
    assert.equal(await page.inputValue('#directorSubagents'),'auto');
    assert.deepEqual(queries[0],{provider:chat.provider,model:chat.model,chat_id:chat.id});
    assert.equal(await page.evaluate(()=>document.activeElement.id),'directorTemplate');
    assert.match(await page.innerText('#directorPolicy'),/订阅来源/);
    assert.match(await page.innerText('.director-identity'),/Codex CLI/);
    const roster=page.locator('.director-roster summary');
    assert.equal(await page.locator('.director-member').first().isVisible(),false);
    assert.match(await roster.innerText(),/优先 gpt-6\.3-astra.*2 可用/s);
    await snapshot('collapsed');
    await page.click('.director-help summary');
    assert.match(await page.innerText('.director-paths'),/直接对话.*总监建议.*项目托管/s);
    await page.click('.director-help summary');
    await page.selectOption('#directorTemplate','development');
    assert.match(await page.innerText('#directorMethod'),/development description/);
    await page.selectOption('#directorSubagents','allow');
    assert.doesNotMatch(await page.innerText('#directorPolicy'),/订阅来源/);
    assert.equal(await page.locator('.director-effort').first().inputValue(),'ultra');
    assert.equal(await page.locator('.director-effort').last().isDisabled(),true);
    assert.equal(await page.locator('#directorNote').getAttribute('maxlength'),'500');
    await page.click('.director-help summary');
    await page.locator('#teamDirectorDialog .director-tools').waitFor();
    assert.equal(await page.locator('#teamDirectorDialog em').count(),0);
    assert.equal(await page.locator('#teamDirectorDialog b').count(),0);
    assert.match(await page.innerText('#teamDirectorDialog'),/development <b>guide/);
    assert.match(await page.innerText('#teamDirectorDialog'),/Qoder Kimi/);
    await page.click('.director-help summary');
    await roster.press('Enter');
    assert(await page.locator('.director-member').first().isVisible());
    await snapshot('expanded');
    await page.selectOption('#directorMode','participate');
    await page.selectOption('#directorBudget','balanced');
    await page.fill('#directorNote','预留复核预算');
    await page.locator('.director-effort').first().selectOption('high');
    await page.locator('.director-rank input').last().uncheck();
    assert.match(await roster.innerText(),/1 可用/);
    await page.getByRole('button',{name:'上移第 2 位'}).click();
    await page.click('#directorAdd');
    const last=page.locator('.director-member').last();
    assert(await last.locator('.director-model option').first().isDisabled(),'no duplicate members');
    await last.locator('.director-source').selectOption('fixture_gateway');
    assert(await last.locator('.director-source').evaluate(el=>el===document.activeElement));
    assert(await last.locator('.director-model option').last().isDisabled(),'no unavailable additions');
    await last.locator('.director-effort').selectOption('low');
    await page.selectOption('#directorTemplate','creative');
    assert.equal(await page.inputValue('#directorMode'),'participate');
    assert.equal(await page.inputValue('#directorBudget'),'balanced');
    for(const [width,height] of [[1280,740],[768,740],[390,740],[320,560],[640,320]]){
      await page.setViewportSize({width,height});
      assert(await page.locator('.director-body').evaluate(el=>el.scrollWidth<=el.clientWidth+1),'editor at '+width);
      assert(await page.locator('#teamDirectorDialog').evaluate(el=>el.scrollWidth<=el.clientWidth+1),'editor footer at '+width);
      assert(await page.locator('.director-footer').evaluate(el=>el.scrollWidth<=el.clientWidth+1),'footer at '+width);
      if(width===390){
        await roster.scrollIntoViewIfNeeded();
        await snapshot('narrow');
      }
      if(width<=425)assert.equal(await page.locator('.director-footer').evaluate(el=>getComputedStyle(el).display),'grid');
      for(const id of ['#directorReset','#directorSaveGlobal','#directorSaveChat']){
        const btn=page.locator(id);await btn.scrollIntoViewIfNeeded();
        const box=await btn.boundingBox();
        assert(box.x>=0&&box.x+box.width<=width&&box.y>=0&&box.y+box.height<=height+1,id+' clipped at '+width);
      }
    }
    await page.setViewportSize({width:1280,height:840});
    await page.click('#directorSaveChat');
    await page.locator('#directorFollow').waitFor();
    assert.deepEqual(saved[0],{scope:'chat',revision:1,chat_id:chat.id,provider:chat.provider,model:chat.model,settings:{
      template:'creative',subagents:'allow',
      mode:'participate',budget:'balanced',note:'预留复核预算',members:[
        {route_id:routes[2].route_id,effort:'',enabled:false},
        {route_id:routes[0].route_id,effort:'high',enabled:true},
        {route_id:routes[3].route_id,effort:'low',enabled:true}]}});
    await page.keyboard.press('Escape');
    assert.equal(await page.evaluate(()=>document.activeElement.id),'teamModeButton');
    await edit();
    await page.locator('#directorFollow').waitFor();
    assert.equal(await page.inputValue('#directorNote'),'预留复核预算');
    await page.click('#directorFollow');
    await page.locator('#directorFollow').waitFor({state:'detached'});
    assert.equal(saved[1].settings,null);
    assert.equal(await page.inputValue('#directorMode'),'coordinate');
    await roster.click();
    await page.getByRole('button',{name:'移除第 2 位'}).click();
    await page.getByRole('button',{name:'移除第 1 位'}).click();
    await roster.click();
    assert.match(await roster.innerText(),/暂无可调度/);
    assert.match(await page.innerText('.director-body'),/暂无可调度/);
    revision++;
    await page.click('#directorSaveGlobal');
    await page.locator('#directorReload').waitFor();
    assert.match(await page.innerText('#directorNotice'),/revision conflict/);
    assert.equal(await page.locator('.director-member').count(),0,'conflict keeps edits');
    page.once('dialog',d=>d.accept());
    await page.click('#directorReload');
    await page.locator('#directorMode').waitFor();
    await page.selectOption('#directorBudget','save');
    await page.click('#directorSaveGlobal');
    await page.getByText('全局模板已更新。').waitFor();
    assert.equal(saved[2].settings.budget,'save');
    await page.click('#directorReset');
    assert.equal(await page.inputValue('#directorBudget'),'quality');
    await page.click('#directorSaveGlobal');
    await page.getByText('全局模板已更新。').waitFor();
    assert.equal(saved[3].settings,null);
    assert.equal(chat.team_assist,false,'template changes do not enable the switch');
    await page.keyboard.press('Escape');
    await trigger.press('Space');
    await menu.locator('#teamAssistToggle').press('Space');
    await check(true);
    assert.equal(chat.team_assist,true);
    assert.equal(await page.evaluate(()=>composerMode()),'full');
    assert.equal(await page.inputValue('#effortSelect'),'high');
    assert.equal(await page.locator('#cliCommandsButton').evaluate(e=>e.hidden),false);
    for(const width of [1280,768,390,320]){
      await page.setViewportSize({width,height:800});
      const layout=await page.locator('.topbar').evaluate(el=>{
        const box=id=>el.querySelector(id).getBoundingClientRect(),model=box('#modelPickerTrigger'),group=box('#teamAssistGroup');
        return {fits:el.scrollWidth<=el.clientWidth+1,inline:group.x>=model.right&&group.top<model.bottom};
      });
      assert.deepEqual(layout,{fits:true,inline:true},'header at '+width+'px');
      await openMenu();
      await page.waitForFunction(()=>document.activeElement.id==='teamAssistToggle');
      const bounds=await menu.boundingBox();
      assert(bounds.x>=-1&&bounds.x+bounds.width<=width+1,'mode menu clipped at '+width);
      assert(await menu.evaluate(n=>n.scrollWidth<=n.clientWidth+1),'mode menu overflow at '+width);
      if(width<=390){
        if(process.env.WORKBENCH_UI_OUTPUT_DIR)await page.screenshot({
          path:path.join(process.env.WORKBENCH_UI_OUTPUT_DIR,'director','modes-'+width+'.png'),animations:'disabled'});
        await page.keyboard.press('ArrowDown');
        assert.equal(await page.evaluate(()=>document.activeElement.id),'teamManaged');
        await page.keyboard.press('Enter');
        const picker=page.locator('#teamPickerDialog');
        await picker.locator('.team-model-option[data-team-mode="auto"]').waitFor();
        assert(await picker.evaluate(n=>n.scrollWidth<=n.clientWidth+1&&n.getBoundingClientRect().right<=innerWidth+1),
          'managed picker overflow at '+width);
        await page.keyboard.press('Escape');
        await picker.waitFor({state:'hidden'});
        await check(true);
        await trigger.press('Enter');
        await page.waitForFunction(()=>document.activeElement.id==='teamAssistToggle');
        await page.keyboard.press('ArrowUp');
        await page.keyboard.press('Enter');
        await check(false);
        await trigger.press('Enter');
        await page.waitForFunction(()=>document.activeElement.id==='teamDirect');
        await page.keyboard.press('ArrowDown');
        await page.keyboard.press('Space');
        await check(true);
        continue;
      }
      await page.keyboard.press('Escape');
      await menu.waitFor({state:'hidden'});
    }
    await page.setViewportSize({width:1280,height:840});
    await load(other.id);
    await check(false);
    await load(chat.id);
    await check(true);
    fail=true;
    await choose('teamDirect');
    await check(true);
    assert.match(await page.innerText('#errorText'),/保存失败/);
    await page.click('#dismissError');
    await page.evaluate(()=>{state.chat.messages.push({role:'user',content:'test'});return changeModel('fixture_gateway','gpt-test-alternative');});
    await check(true);
    assert.match(await page.innerText('#toast'),/历史文字/);
    await edit();
    await page.locator('#directorTemplate').waitFor();
    assert.match(await page.innerText('#directorPolicy'),/优先外部.*计费来源/);
    assert.equal(queries.at(-1).provider,'fixture_gateway');
    await page.selectOption('#directorSubagents','allow');
    assert.doesNotMatch(await page.innerText('#directorPolicy'),/计费来源/);
    page.once('dialog',d=>d.dismiss());
    await page.keyboard.press('Escape');
    assert.equal(await page.inputValue('#directorSubagents'),'allow');
    page.once('dialog',d=>d.accept());
    await page.getByRole('button',{name:'关闭总监设置'}).click();
    await page.fill('#promptInput','继续工作');
    let finish;
    pollDelay=new Promise(resolve=>{finish=resolve;});
    await page.click('#sendMessage');
    await page.waitForFunction(()=>state.runs.size===1);
    assert(await trigger.isDisabled(),'cannot switch modes while the model is working');
    assert(await menu.isHidden());
    finish();pollDelay=null;
    await page.waitForFunction(()=>!composerDraft().sending&&!state.runs.size);
    assert.equal(sent[0].team_assist,true);
    assert.equal(sent[0].mode,'full');
    assert.equal(sent[0].provider,'fixture_gateway');
    assert.equal(sent[0].model,'gpt-test-alternative');
    assert.equal(sent[0].effort,'high');
    assert(!('team_config' in sent[0]));
    other.team_assist=true;
    let release;
    delay=new Promise(resolve=>{release=resolve;});
    await choose('teamDirect');
    assert(await trigger.isDisabled());
    await load(other.id);
    release();delay=null;
    await page.waitForFunction(()=>state.chatMutation.then(()=>true));
    await check(true);
    await load(chat.id);
    await check(false);
    await page.fill('#promptInput','普通工作');
    await page.click('#sendMessage');
    await page.waitForFunction(()=>!composerDraft().sending&&!state.runs.size);
    assert.equal(sent[1].team_assist,false);
    await choose('teamAssistToggle');
    await check(true);
    await page.click('#modelPickerTrigger');
    await page.locator('#modelDialog').waitFor();
    assert.equal(await page.locator('#modelDialog .team-model-option').count(),0);
    assert.doesNotMatch(await page.innerText('#modelKindTabs'),/项目组|项目托管/);
    await page.keyboard.press('Escape');
    await manage();
    fail=true;
    await choose('teamAssistToggle');
    await page.locator('#errorBanner').waitFor();
    assert.match(await page.innerText('#errorText'),/保存失败/);
    assert.equal(await page.evaluate(()=>MWTeam.selection()?.mode),'auto');
    assert.equal(await page.locator('#teamManaged').getAttribute('aria-pressed'),'true');
    assert.equal((await trigger.innerText()).trim(),'项目托管');
    assert.deepEqual(await page.evaluate(()=>MWTeam.sendField()),{team_config:{mode:'auto'}});
    await page.click('#dismissError');
    await choose('teamAssistToggle');
    await check(true);
    await manage();
    await choose('teamDirect');
    await check(false);
    await manage();
    await page.evaluate(()=>changeModel('codex_cli','gpt-test-model'));
    await check(false);
    await page.evaluate(()=>newChat());
    await check(false);
    await edit();
    await page.locator('#directorMode').waitFor();
    await page.selectOption('#directorTemplate','research');
    await page.click('#directorSaveChat');
    await page.locator('#directorFollow').waitFor();
    assert.equal(saved.length,4,'draft must not write global');
    await page.keyboard.press('Escape');
    assert.equal(await page.evaluate(()=>MWTeam.sendField().team_assist_settings),undefined);
    await choose('teamAssistToggle');
    await check(true);
    await page.fill('#promptInput','新任务');
    failSend=true;
    await page.click('#sendMessage');
    await page.waitForFunction(()=>!composerDraft().sending&&!state.runs.size);
    assert.equal(await page.evaluate(()=>MWTeam.sendField().team_assist_settings.template),'research');
    await page.click('#sendMessage');
    await page.waitForFunction(()=>state.chat?.id?.startsWith('d')&&!state.runs.size);
    assert.equal(sent[2].team_assist,true);
    assert.equal(sent[2].team_assist_settings.template,'research');
    assert.deepEqual(sent[2].team_assist_settings,sent[3].team_assist_settings);
    assert.equal(await page.evaluate(()=>MWTeam.sendField().team_assist_settings),undefined);
    await check(true);
    await page.evaluate(()=>newChat());
    await check(false);
    await choose('teamAssistToggle');await check(true);
    assert.equal(await page.evaluate(()=>MWTeam.sendField().team_assist_settings),undefined);
    legacy=true;
    await edit();
    await page.locator('#directorMode').waitFor();
    assert.equal(await page.inputValue('#directorBudget'),'save');
    assert.equal(await page.locator('#directorSubagents').count(),0);
    await page.keyboard.press('Escape');
    assert.deepEqual(errors,[]);
    console.log('director_toggle_ui OK: scope, defaults, budget, route ordering, efforts, revision conflict, keyboard, layout, context, rollback, pending write, model picker, managed mode, draft');
  }finally{await browser.close();}
}
run().catch(e=>{console.error(e,errors);process.exitCode=1;});
