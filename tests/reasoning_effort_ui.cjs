// Desktop composer reasoning-effort control against a real server.py with an offline worker.
const env=require('./browser_env.cjs');const {chromium}=env.loadPlaywright();
const fs=require('fs'),path=require('path'),cp=require('child_process'),assert=require('assert');
const app=path.resolve(__dirname,'..'),work=env.outputDir('effort-ui');
const data=path.join(work,'effort-data-'+Date.now());fs.mkdirSync(data,{recursive:true});
const wait=ms=>new Promise(r=>setTimeout(r,ms));let server,browser,session,url;
const evidence={checks:[],errors:[],httpErrors:[],passed:false};
const models=ids=>ids.map(id=>({id,capabilities:['text','tools']}));
(async()=>{
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[
    {id:'ant',label:'合成 Anthropic',vendor:'Synthetic',base_url:'http://127.0.0.1:9',protocol:'anthropic',model:'claude-opus-5-5',auth:{mode:'none'},
     options:{output_config:{effort:'medium'}},models:models(['claude-opus-5-5'])},
    {id:'resp',label:'合成 Responses',vendor:'Synthetic',base_url:'http://127.0.0.1:9',protocol:'responses',model:'gpt-6.2-sol',auth:{mode:'none'},
     models:models(['gpt-6.2-sol','gpt-4o-fixture'])}]}));
  fs.writeFileSync(path.join(data,'settings.json'),JSON.stringify({default_provider:'ant',default_model:'claude-opus-5-5'}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false,idle_seconds:90,daily_calls:12}));
  fs.writeFileSync(path.join(data,'effort_catalog.json'),JSON.stringify({version:1,entries:{resp:{'gpt-6.2-sol':{
    none:{ok:true},low:{ok:true},high:{ok:true},xhigh:{ok:true},medium:{ok:false,error:'HTTP 400 unsupported'}}}}}));
  const nativeRows='gemini-4-neon-high\tGemini 4 Neon (High)\ngemini-4-neon-medium\tGemini 4 Neon (Medium)';
  const fixture=path.join(data,'agy_catalog.py');
  fs.writeFileSync(fixture,'print('+JSON.stringify(nativeRows)+')\n');
  const setup="import sys,runpy; sys.path.insert(0,sys.argv[1]); import mw_paths,cli_agy; cli_agy.AGY_COMMAND=[sys.executable,sys.argv[2]]; sys.argv=sys.argv[3:]; runpy.run_path(sys.argv[0],run_name='__main__')";
  server=cp.spawn(env.pythonExe(),['-B','-c',setup,app,fixture,path.join(app,'server.py'),'--data-dir',data,'--worker',path.join(__dirname,'effort_fake_worker.py'),'--idle-seconds','0'],
    {windowsHide:true,env:{...process.env,MODELWORKBENCH_AGY_CLI:'0'},stdio:['ignore','ignore','pipe']});let stderr='';server.stderr.on('data',d=>stderr+=d);
  for(let i=0;i<80;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await wait(200);}
  if(!session)throw Error('server not ready: '+stderr);url='http://127.0.0.1:'+session.port;
  browser=await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true});
  const page=await browser.newPage({viewport:{width:1280,height:860}});page.on('pageerror',e=>evidence.errors.push(e.message));
  const sends=[];page.on('request',req=>{if(new URL(req.url()).pathname==='/api/send')sends.push(req.postDataJSON());});page.on('response',async res=>{const p=new URL(res.url()).pathname;if(['/api/send','/api/chats'].includes(p)&&!res.ok())evidence.httpErrors.push(p+' '+res.status());});
  await page.goto(url+'/#token='+session.token);await page.locator('.project-tree-select').first().waitFor();
  const optionTexts=()=>page.locator('#effortSelect option').allTextContents();

  // 1. Anthropic, unverified: default shows the source level; every candidate (incl. 超高/极限), marked unverified.
  await page.waitForFunction(()=>!document.querySelector('#effortWrap').hidden);
  assert.deepEqual(await optionTexts(),['推理 · 默认（中）','推理 · 低 · 未实测','推理 · 中 · 未实测','推理 · 高 · 未实测',
    '推理 · 超高 · 未实测','推理 · 极限 · 未实测']);
  assert.equal(await page.locator('#effortSelect').inputValue(),'');
  assert((await page.locator('#effortWrap').getAttribute('title')).includes('Anthropic 接口'));
  evidence.checks.push('anthropic-unverified-core');

  // 2. Choose 高 before the chat exists, send: the level reaches the worker and is saved on the chat.
  await page.locator('#effortSelect').selectOption('high');
  assert.equal(await page.locator('#effortWrap').evaluate(n=>n.classList.contains('is-set')),true);
  await page.locator('#promptInput').fill('第一条');await page.locator('#sendMessage').click();
  await page.waitForFunction(()=>document.querySelector('#messageList')?.textContent.includes('离线：已收到')&&!state.runs.size);
  assert.equal(sends.at(-1).effort,'high');assert.equal(sends.at(-1).mode,'full');assert.equal(await page.locator('#modeSelect').isHidden(),true);
  const chatId=await page.evaluate(()=>state.chat.id);
  const saved=await page.evaluate(async id=>(await api('/api/chat?'+new URLSearchParams({id}))).chat.effort,chatId);
  assert.equal(saved,'high');
  await page.screenshot({path:path.join(work,'effort-desktop-anthropic.png')});
  evidence.checks.push('send-carries-high-and-persists');
  await page.waitForFunction(()=>document.querySelector('#effortSelect option[value="high"]')?.textContent==='推理 · 高');
  // The used level turns verified; untested levels such as 极限 must stay selectable.
  assert.deepEqual(await optionTexts(),['推理 · 默认（中）','推理 · 低 · 未实测','推理 · 中 · 未实测','推理 · 高',
    '推理 · 超高 · 未实测','推理 · 极限 · 未实测']);
  evidence.checks.push('actual-use-verifies-used-level-keeps-others');

  // 3. Switch to the probed Responses model: verified levels marked, rejected 中 hidden, untested kept; stale 高 stays valid.
  await page.evaluate(()=>changeModel('resp','gpt-6.2-sol'));
  await page.waitForFunction(()=>state.effortCap?.provider==='resp');
  assert.deepEqual(await optionTexts(),['推理 · 默认','推理 · 关闭','推理 · 最低 · 未实测','推理 · 低','推理 · 高','推理 · 超高',
    '推理 · 极限 · 未实测','推理 · Ultra · 未实测']);
  assert.equal(await page.locator('#effortSelect').inputValue(),'high');
  await page.locator('#effortSelect').selectOption('xhigh');
  await page.waitForFunction(async id=>(await api('/api/chat?'+new URLSearchParams({id}))).chat.effort==='xhigh',chatId);
  await page.locator('#promptInput').fill('第二条');await page.locator('#sendMessage').click();
  await page.waitForFunction(()=>document.querySelectorAll('#messageList .message.assistant').length>=2&&!state.runs.size);
  assert.equal(sends.at(-1).effort,'xhigh');
  await page.locator('#effortSelect').click();await page.screenshot({path:path.join(work,'effort-desktop-verified.png')});await page.keyboard.press('Escape');
  evidence.checks.push('verified-levels-and-xhigh-send');

  // 4. Model without adjustable reasoning: control hidden, saved level reset by the server on model change.
  await page.evaluate(()=>changeModel('resp','gpt-4o-fixture'));
  await page.waitForFunction(()=>state.effortCap?.model==='gpt-4o-fixture');
  assert.equal(await page.locator('#effortWrap').isHidden(),true);
  const reset=await page.evaluate(async id=>(await api('/api/chat?'+new URLSearchParams({id}))).chat.effort,chatId);
  assert.equal(reset,'');
  evidence.checks.push('no-reasoning-model-hides-and-resets');

  // 5. Server rejects a level the model does not offer (rejected 中).
  const rejected=await page.evaluate(async id=>{try{await api('/api/send',{chat_id:id,provider:'resp',model:'gpt-6.2-sol',text:'x',mode:'chat',effort:'medium'});return '';}catch(e){return e.message;}},chatId);
  assert(rejected.includes('不支持推理强度'),rejected);
  evidence.checks.push('server-rejects-unoffered-level');

  // The actual picker gets one row from the ACP/print-model catalog. The composer
  // changes only the effort and the server passes that separate field to the worker.
  await page.locator('#modelPickerTrigger').click();
  await page.locator('#modelSourceFilter').selectOption('agy_cli');
  const neon=page.locator('#modelCatalog .model-option').filter({has:page.getByText('Gemini 4 Neon',{exact:true})});
  await neon.waitFor();
  assert.equal(await page.locator('#modelCatalog .model-option').count(),1);
  await neon.click();
  await page.waitForFunction(()=>state.effortCap?.provider==='agy_cli'&&state.effortCap?.mode==='level');
  await page.locator('#effortSelect').selectOption('medium');
  await page.waitForFunction(()=>state.chat?.effort==='medium'&&state.model==='gemini-4-neon');
  assert.equal(await page.locator('#selectedModelName').textContent(),'Gemini 4 Neon');
  await page.locator('#promptInput').fill('读取推理档位');await page.locator('#sendMessage').click();
  await page.waitForFunction(()=>document.querySelectorAll('#messageList .message.assistant').length>=3&&!state.runs.size);
  assert.deepEqual([sends.at(-1).model,sends.at(-1).effort],['gemini-4-neon','medium']);
  evidence.checks.push('agy-one-row-switch-effort-send');

  const recorded=fs.readFileSync(path.join(data,'effort-requests.jsonl'),'utf8').trim().split('\n').map(JSON.parse);
  assert.deepEqual(recorded.map(r=>r.effort),['high','xhigh','medium']);
  await wait(300);assert.deepEqual(evidence.httpErrors,['/api/send 400']);assert.deepEqual(evidence.errors,[]);evidence.passed=true;
})().catch(e=>{evidence.failure=String(e.stack||e);evidence.toast=globalThis.lastToast;process.exitCode=1;}).finally(async()=>{
  try{await browser?.close();}catch{}try{server?.kill();}catch{}
  console.log(JSON.stringify(evidence,null,1));
});
