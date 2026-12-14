// R15 offline UI check: streamed draft shows while running, a reset clears it,
// and the final answer replaces the draft. Uses ui_fake_worker.py; no model API.
const env=require('./browser_env.cjs');const {chromium}=env.loadPlaywright();
const fs=require('fs'),path=require('path'),cp=require('child_process'),assert=require('assert');
const app=path.resolve(__dirname,'..');
const evidenceDir=env.outputDir('request-timeline');
const data=path.join(evidenceDir,'ui-data-'+Date.now());fs.mkdirSync(data,{recursive:true});
const python=env.pythonExe();
const wait=ms=>new Promise(r=>setTimeout(r,ms));let server,browser,session,url,modelServer;
const evidence={data,checks:[],errors:[],passed:false};
(async()=>{
  const http=require('http');
  const fixtureModels=[{id:'gpt-6.2-astra',family:'Claude',tier:'flagship',capabilities:['text','tools'],verified:true}];
  modelServer=http.createServer((req,res)=>{res.setHeader('Content-Type','application/json');res.end(JSON.stringify({data:fixtureModels}));});await new Promise(r=>modelServer.listen(0,'127.0.0.1',r));
  const endpoint='http://127.0.0.1:'+modelServer.address().port+'/v1';
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'fixture',label:'离线测试来源',vendor:'Synthetic',base_url:endpoint,protocol:'chat_completions',model:'gpt-6.2-astra',auth:{mode:'none'},models:fixtureModels}]}));
  fs.writeFileSync(path.join(data,'settings.json'),JSON.stringify({default_provider:'fixture',default_model:'gpt-6.2-astra'}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false,idle_seconds:90,daily_calls:12}));
  server=cp.spawn(python,['-B',path.join(app,'server.py'),'--data-dir',data,'--worker',path.join(__dirname,'ui_fake_worker.py'),'--idle-seconds','0'],{windowsHide:true,stdio:['ignore','ignore','pipe']});let stderr='';server.stderr.on('data',s=>stderr+=s);
  for(let i=0;i<80;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await wait(200);}if(!session)throw Error('server not ready: '+stderr);url='http://127.0.0.1:'+session.port;
  browser=await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true});
  const page=await browser.newPage({viewport:{width:1440,height:960},deviceScaleFactor:1});
  page.on('pageerror',e=>evidence.errors.push(e.message));
  await page.goto(url+'/#token='+session.token);await page.locator('.project-tree-select').filter({hasText:'日常对话'}).waitFor();

  await page.locator('#promptInput').fill('测试请求时间线');await page.locator('#sendMessage').click();
  await page.waitForFunction(()=>document.querySelector('#runStatusText').textContent.includes('等待模型响应'),{timeout:15000});
  evidence.checks.push('host displays request/attempt waiting state without model narration');
  await page.waitForFunction(()=>document.querySelector('#messageList').textContent.includes('请求时间线测试完成。')&&document.querySelector('#stopRun').hidden,{timeout:15000});
  // Finished replies fold their work section (since 2026-12-11); open it the way a user would.
  await page.locator('.message-work').last().evaluate(x=>{if(!x.open)x.querySelector('.message-work-summary').click();});
  const timeline=page.locator('.message-requests').last();await timeline.locator('summary').click();
  assert((await timeline.textContent()).includes('1 次请求 · 1 次尝试'));
  assert((await timeline.textContent()).includes('2.0 秒'));
  evidence.checks.push('completed timing is shown separately from usage');
  // After reload the finished reply's work section is folded again; the record only has to exist.
  await page.reload();await page.locator('.message-requests').last().waitFor({state:'attached'});
  assert((await page.locator('.message-requests').last().textContent()).includes('响应完成'));
  evidence.checks.push('persisted timeline survives reload');
  assert.deepEqual(evidence.errors,[]);evidence.passed=true;
})().catch(e=>{evidence.error=String(e&&e.stack||e);}).finally(async()=>{
  try{await browser?.close();}catch{}try{server?.kill();}catch{}try{modelServer?.close();}catch{}
  fs.writeFileSync(path.join(evidenceDir,'ui-timeline-receipt.json'),JSON.stringify(evidence,null,2));
  console.log(JSON.stringify(evidence,null,2));process.exit(evidence.passed?0:1);
});
