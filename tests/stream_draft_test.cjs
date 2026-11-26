// R15 offline UI check: streamed draft shows while running, a reset clears it,
// and the final answer replaces the draft. Uses ui_fake_worker.py; no model API.
const env=require('./browser_env.cjs');const {chromium}=env.loadPlaywright();
const fs=require('fs'),path=require('path'),cp=require('child_process'),assert=require('assert');
const app=path.resolve(__dirname,'..');
const evidenceDir=env.outputDir('stream-draft');
const data=path.join(evidenceDir,'ui-data-'+Date.now());fs.mkdirSync(data,{recursive:true});
const python=env.pythonExe();
const wait=ms=>new Promise(r=>setTimeout(r,ms));let server,browser,session,url,modelServer;
const evidence={data,checks:[],errors:[],passed:false};
(async()=>{
  const http=require('http');
  const fixtureModels=[{id:'claude-fixture-strong',family:'Claude',tier:'flagship',capabilities:['text','tools'],verified:true}];
  modelServer=http.createServer((req,res)=>{res.setHeader('Content-Type','application/json');res.end(JSON.stringify({data:fixtureModels}));});await new Promise(r=>modelServer.listen(0,'127.0.0.1',r));
  const endpoint='http://127.0.0.1:'+modelServer.address().port+'/v1';
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'fixture',label:'离线测试来源',vendor:'Synthetic',base_url:endpoint,protocol:'chat_completions',model:'claude-fixture-strong',auth:{mode:'none'},models:fixtureModels}]}));
  fs.writeFileSync(path.join(data,'settings.json'),JSON.stringify({default_provider:'fixture',default_model:'claude-fixture-strong'}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false,idle_seconds:90,daily_calls:12}));
  server=cp.spawn(python,['-B',path.join(app,'server.py'),'--data-dir',data,'--worker',path.join(__dirname,'ui_fake_worker.py'),'--idle-seconds','0'],{windowsHide:true,stdio:['ignore','ignore','pipe']});let stderr='';server.stderr.on('data',s=>stderr+=s);
  for(let i=0;i<80;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await wait(200);}if(!session)throw Error('server not ready: '+stderr);url='http://127.0.0.1:'+session.port;
  browser=await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true});
  const page=await browser.newPage({viewport:{width:1440,height:960},deviceScaleFactor:1});
  page.on('pageerror',e=>evidence.errors.push(e.message));
  await page.goto(url+'/#token='+session.token);await page.locator('.project-tree-select').filter({hasText:'日常对话'}).waitFor();

  await page.locator('#promptInput').fill('测试流式');await page.locator('#sendMessage').click();
  await page.waitForFunction(()=>document.querySelector('#messageList').textContent.includes('流式草稿第一段，第二段'),{timeout:15000});
  assert.equal(await page.evaluate(()=>document.querySelector('#messageList').textContent.includes('丢弃的草稿')),false);
  evidence.checks.push('draft streams while running and the reset cleared the discarded attempt');
  await page.waitForFunction(()=>document.querySelector('#messageList').textContent.includes('流式测试最终答复。')&&document.querySelector('#stopRun').hidden,{timeout:15000});
  assert.equal(await page.locator('.message-content').last().textContent(),'流式测试最终答复。');
  evidence.checks.push('final answer replaces the draft');
  await page.reload();await page.waitForFunction(()=>document.querySelector('#messageList').textContent.includes('流式测试最终答复。'),{timeout:15000});
  assert.equal(await page.evaluate(()=>document.querySelector('#messageList').textContent.includes('流式草稿')),false);
  evidence.checks.push('draft is not saved to history');
  assert.deepEqual(evidence.errors,[]);evidence.passed=true;
})().catch(e=>{evidence.error=String(e&&e.stack||e);}).finally(async()=>{
  try{await browser?.close();}catch{}try{server?.kill();}catch{}try{modelServer?.close();}catch{}
  fs.writeFileSync(path.join(evidenceDir,'ui-stream-receipt.json'),JSON.stringify(evidence,null,2));
  console.log(JSON.stringify(evidence,null,2));process.exit(evidence.passed?0:1);
});
