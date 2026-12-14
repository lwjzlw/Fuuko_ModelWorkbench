// Isolated real HTTP/UI reload: failed body separation + persisted phase timing.
const env=require('./browser_env.cjs');const {chromium}=env.loadPlaywright();
const fs=require('fs'),path=require('path'),cp=require('child_process'),http=require('http'),assert=require('assert');
const root=path.resolve(__dirname,'..'),output=env.outputDir('reliability');
const data=path.join(output,'ui-data-'+Date.now());fs.mkdirSync(data,{recursive:true});
const wait=ms=>new Promise(r=>setTimeout(r,ms));let child,browser,models,session;
const receipt={mode:'isolated_fake_worker',checks:[],errors:[],passed:false};
(async()=>{
  const catalog=[{id:'gpt-6.2-astra',family:'Claude',tier:'flagship',capabilities:['text','tools'],verified:true}];
  models=http.createServer((req,res)=>{res.setHeader('Content-Type','application/json');res.end(JSON.stringify({data:catalog}));});
  await new Promise(r=>models.listen(0,'127.0.0.1',r));
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'fixture',label:'离线测试',vendor:'Synthetic',base_url:'http://127.0.0.1:'+models.address().port+'/v1',protocol:'chat_completions',model:catalog[0].id,auth:{mode:'none'},models:catalog}]}));
  fs.writeFileSync(path.join(data,'settings.json'),JSON.stringify({default_provider:'fixture',default_model:catalog[0].id}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false,idle_seconds:90,daily_calls:12}));
  child=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--worker',path.join(__dirname,'test_incremental_server.py'),'--idle-seconds','0'],{windowsHide:true,env:{...process.env,PYTHONIOENCODING:'utf-8',WORKBENCH_SYNTHETIC_WORKER_TEST:'1',MWB_UI_PHASE_PAUSE:'1'},stdio:['ignore','ignore','pipe']});
  let stderr='';child.stderr.on('data',b=>stderr+=b.toString());
  for(let i=0;i<80;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await wait(100);}if(!session)throw Error('fixture not ready: '+stderr);
  browser=await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true});
  const page=await browser.newPage({viewport:{width:1280,height:900}});page.on('pageerror',e=>receipt.errors.push(e.message));
  await page.goto('http://127.0.0.1:'+session.port+'/#token='+session.token);
  await page.locator('.project-tree-select').filter({hasText:'日常对话'}).waitFor();
  await page.locator('#promptInput').fill('PROCESS_THEN_ERROR');await page.locator('#sendMessage').click();
  await page.locator('.process-segment').first().waitFor();
  assert.equal(await page.locator('.message.assistant .message-content').last().textContent(),'');
  receipt.checks.push('live process segments do not duplicate the answer body');
  await page.waitForFunction(()=>document.querySelector('#stopRun').hidden&&document.querySelector('#messageList').textContent.includes('HTTP 400：合成错误。'),{timeout:15000});
  assert.equal(await page.locator('.message.assistant .message-content').last().textContent(),'HTTP 400：合成错误。');
  // Finished replies fold their work section (since 2026-12-11); open it the way a user would.
  await page.locator('.message-work').last().evaluate(x=>{if(!x.open)x.querySelector('.message-work-summary').click();});
  // Inside the work section the process list is already expanded; its own summary is hidden.
  assert.equal(await page.locator('.process-details').last().evaluate(x=>x.open),true);
  assert.equal(await page.locator('.process-segment').count(),2);
  await page.locator('.message-activity summary').click();
  assert((await page.locator('.message-activity').textContent()).includes('等你答复 2.5 秒'));
  receipt.checks.push('error answer is separate from exactly two persisted process segments','phase timing rendered separately');
  await page.screenshot({path:path.join(output,'ui-failed-process-timing.png'),animations:'disabled'});
  await page.reload();await page.waitForFunction(()=>document.querySelector('#messageList').textContent.includes('HTTP 400：合成错误。'));
  assert.equal(await page.locator('.message.assistant .message-content').last().textContent(),'HTTP 400：合成错误。');
  assert((await page.locator('.message-activity').textContent()).includes('等你答复 2.5 秒'));
  receipt.checks.push('reload preserves answer/process separation and timing');
  await page.setViewportSize({width:430,height:860});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  receipt.checks.push('narrow layout has no horizontal overflow');
  assert.deepEqual(receipt.errors,[]);receipt.passed=true;
})().catch(e=>{receipt.errors.push(e.stack);process.exitCode=1;}).finally(async()=>{
  if(browser)await browser.close();
  if(session){try{await fetch('http://127.0.0.1:'+session.port+'/api/shutdown',{method:'POST',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:'{}'});}catch{}}
  if(child){await wait(500);if(child.exitCode===null)child.kill();}
  if(models)models.close();
  fs.writeFileSync(path.join(output,'ui-verification.json'),JSON.stringify(receipt,null,2));console.log(JSON.stringify(receipt));
});
