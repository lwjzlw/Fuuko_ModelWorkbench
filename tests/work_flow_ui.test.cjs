// End-to-end mixed agent and tool chronology check. No real provider.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const assert=require('node:assert/strict'),path=require('node:path'),cp=require('node:child_process');
const readline=require('node:readline'),{once}=require('node:events');

async function main(){
  const child=cp.spawn(env.pythonExe(),['-B',path.join(__dirname,'work_flow_fixture.py'),'--serve-ui'],{
    windowsHide:true,stdio:['pipe','pipe','inherit'],env:{...process.env,PYTHONIOENCODING:'utf-8',MW_TEAM_RUNTIME_FIXTURE:''}
  });
  let browser;
  try{
    const lines=readline.createInterface({input:child.stdout});
    const [line]=await once(lines,'line',{signal:AbortSignal.timeout(15000)});
    const session=JSON.parse(line),base='http://127.0.0.1:'+session.port,output=env.outputDir('work-flow');
    browser=await chromium.launch({channel:'msedge',headless:true});
    const errors=[],page=await browser.newPage({viewport:{width:1480,height:990}});
    const capture=async name=>page.screenshot({path:path.join(output,name+'.png'),animations:'disabled'});
    page.setDefaultTimeout(6500);page.on('pageerror',e=>errors.push(e.message));
    let reads=0;
    await page.route('**/*',r=>{
      const u=new URL(r.request().url());
      if(u.pathname==='/api/chat'&&u.searchParams.get('id')===session.child)reads++;
      return u.origin===base||u.protocol==='blob:'?r.continue():r.abort();
    });
    await page.goto(base+'/#token='+session.token+'&chat='+session.chat_id);
    const root=page.locator('#messageList .message.assistant'),work=root.locator('.message-work');
    const agents=root.locator('.agent-groups'),rows=agents.locator('.agent-row'),dock=page.locator('#agentInspector');
    const batches=work.locator('.work-batch'),details=work.locator('.tool-details');
    await root.locator('[data-kind=auxiliary]').waitFor({state:'attached'});
    assert.equal(await agents.count(),1);assert.equal(await rows.count(),2);
    assert.equal(await root.locator('.delegation-list').count(),0);
    assert.equal(await work.evaluate(w=>w.open),false);
    await work.locator(':scope>summary').click();
    assert.equal(await batches.count(),3);
    assert.deepEqual(await work.locator('.process-log').evaluate(log=>[...log.children].map(n=>n.className)),
      ['work-batch','process-segment','work-batch','process-segment','work-batch']);
    assert(await details.evaluateAll(all=>all.every(d=>!d.open)));
    await batches.nth(1).locator('.work-images img').waitFor();
    await agents.locator(':scope>summary').click();
    assert.equal(reads,0);
    await rows.filter({hasText:'图表校对'}).click();
    await dock.getByText(/建议将/).waitFor();
    assert.equal(reads,1);
    assert.doesNotMatch(await dock.textContent(),/后续轮次|初稿还缺/);
    const versions=dock.getByLabel('查看本轮稿次');
    assert.equal(await versions.locator('option').count(),2);
    await versions.selectOption({index:0});
    assert.match(await dock.innerText(),/初稿还缺/);
    assert.doesNotMatch(await dock.textContent(),/后续轮次|建议将|逐月核实/);
    await capture('draft');
    await versions.selectOption({index:1});
    assert.equal(reads,1);
    assert.match(await dock.innerText(),/建议将/);
    assert.equal(await dock.locator('.work-batch + .process-segment').count(),1);
    assert.equal(await dock.locator('.delegation-open').innerText(),'在新窗口打开');
    assert.equal(await dock.locator('.tool-details').evaluate(n=>n.open),false);
    const checkStyle=async()=>assert(await page.evaluate(()=>{
      const answer=getComputedStyle(document.querySelector('.assistant>.message-content'));
      return [...document.querySelectorAll('.process-text p')].every(p=>{
        const v=getComputedStyle(p);
        return ['fontSize','color','fontFamily','lineHeight'].every(k=>v[k]===answer[k]);
      });
    }),'process and answer should use the same font and ink');
    await checkStyle();
    await page.mouse.move(0,0);await capture('overview');
    const wideScreen=page.viewportSize();
    await page.setViewportSize({width:820,height:760});
    await page.waitForFunction(()=>document.querySelector('.main-shell').clientWidth>=420);
    await dock.locator('.process-text').hover();
    await capture('agent-split');
    assert(await dock.evaluate(panel=>{
      const box=selector=>document.querySelector(selector).getBoundingClientRect();
      const main=box('.main-shell');
      return main.width>=420&&main.right<=panel.getBoundingClientRect().left+1&&
        box('#agentInspector .process-text').right<=box('#agentInspector .process-copy').left;
    }),'split view must preserve reading width and leave text clear of copy controls');
    await page.locator('#toggleSidebar').click();
    await dock.waitFor({state:'hidden'});
    assert(await page.locator('#sidebar').isVisible());
    await page.setViewportSize(wideScreen);
    await rows.filter({hasText:'图表校对'}).click();
    await dock.getByText(/建议将/).waitFor();
    await page.evaluate(()=>{themeState.background='#22252a';paintTheme();document.documentElement.dataset.readSize='large';});
    await checkStyle();await capture('dark');
    await dock.locator('#agentPicker').selectOption({index:0});
    assert.equal(await dock.locator('.agent-archive').count(),0);
    await dock.locator('#agentPicker').selectOption({index:1});assert.equal(reads,1);
    await page.keyboard.press('Escape');
    await details.nth(1).locator(':scope>summary').click();
    await page.evaluate(()=>renderMessages());
    assert.deepEqual(await details.evaluateAll(all=>all.map(d=>d.open)),[false,true,false]);
    await details.nth(1).locator(':scope>summary').click();
    await page.setViewportSize({width:390,height:830});
    await capture('narrow');
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await page.reload();
    await root.locator('[data-kind=auxiliary]').waitFor({state:'attached'});
    assert.equal(await agents.count(),1);assert.equal(await batches.count(),3);
    assert.equal(await work.locator('.tool-details[open]').count(),0);
    await page.evaluate(()=>{
      const msg=state.chat.messages.at(-1),record=state.chat.auxiliary_chats[0];
      for(const id of ['a','b'])msg.tools.push({name:'codex_subAgentActivity',status:'complete',
        call_id:id,arguments:{agent:id,activity:'started'},target_agent_id:id});
      state.chat.auxiliary_chats.push({...record,child_chat_id:'extra',child_message_id:null,title:'另一个辅助会话',status:'created'});
      renderMessages();
    });
    await agents.locator(':scope>summary').click();
    assert.equal(await rows.filter({visible:true}).count(),5);
    await rows.filter({hasText:'另一个辅助会话'}).click();
    await dock.getByText(/本轮暂无可显示的回复/).waitFor();
    assert.equal(await dock.locator('.delegation-message').count(),0);
    await page.keyboard.press('Escape');
    await page.evaluate(()=>{
      const run={...pollingState(),chatId:state.chat.id};
      const events=[
        {type:'tool',name:'read_file',arguments:{path:'first.md'},call_id:'one',status:'running'},
        {type:'text',segment:{seq:1,final:false},text:'第一段'},
        {type:'tool',name:'read_file',arguments:{path:'second.md'},call_id:'two',status:'running'},
        {type:'tool',name:'read_file',call_id:'one',status:'complete',arguments:{}},
        {type:'tool',name:'report_progress',arguments:{summary:'第二段'},status:'complete'},
        {type:'tool',name:'edit_file',arguments:{path:'last.md'},call_id:'last',status:'complete'},
      ];
      for(const e of events)applyPollEvent(run,e,true);
      state.chat.messages=[{id:'live',role:'assistant',status:'pending',content:''}];
      state.runs.set(state.chat.id,run);renderMessages();
    });
    assert.deepEqual(await work.locator('.process-log').evaluate(log=>[...log.children].map(n=>n.className)),
      ['work-batch','process-segment','work-batch','work-note','work-batch']);
    assert.match(await batches.first().innerText(),/first.md/);
    assert.deepEqual(errors,[]);
    console.log('mixed work flow OK: real history, scoped auxiliary reply, live ordering, images, themes and narrow window');
  }finally{
    if(browser)await browser.close();
    child.stdin.end('stop\n');
    if(child.exitCode===null)await once(child,'exit',{signal:AbortSignal.timeout(15000)});
  }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
