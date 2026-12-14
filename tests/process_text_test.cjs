// Offline UI check for public process segments: live folded view, history restore,
// reload persistence. Uses ui_fake_worker.py; no model API, no production data.
const env=require('./browser_env.cjs');const {chromium}=env.loadPlaywright();
const fs=require('fs'),path=require('path'),cp=require('child_process'),assert=require('assert');
const app=path.resolve(__dirname,'..');
const evidenceDir=env.outputDir('process-text');
const data=path.join(evidenceDir,'ui-data-'+Date.now());fs.mkdirSync(data,{recursive:true});
const python=env.pythonExe();
const wait=ms=>new Promise(r=>setTimeout(r,ms));let server,browser,session,url,modelServer;
const evidence={data,checks:[],errors:[],passed:false};
(async()=>{
  const http=require('http');
  const fixtureModels=[{id:'gpt-6.2-astra',family:'GPT',tier:'flagship',capabilities:['text','tools'],verified:true}];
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

  await page.locator('#promptInput').fill('测试过程');await page.locator('#sendMessage').click();
  // Live: the activity opens by itself while the reply runs and lists saved segments in order.
  await page.waitForFunction(()=>{const w=document.querySelector('.message-work');return Boolean(w&&w.dataset.state!=='complete'&&w.open);},{timeout:15000});
  evidence.checks.push('live activity opens automatically while running');
  await page.locator('.process-details').waitFor({state:'attached'});
  await page.waitForFunction(()=>document.querySelectorAll('.process-segment').length===2,{timeout:15000});
  evidence.checks.push('live process box lists both segments in order');
  assert.equal(await page.locator('.process-details').first().evaluate(n=>n.open),true);
  assert((await page.locator('.process-count').first().textContent()).includes('2 段'));
  const liveTexts=await page.locator('.process-segment .process-text').allTextContents();
  assert(liveTexts[0].includes('进度说明甲')&&liveTexts[1].includes('进度说明乙'));
  await page.screenshot({path:path.join(evidenceDir,'ui-process-live.png'),animations:'disabled'});

  // Completion: final answer is the body; the box remains, restored from saved history.
  await page.waitForFunction(()=>document.querySelector('#messageList').textContent.includes('过程段测试最终答复。')&&document.querySelector('#stopRun').hidden,{timeout:15000});
  await page.waitForFunction(()=>document.querySelector('.message-work')?.dataset.state==='complete',{timeout:15000});
  evidence.checks.push('completion restores saved history and folds the automatically opened activity');
  assert((await page.locator('.process-count').first().textContent()).includes('2 段'));
  assert.equal(await page.locator('.process-unsaved').count(),0);
  assert.equal(await page.locator('.message-content').last().textContent(),'过程段测试最终答复。');
  assert.equal(await page.locator('.message-work').first().evaluate(n=>n.open),false);
  const historyTexts=await page.locator('.process-segment .process-text').allTextContents();
  assert(historyTexts[0].includes('进度说明甲')&&historyTexts[1].includes('进度说明乙'));
  await page.screenshot({path:path.join(evidenceDir,'ui-process-history.png'),animations:'disabled'});

  // Reload: same records read back from the local store, no duplication.
  await page.reload();await page.waitForFunction(()=>document.querySelector('#messageList').textContent.includes('过程段测试最终答复。'),{timeout:15000});
  assert.equal(await page.locator('.message-work').first().evaluate(n=>n.open),false);
  await page.locator('.message-work-summary').first().click();
  assert.equal(await page.locator('.process-segment').count(),2);
  assert((await page.locator('.process-count').first().textContent()).includes('2 段'));
  evidence.checks.push('reload restores exactly two saved segments, no duplication');
  await page.setViewportSize({width:430,height:860});
  await page.screenshot({path:path.join(evidenceDir,'ui-process-narrow.png'),animations:'disabled'});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  evidence.checks.push('narrow layout has no horizontal overflow');

  assert.deepEqual(evidence.errors,[]);evidence.passed=true;
})().catch(e=>{evidence.error=String(e&&e.stack||e);}).finally(async()=>{
  try{await browser?.close();}catch{}try{server?.kill();}catch{}try{modelServer?.close();}catch{}
  fs.writeFileSync(path.join(evidenceDir,'ui-receipt.json'),JSON.stringify(evidence,null,2));
  console.log(JSON.stringify(evidence,null,2));process.exit(evidence.passed?0:1);
});
