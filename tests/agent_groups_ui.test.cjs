// Exercise desktop rendering in an isolated offline chat. No live model calls.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const assert=require('node:assert/strict'),path=require('node:path'),cp=require('node:child_process');
const readline=require('node:readline'),{once}=require('node:events');

async function main(){
  const child=cp.spawn(env.pythonExe(),['-B',path.join(__dirname,'test_team_runtime_integration.py'),'--serve-ui'],{
    windowsHide:true,stdio:['pipe','pipe','inherit'],env:{...process.env,PYTHONIOENCODING:'utf-8',MW_TEAM_RUNTIME_FIXTURE:''}
  });
  let browser;
  try{
    const lines=readline.createInterface({input:child.stdout});
    const [line]=await once(lines,'line',{signal:AbortSignal.timeout(30000)});
    const session=JSON.parse(line),base='http://127.0.0.1:'+session.port;
    browser=await chromium.launch({channel:'msedge',headless:true});
    const errors=[],page=await browser.newPage({viewport:{width:960,height:760}});
    page.setDefaultTimeout(6000);
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():r.abort());
    await page.goto(base+'/#token='+session.token+'&chat='+session.chat_id);
    await page.waitForFunction(id=>state.chat?.id===id,session.chat_id);
    await page.evaluate(()=>{
      const now=new Date().toISOString();
      const msg={role:'assistant',id:'group',content:'',status:'pending',created_at:now};
      state.chat.messages=[msg];renderMessages();
      const origin={agent_id:'one',parent_call_id:'dispatch',agent_label:'/root/check'};
      const tools=[
        {name:'codex_subAgentActivity',arguments:{activity:'started',agent:origin.agent_label},call_id:'dispatch',status:'complete'},
        {name:'read_file',arguments:{path:'child-only.txt'},status:'running',call_id:'read',...origin},
        {name:'report_progress',arguments:{summary:'子进度'},status:'complete',call_id:'note',...origin},
        {name:'cc·Agent',target_agent_label:'复查',target_agent_id:'two',call_id:'nested',status:'complete',...origin},
        {name:'cc·Bash',arguments:{input:{command:'echo child'}},agent_id:'two',call_id:'shell',status:'error'}
      ];
      const run=window.fixtureRun={tools,chatId:state.chat.id,process:[],output:'',draft:'',requests:null,
        waiting:{call_id:'ask',question:'保留提问',options:['是','否'],agent:'子代理 /root/check'}};
      applyTextEvent(run,{text:'子正文',segment:{seq:1,step:1,final:false,...origin}});
      applyTextEvent(run,{text:'摘要内容',segment:{seq:2,step:1,final:false,kind:'thought'},...origin});
      applyTextEvent(run,{text:'子代理 复查\n\n旧记录',segment:{seq:3,step:1,final:false}});
      applyTextEvent(run,{text:'不能替换答案',segment:{seq:4,final:true},...origin});
      paintRun(run);
    });
    const output=env.outputDir('agent-groups');
    const capture=async name=>page.screenshot({path:path.join(output,name+'.png'),animations:'disabled'});
    const root=page.locator('[data-message-id="group"]'),panel=root.locator('.agent-groups');
    const row=panel.locator('.agent-row').first(),dock=page.locator('#agentInspector');
    const heading=panel.locator('.agent-heading');
    assert.equal(await panel.locator('.agent-total').textContent(),'2');
    assert.equal(await row.locator('.agent-name').textContent(),'check');
    assert.equal(await row.locator('.agent-status').textContent(),'进行中');
    assert.equal(await root.locator('.tool-entry,.process-segment,.message-resources').count(),0);
    assert.equal(await root.locator('.ask-card button').first().isVisible(),true);
    assert.doesNotMatch(await root.innerText(),/不能替换答案|摘要内容/);
    assert.equal(await dock.isVisible(),false);
    await heading.press('Enter');
    assert.equal(await row.isVisible(),false);
    await heading.press('Enter');
    await row.press('Space');
    await dock.getByText('子正文',{exact:true}).waitFor();
    assert.equal(await dock.locator('.process-thought[open]').count(),0);
    await dock.locator('.process-thought-summary').click();
    await dock.locator('.tool-details >summary').click();
    await page.evaluate(()=>{
      const run=window.fixtureRun;run.waiting=null;
      run.tools.push({name:'read_file',arguments:{path:'main-only.txt'},status:'complete',call_id:'top'});
      run.process.push({seq:5,text:'主线进度'},{seq:6,text:'子进展',agent_id:'one'});
      paintRun(run);paintRun(run);
    });
    assert.equal(await dock.locator('.process-thought[open]').count(),1);
    assert.equal(await dock.locator('.tool-details[open]').count(),1);
    assert.equal(await dock.getByText('子进展',{exact:true}).isVisible(),true);
    assert.equal(await root.locator('.message-work-body .tool-details .tool-entry').count(),1);
    assert.equal(await root.locator('.message-work-latest').textContent(),'主线进度');
    assert.doesNotMatch(await root.locator('.message-resources').innerText(),/child-only/);
    await dock.locator('select').selectOption({index:1});
    await dock.getByText('旧记录',{exact:true}).waitFor();
    assert.match(await dock.locator('.agent-metrics').innerText(),/1 次调用失败/);
    await dock.locator('select').selectOption({index:0});
    assert.equal(await dock.locator('.process-thought[open],.tool-details[open]').count(),2);
    await page.keyboard.press('Escape');
    assert.equal(await dock.isVisible(),false);
    assert(await row.evaluate(node=>document.activeElement===node));
    await page.evaluate(()=>{
      const run=window.fixtureRun;
      Object.assign(state.chat.messages[0],{status:'complete',content:'交付',tools:run.tools,process:run.process});
      renderMessages();
    });
    assert.equal(await root.locator('.message-work[open]').count(),0);
    assert.equal(await root.locator('.message-content').textContent(),'交付');
    await page.evaluate(()=>{
      const m=state.chat.messages[0];state.chat.messages=[];renderMessages();
      m.tools.push(...Array.from({length:1200},(_,i)=>({name:'cc·Read',status:'complete',agent_id:'two',call_id:'file'+i})));
      m.process.push({seq:7,text:'子代理 '+('低'.repeat(120))+'\n\n长标题'});
      m.process.push(...Array.from({length:407},(_,i)=>({seq:i+10,text:'',kind:'thought',elapsed_ms:2300})));
      m.process.push({seq:500,text:'子代理 幽灵组\n\n  ',kind:'thought',elapsed_ms:1500});
      state.chat.messages=[m];renderMessages();
    });
    assert.equal(await root.locator('.agent-groups[open],.agent-groups .tool-entry').count(),0);
    assert.equal(await panel.locator('.agent-total').textContent(),'3');
    assert.equal(await root.locator('.process-segment').count(),1);
    await heading.click();
    assert.match(await panel.locator('.agent-row').nth(1).getAttribute('aria-label'),/1202 次调用/);
    for(const width of [720,390,320]){
      await page.setViewportSize({width,height:640});
      for(const selector of ['#sendMessage','.agent-groups','.message-work-summary','#teamModeButton']){
        const box=await page.locator(selector).boundingBox();
        assert(box&&box.x>=-1&&box.x+box.width<=width+1,width+' '+selector+' '+JSON.stringify(box));
      }
    }
    await panel.locator('.agent-row').last().click();
    assert.equal(await dock.evaluate(d=>d.scrollWidth<=d.clientWidth),true);
    assert(await dock.getByText('长标题',{exact:true}).isVisible());
    await page.evaluate(()=>{state.chat.messages=[];renderMessages();});
    assert.equal(await dock.isVisible(),false);

    // Distinguish the subject of an activity from its author. A completed
    // Codex receipt alone does not mean that the agent completed its assignment.
    await page.setViewportSize({width:1440,height:900});
    await page.evaluate(()=>{
      state.chat.title='桌面端更新验证';
      $('chatTitle').textContent=state.chat.title;
      const now=new Date().toISOString();
      state.chat.messages=[
        {id:'request',role:'user',content:'检查升级重启、历史消息和窄窗口布局，汇总验证结果。',created_at:now,status:'complete'},
        {role:'assistant',id:'group',content:'',status:'pending',model:'GPT-6.3 Astra',created_at:now}
      ];
      renderMessages();
      const run=window.fixtureRun;run.process=[{seq:1,text:'正在并行验证三个场景，主会话会保留你的草稿。'}];run.tools=[];
      const activity=(id,label,activity,call_id)=>({name:'codex_subAgentActivity',call_id,status:'complete',
        target_agent_id:id,target_agent_label:label,arguments:{activity,agent:label}});
      for(const [id,label] of [['1','重启接管'],['2','历史消息'],['3','布局检查']]){
        run.tools.push(activity(id,'/root/'+label,'started','s'+id));
      }
      run.tools.push({name:'codex_commandExecution',call_id:'t1',agent_id:'1',status:'running',arguments:{description:'验证重启时的任务接续'}},
        {name:'read_file',call_id:'t2',agent_id:'2',status:'complete',arguments:{path:'static/app.js'}},
        activity('2','/root/历史消息','completed','c2'),
        {...activity('2','/root/历史消息','interacted','i2'),agent_id:'1',agent_label:'/root/重启接管'},
        {name:'ask_user',call_id:'t3',agent_id:'3',status:'waiting',arguments:{question:'是否同时检查深色主题？'}});
      run.process.push({seq:2,text:'已保留有正文的思考摘要，空计时行已隐藏。',agent_id:'2'},
        {seq:3,text:'已启动隔离服务，正在核对重启前后的会话。',agent_id:'1'},
        {seq:4,text:'草稿与两条补充都已保留。',agent_id:'1'},
        {seq:5,text:'',kind:'thought',elapsed_ms:2300,agent_id:'1'});
      run.waiting={call_id:'t3',question:'是否同时检查深色主题？',options:['检查两种主题','只检查当前主题'],agent:'子代理 布局检查'};
      state.runs.set(state.chat.id,run);run.status='running';paintRun(run);updateComposer();
    });
    assert.deepEqual(await panel.locator('.agent-status').allTextContents(),['进行中','已完成','等你处理']);
    await capture('overview');
    await row.click();
    assert.equal(await dock.locator('.process-segment').count(),2);
    assert.equal(await dock.locator('.tool-entry').count(),1);
    assert.equal(await dock.locator('.agent-events summary').first().textContent(),'协作记录 · 2');
    assert(await dock.locator('.process-segment').evaluateAll(nodes=>nodes.every(n=>n.offsetHeight<90)),'short agent updates should not reserve empty space');
    await dock.locator('.tool-details>summary').click();
    await capture('inspector');
    await page.evaluate(()=>{themeState.background='#23252a';paintTheme();});
    await capture('dark-inspector');
    await page.evaluate(()=>{themeState.background='#ffffff';paintTheme();});
    await page.setViewportSize({width:390,height:800});
    await capture('narrow-inspector');
    await dock.locator('select').selectOption({index:2});
    await dock.locator('#agentReturn').click();
    assert(await root.locator('.ask-card button').first().evaluate(n=>document.activeElement===n));
    await capture('narrow-overview');
    await page.evaluate(()=>{
      const r=window.fixtureRun;
      r.tools.push({name:'codex_subAgentActivity',call_id:'x',status:'complete',target_agent_id:'1',arguments:{activity:'interrupted',agent:'/root/重启接管'}});
      for(let i=4;i<=8;i++)r.tools.push({name:'cc·Agent',call_id:'cc-'+i,status:'running',target_agent_label:'分工'+i});
      paintRun(r);
    });
    assert.equal(await panel.locator('.agent-row:visible').count(),4);
    assert(await panel.locator('.agent-row[data-state=waiting]').isVisible());
    await panel.locator('.agent-more').click();
    assert.equal(await row.locator('.agent-status').textContent(),'已中断');
    assert.equal(await panel.locator('.agent-row:visible').count(),8);
    await panel.locator('.agent-row').nth(1).click();
    await page.evaluate(()=>{
      const r=window.fixtureRun;
      r.tools.push(...Array.from({length:22},(_,i)=>({call_id:'main-'+i,name:'read_file',status:'complete',arguments:{path:'p'+i}})));
      paintRun(r);
    });
    await dock.locator('#closeAgentInspector').click();
    const mainTools=root.locator('.message-work-body .tool-details');
    assert.equal(await mainTools.evaluate(t=>t.open),false);
    await mainTools.locator(':scope>summary').click();
    await page.waitForFunction(()=>document.querySelector('.message-work-body .tool-details')._userToggled);
    await page.evaluate(()=>paintRun(window.fixtureRun));
    assert.equal(await mainTools.evaluate(t=>t.open),true);
    await panel.locator('.agent-row').nth(1).click();
    await page.evaluate(()=>{state.chat.messages=[];renderMessages();});
    assert.equal(await dock.isVisible(),false);
    assert.deepEqual(errors,[]);
    console.log('agent groups OK: live, nested, history, keyboard, ask, 1200 calls and 320px');
  }finally{
    if(browser)await browser.close();
    child.stdin.end('stop\n');
    if(child.exitCode===null)await once(child,'exit',{signal:AbortSignal.timeout(15000)});
  }
}
main().catch(e=>{console.error(e);process.exitCode=1;});
