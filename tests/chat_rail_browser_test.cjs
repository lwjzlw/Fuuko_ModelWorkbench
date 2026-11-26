// Offline UI check for the conversation rail: one tick per user turn, click jumps
// to that turn, the turn in view is highlighted. Uses ui_fake_worker.py; no model API.
const env=require('./browser_env.cjs');const {chromium}=env.loadPlaywright();
const fs=require('fs'),path=require('path'),cp=require('child_process'),assert=require('assert'),http=require('http');
const app=path.resolve(__dirname,'..');
const evidenceDir=env.outputDir('chat-rail');
const data=path.join(evidenceDir,'ui-data-'+Date.now());fs.mkdirSync(data,{recursive:true});
const python=env.pythonExe();
const wait=ms=>new Promise(r=>setTimeout(r,ms));let server,browser,session,url,modelServer;
const evidence={data,checks:[],errors:[],passed:false};
(async()=>{
  const fixtureModels=[{id:'claude-fixture-strong',family:'Claude',tier:'flagship',capabilities:['text','tools'],verified:true}];
  modelServer=http.createServer((req,res)=>{res.setHeader('Content-Type','application/json');res.end(JSON.stringify({data:fixtureModels}));});await new Promise(r=>modelServer.listen(0,'127.0.0.1',r));
  const endpoint='http://127.0.0.1:'+modelServer.address().port+'/v1';
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'fixture',label:'离线测试来源',vendor:'Synthetic',base_url:endpoint,protocol:'chat_completions',model:'claude-fixture-strong',auth:{mode:'none'},models:fixtureModels}]}));
  fs.writeFileSync(path.join(data,'settings.json'),JSON.stringify({default_provider:'fixture',default_model:'claude-fixture-strong'}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false,idle_seconds:90,daily_calls:12}));
  server=cp.spawn(python,['-B',path.join(app,'server.py'),'--data-dir',data,'--worker',path.join(__dirname,'ui_fake_worker.py'),'--idle-seconds','0'],{windowsHide:true,stdio:['ignore','ignore','pipe']});let stderr='';server.stderr.on('data',s=>stderr+=s);
  for(let i=0;i<80;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await wait(200);}if(!session)throw Error('server not ready: '+stderr);url='http://127.0.0.1:'+session.port;
  browser=await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true});
  const page=await browser.newPage({viewport:{width:1280,height:760},deviceScaleFactor:1});
  page.on('pageerror',e=>evidence.errors.push(e.message));
  await page.goto(url+'/#token='+session.token);await page.locator('.project-tree-select').filter({hasText:'日常对话'}).waitFor();

  const filler='这一段用来把页面撑长。'.repeat(60);
  for(let i=1;i<=4;i++){
    await page.locator('#promptInput').fill('第'+i+'轮问题 '+filler);await page.locator('#sendMessage').click();
    await page.waitForFunction(n=>document.querySelectorAll('#messageList .message.user').length===n&&document.querySelector('#stopRun').hidden&&!state.runs.size,i,{timeout:20000});
    if(i===1){assert.equal(await page.locator('#chatRail').isHidden(),true);evidence.checks.push('rail hidden with a single turn');}
  }
  const ticks=page.locator('#chatRail .rail-tick');
  assert.equal(await ticks.count(),4);evidence.checks.push('one tick per user turn');
  assert((await ticks.nth(1).getAttribute('aria-label')).includes('第 2 轮：第2轮问题'));evidence.checks.push('tick label previews the user message');

  const settle=async()=>{let last=null;for(let i=0;i<40;i++){const v=await page.evaluate(()=>document.querySelector('#messagesScroll').scrollTop);if(v===last)return;last=v;await wait(100);}};
  await ticks.nth(0).click();await settle();
  const topOf=async n=>page.evaluate(n=>{const node=document.querySelectorAll('#messageList .message.user')[n],area=document.querySelector('#messagesScroll');return node.getBoundingClientRect().top-area.getBoundingClientRect().top;},n);
  assert(Math.abs(await topOf(0))<40,'turn 1 should be at the top after jump: '+await topOf(0));
  assert.equal(await ticks.nth(0).getAttribute('aria-current'),'true');evidence.checks.push('click jumps to turn 1 and highlights it');

  await ticks.nth(2).hover();assert.equal(await page.locator('#chatRailTip').isVisible(),true);
  assert((await page.locator('#chatRailTip').textContent()).startsWith('3 · 第3轮问题'));evidence.checks.push('hover shows preview tip');
  await ticks.nth(2).click();await settle();
  assert(Math.abs(await topOf(2))<40,'turn 3 should be at the top after jump');
  assert.equal(await ticks.nth(2).getAttribute('aria-current'),'true');
  assert.equal(await ticks.nth(0).getAttribute('aria-current'),null);evidence.checks.push('click jumps to turn 3, only it is highlighted');

  await page.evaluate(()=>{const a=document.querySelector('#messagesScroll');a.scrollTop=a.scrollHeight;});await settle();
  assert.equal(await ticks.nth(3).getAttribute('aria-current'),'true');evidence.checks.push('manual scroll to bottom highlights last turn');

  await page.screenshot({path:path.join(evidenceDir,'chat-rail.png')});
  assert.deepEqual(evidence.errors,[]);evidence.passed=true;
})().catch(e=>{evidence.error=String(e&&e.stack||e);}).finally(async()=>{
  try{await browser?.close();}catch{}try{server?.kill();}catch{}try{modelServer?.close();}catch{}
  fs.writeFileSync(path.join(evidenceDir,'chat-rail-receipt.json'),JSON.stringify(evidence,null,2));
  console.log(JSON.stringify(evidence,null,2));process.exit(evidence.passed?0:1);
});
