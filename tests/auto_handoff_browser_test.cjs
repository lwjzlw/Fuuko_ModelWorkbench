// Real UI + isolated HTTP settings persistence. Automatic jobs below are fixture
// responses so this test checks cancellation routing without making model calls.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),path=require('path'),cp=require('child_process'),assert=require('assert'),http=require('http');
const root=path.resolve(__dirname,'..'),out=env.outputDir('auto-handoff-'+Date.now()),data=path.join(out,'data');
fs.mkdirSync(data,{recursive:true});
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
let server,browser,modelServer,session,url,modelCalls=0;
const evidence={checks:[],errors:[],passed:false};
async function api(route,body){const response=await fetch(url+route,{method:body?'POST':'GET',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});const value=await response.json();if(!response.ok)throw Error(value.error);return value;}
(async()=>{
  modelServer=http.createServer((request,response)=>{if(request.method==='POST')modelCalls++;response.setHeader('Content-Type','application/json');response.end(JSON.stringify({data:[{id:'gpt-fixture'}]}));});
  await new Promise(resolve=>modelServer.listen(0,'127.0.0.1',resolve));
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'fixture',label:'合成来源',vendor:'Synthetic',base_url:'http://127.0.0.1:'+modelServer.address().port+'/v1',protocol:'chat_completions',model:'gpt-fixture',auth:{mode:'none'},models:[{id:'gpt-fixture',capabilities:['text','tools']}]}]}));
  fs.writeFileSync(path.join(data,'settings.json'),JSON.stringify({default_provider:'fixture',default_model:'gpt-fixture'}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false,idle_seconds:90,daily_calls:12}));
  const seed=cp.spawnSync(env.pythonExe(),['-X','utf8','-B',path.join(__dirname,'handoff_ui_fixture.py'),data],{cwd:root,encoding:'utf8',windowsHide:true});
  assert.equal(seed.status,0,seed.stderr);const ids=JSON.parse(seed.stdout);
  server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--no-background-memory','--idle-seconds','0'],{cwd:root,windowsHide:true,stdio:'ignore'});
  for(let i=0;i<120&&!fs.existsSync(path.join(data,'session.json'));i++)await sleep(100);
  session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));url='http://127.0.0.1:'+session.port;
  browser=await chromium.launch({channel:'msedge',headless:true});const page=await browser.newPage({viewport:{width:1200,height:900}});
  page.on('pageerror',error=>evidence.errors.push(error.message));
  await page.goto(url+'/#token='+session.token);await page.waitForFunction(()=>state.connected);
  async function openPanel(){await page.evaluate(async id=>await loadChat(id),ids.chat_id);await env.menuClick(page,'#openHandoff');await page.waitForFunction(()=>!document.getElementById('autoHandoffEnabled').disabled);}
  await openPanel();assert(await page.locator('#autoHandoffEnabled').isChecked());assert((await page.locator('#autoHandoffHint').textContent()).includes('85%'));
  const scopeHint=await page.locator('#autoHandoffHint').textContent();
  assert(scopeHint.includes('仅适用于原生 API 对话'));assert(scopeHint.includes('CLI 来源由其自身的上下文机制管理'));assert(!scopeHint.includes('适用于所有对话'));
  evidence.checks.push('automatic handoff defaults on, displays threshold and accurately limits scope to native API');
  await page.locator('#autoHandoffEnabled').uncheck();await page.waitForFunction(()=>!document.getElementById('autoHandoffEnabled').disabled);
  const query='/api/handoff?'+new URLSearchParams({chat_id:ids.chat_id,provider:'fixture',model:'gpt-fixture'});
  assert.equal((await api(query)).settings.auto_enabled,false);
  await page.reload();await page.waitForFunction(()=>state.connected);await openPanel();assert.equal(await page.locator('#autoHandoffEnabled').isChecked(),false);
  evidence.checks.push('global setting writes through the real HTTP API and survives page reload');
  await page.route('**/api/handoff/settings',route=>route.fulfill({status:500,contentType:'application/json',body:JSON.stringify({error:'合成保存失败'})}));
  // The synthetic error may revert the checkbox before Playwright's check()
  // performs its post-click assertion. Verify the request and intended rollback.
  const failedWrite=page.waitForResponse(r=>r.url().endsWith('/api/handoff/settings')&&r.request().method()==='POST');
  await page.locator('#autoHandoffEnabled').click();
  const rejected=await failedWrite;assert.equal(rejected.request().postDataJSON().auto_enabled,true);assert.equal(rejected.status(),500);
  await page.waitForFunction(()=>!document.getElementById('autoHandoffEnabled').disabled&&document.getElementById('handoffError').textContent.includes('合成保存失败'));
  assert.equal(await page.locator('#autoHandoffEnabled').isChecked(),false);assert((await page.locator('#handoffError').textContent()).includes('合成保存失败'));
  await page.unroute('**/api/handoff/settings');
  await page.locator('#autoHandoffEnabled').check();await page.waitForFunction(()=>!document.getElementById('autoHandoffEnabled').disabled);
  assert.equal((await api(query)).settings.auto_enabled,true);
  evidence.checks.push('failed setting writes visibly revert; a later successful write remains usable');

  let jobs=[],calls=[];
  await page.route('**/api/handoff?*',route=>route.fulfill({contentType:'application/json',body:JSON.stringify({settings:{auto_enabled:true,threshold_ratio:.85},items:[],jobs})}));
  await page.route('**/api/cancel',async route=>{calls.push({path:'/api/cancel',body:route.request().postDataJSON()});jobs=jobs.map(job=>({...job,status:'cancelled'}));await route.fulfill({contentType:'application/json',body:JSON.stringify({status:'cancelling'})});});
  await page.route('**/api/handoff/cancel',async route=>{calls.push({path:'/api/handoff/cancel',body:route.request().postDataJSON()});jobs=jobs.map(job=>({...job,status:'cancelled'}));await route.fulfill({contentType:'application/json',body:JSON.stringify({job:jobs[0]})});});
  const automatic={id:'automatic-job',status:'running',trigger:'automatic',owner_run_id:'owned-run',usage_state:'unknown'};
  jobs=[automatic];await page.locator('#refreshHandoff').click();await page.getByRole('button',{name:'停止本次任务',exact:true}).click();
  await page.waitForFunction(()=>document.getElementById('handoffJobs').textContent.includes('已停止'));
  assert.deepEqual(calls,[{path:'/api/cancel',body:{run_id:'owned-run'}}]);
  evidence.checks.push('automatic handoff Stop cancels its entire owning run using only the trusted run id');
  jobs=[{...automatic,id:'manual-job',trigger:'manual',owner_run_id:''}];await page.locator('#refreshHandoff').click();await page.getByRole('button',{name:'停止',exact:true}).click();
  await page.waitForFunction(()=>document.getElementById('handoffJobs').textContent.includes('已停止'));
  assert.deepEqual(calls.at(-1),{path:'/api/handoff/cancel',body:{chat_id:ids.chat_id,provider:'fixture',model:'gpt-fixture',id:'manual-job'}});
  evidence.checks.push('manual handoff Stop retains its source-bound cancellation endpoint');
  jobs=[{...automatic,owner_run_id:''}];await page.locator('#refreshHandoff').click();await page.getByRole('button',{name:'停止本次任务',exact:true}).click();
  assert((await page.locator('#handoffError').textContent()).includes('缺少所属任务'));assert.equal(calls.length,2);
  evidence.checks.push('missing automatic owner never falls back to cancelling only the summary');
  jobs=[{...automatic,status:'failed',error:'整理未完成，继续使用原历史。'}];await page.locator('#refreshHandoff').click();await page.waitForFunction(()=>document.getElementById('handoffJobs').textContent.includes('整理未完成'));
  await page.setViewportSize({width:430,height:850});await page.screenshot({path:path.join(out,'auto-handoff-narrow.png'),animations:'disabled'});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1),false);
  evidence.checks.push('automatic failure status is visible; 430px layout has no overflow');
  await page.locator('#handoffDialog [data-close-dialog]').click();
  let runEvents=[];
  await page.route('**/api/run?*',async route=>{const events=runEvents;runEvents=[];await route.fulfill({contentType:'application/json',body:JSON.stringify({status:'running',events,next:10})});});
  await page.evaluate(()=>{
    state.chat.messages.push({id:'status-pending',role:'assistant',provider:state.provider,model:state.model,status:'pending',content:'',created_at:new Date().toISOString()});
    updateView();window.autoHandoffFixtureRun={id:'status-owned-run',chatId:state.chat.id,after:0,status:'running',output:'',draft:'',process:[],tools:[],statusText:'正在准备回应…',errors:0};
    state.runs.set(state.chat.id,window.autoHandoffFixtureRun);updateComposer();
  });
  const statusTexts=['上下文接近上限，正在整理已完成事项和下一步，随后继续。','已完成自动接续，继续执行。','语义接续未完成，沿用已保存的工具检查点继续。'];
  for(const [index,text] of statusTexts.entries()){
    runEvents=[{type:'request',event:{seq:index+1,stage:'complete',step:1,request_seq:1,attempt:1,timestamp:new Date().toISOString()}},{type:'status',text}];
    await page.evaluate(async()=>await pollRun(window.autoHandoffFixtureRun));
    assert.equal(await page.locator('#runStatusText').textContent(),text);assert.equal(await page.locator('#stopRun').isVisible(),true);
  }
  await page.locator('#stopRun').click();assert.deepEqual(calls.at(-1),{path:'/api/cancel',body:{run_id:'status-owned-run'}});
  await page.evaluate(()=>{state.runs.delete(state.chat.id);delete window.autoHandoffFixtureRun;updateComposer();});
  evidence.checks.push('fixture run events show automatic start, continue and fallback in the real browser; main Stop remains bound to the run');
  assert.deepEqual(evidence.errors,[]);assert.equal(modelCalls,0);evidence.passed=true;
})().catch(error=>{evidence.errors.push(String(error.stack||error));process.exitCode=1;}).finally(async()=>{
  evidence.model_calls=modelCalls;fs.writeFileSync(path.join(out,'receipt.json'),JSON.stringify(evidence,null,2));console.log(JSON.stringify(evidence));
  if(browser)await browser.close();if(session)try{await api('/api/shutdown',{});}catch{}
  if(server&&server.exitCode===null){await sleep(500);if(server.exitCode===null)server.kill();}
  if(modelServer)await new Promise(resolve=>modelServer.close(resolve));
});
