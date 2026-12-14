// Regression check: a waiting question follows the activity log and stays visible while that log is long and expanded.
const env=require('./browser_env.cjs');const {chromium}=env.loadPlaywright();
const fs=require('fs'),path=require('path'),cp=require('child_process'),assert=require('assert'),http=require('http');
const app=path.resolve(__dirname,'..'),evidenceDir=env.outputDir('ask-sticky');
const data=path.join(evidenceDir,'ui-data-'+Date.now());fs.mkdirSync(data,{recursive:true});
const python=env.pythonExe();
const wait=ms=>new Promise(r=>setTimeout(r,ms));let server,browser,session,url,modelServer;
const evidence={data,checks:[],errors:[],passed:false};
(async()=>{
  const fixtureModels=[{id:'gpt-6.2-astra',family:'GPT',tier:'flagship',capabilities:['text','tools'],verified:true}];
  modelServer=http.createServer((req,res)=>{res.setHeader('Content-Type','application/json');res.end(JSON.stringify({data:fixtureModels}));});
  await new Promise(r=>modelServer.listen(0,'127.0.0.1',r));
  const endpoint='http://127.0.0.1:'+modelServer.address().port+'/v1';
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'fixture',label:'离线测试来源',vendor:'Synthetic',base_url:endpoint,protocol:'chat_completions',model:'gpt-6.2-astra',auth:{mode:'none'},models:fixtureModels}]}));
  fs.writeFileSync(path.join(data,'settings.json'),JSON.stringify({default_provider:'fixture',default_model:'gpt-6.2-astra'}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false,idle_seconds:90,daily_calls:12}));
  server=cp.spawn(python,['-B',path.join(app,'server.py'),'--data-dir',data,'--worker',path.join(__dirname,'ui_fake_worker.py'),'--idle-seconds','0'],{windowsHide:true,stdio:['ignore','ignore','pipe']});
  let stderr='';server.stderr.on('data',s=>stderr+=s);
  for(let i=0;i<80;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await wait(200);}
  if(!session)throw Error('server not ready: '+stderr);url='http://127.0.0.1:'+session.port;
  browser=await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true});
  const page=await browser.newPage({viewport:{width:1280,height:720},deviceScaleFactor:1});
  page.on('pageerror',e=>evidence.errors.push(e.message));
  await page.goto(url+'/#token='+session.token);
  await page.locator('.project-tree-select').filter({hasText:'日常对话'}).waitFor();
  await page.locator('#promptInput').fill('测试追问');await page.locator('#sendMessage').click();
  await page.locator('.ask-card').waitFor({timeout:15000});
  await page.evaluate(()=>{
    const run=state.runs.get(state.chat.id);
    run.process=[1,2,3].map(seq=>({seq,step:seq,saved:true,text:`第 ${seq} 段过程。`+'长过程文本用于验证提问卡片持续可见。'.repeat(1200)}));
    paintRun(run);const work=document.querySelector('.message-work');work.open=true;scrollBottom(true);
  });
  await page.waitForTimeout(400);
  const layout=await page.evaluate(()=>{
    const area=document.querySelector('#messagesScroll'),card=document.querySelector('.ask-card'),process=document.querySelector('.process-details');
    const a=area.getBoundingClientRect(),c=card.getBoundingClientRect();
    return {position:getComputedStyle(card).position,cardAfterProcess:Boolean(card.compareDocumentPosition(process)&Node.DOCUMENT_POSITION_PRECEDING),cardOutsideLog:!card.closest('.message-work'),visible:c.top>=a.top&&c.bottom<=a.bottom&&c.bottom>a.top,cardTop:c.top,areaTop:a.top,cardBottom:c.bottom,areaBottom:a.bottom,scrollTop:area.scrollTop,scrollHeight:area.scrollHeight,clientHeight:area.clientHeight};
  });
  assert.equal(layout.position,'sticky');assert.equal(layout.cardAfterProcess,true);assert.equal(layout.cardOutsideLog,true);assert.equal(layout.visible,true);
  assert(layout.scrollHeight>layout.clientHeight*3,'fixture must produce a genuinely long scrolling process');
  evidence.layout=layout;evidence.checks.push('question follows the expanded process log and remains sticky and fully visible after auto-scroll to the long process tail');
  await page.screenshot({path:path.join(evidenceDir,'question-sticky-long-process.png'),animations:'disabled'});
  await page.setViewportSize({width:430,height:720});await page.waitForTimeout(200);
  const narrowVisible=await page.evaluate(()=>{const a=document.querySelector('#messagesScroll').getBoundingClientRect(),c=document.querySelector('.ask-card').getBoundingClientRect();return c.top>=a.top&&c.bottom<=a.bottom&&c.bottom>a.top;});
  assert.equal(narrowVisible,true);assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  evidence.checks.push('waiting question remains visible at 430px without horizontal overflow');
  assert.deepEqual(evidence.errors,[]);evidence.passed=true;
})().catch(e=>{evidence.error=String(e&&e.stack||e);}).finally(async()=>{
  try{await browser?.close();}catch{}try{if(server?.pid&&process.platform==='win32')cp.spawnSync('taskkill',['/PID',String(server.pid),'/T','/F'],{windowsHide:true});else server?.kill();}catch{}try{modelServer?.close();}catch{}
  fs.writeFileSync(path.join(evidenceDir,'ui-receipt.json'),JSON.stringify(evidence,null,2));
  console.log(JSON.stringify(evidence,null,2));process.exit(evidence.passed?0:1);
});
