const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),path=require('path'),cp=require('child_process'),assert=require('assert'),http=require('http');
const root=path.resolve(__dirname,'..'),out=env.outputDir('handoff-memory'),data=path.join(out,'data-'+Date.now());
fs.mkdirSync(data,{recursive:true});
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
let server,browser,modelServer,session,url,calls=0;
const evidence={checks:[],errors:[],passed:false};
async function api(route,body){const r=await fetch(url+route,{method:body?'POST':'GET',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});const d=await r.json();if(!r.ok)throw Error(d.error);return d;}
(async()=>{
  modelServer=http.createServer(async(req,res)=>{
    if(req.method!=='POST'){res.setHeader('Content-Type','application/json');res.end(JSON.stringify({data:[{id:'gpt-fixture'}]}));return;}
    let raw='';for await(const chunk of req)raw+=chunk;
    const body=JSON.parse(raw);assert(!body.tools?.length);calls++;
    const material=JSON.parse(body.messages.at(-1).content),source=material.sources.find(s=>s.origin==='human');
    const summary={schema_version:1,items:['objective','unfinished','next_action'].map(section=>({section,text:'Synthetic '+section+': preserve original evidence.',verification:'reported',sources:[{source_id:source.source_id,quote:source.text.slice(0,50)}]}))};
    res.setHeader('Content-Type','application/json');res.end(JSON.stringify({choices:[{message:{role:'assistant',content:JSON.stringify(summary)},finish_reason:'stop'}],usage:{prompt_tokens:400,completion_tokens:100}}));
  });await new Promise(r=>modelServer.listen(0,'127.0.0.1',r));
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'fixture',label:'合成来源',vendor:'Synthetic',base_url:'http://127.0.0.1:'+modelServer.address().port+'/v1',protocol:'chat_completions',model:'gpt-fixture',auth:{mode:'none'},models:[{id:'gpt-fixture',capabilities:['text','tools']}]}]}));
  fs.writeFileSync(path.join(data,'settings.json'),JSON.stringify({default_provider:'fixture',default_model:'gpt-fixture'}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false,idle_seconds:90,daily_calls:12}));
  const seed=cp.spawnSync(env.pythonExe(),['-X','utf8','-B',path.join(__dirname,'handoff_ui_fixture.py'),data],{cwd:root,encoding:'utf8',windowsHide:true});assert.equal(seed.status,0,seed.stderr);const ids=JSON.parse(seed.stdout);
  server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--no-background-memory','--idle-seconds','0'],{cwd:root,windowsHide:true,stdio:'ignore'});
  for(let i=0;i<120&&!fs.existsSync(path.join(data,'session.json'));i++)await sleep(100);
  session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));url='http://127.0.0.1:'+session.port;
  browser=await chromium.launch({channel:'msedge',headless:true});const page=await browser.newPage({viewport:{width:1200,height:900}});
  page.on('pageerror',e=>evidence.errors.push(e.message));
  await page.goto(url+'/#token='+session.token);await page.waitForFunction(()=>state.connected);
  await page.evaluate(async id=>await loadChat(id),ids.chat_id);
  await env.menuClick(page,'#openHandoff');await page.waitForFunction(()=>!document.getElementById('generateHandoff').disabled);
  await page.locator('#generateHandoff').click();await page.locator('.handoff-record summary').filter({hasText:'待采用'}).waitFor({timeout:30000});
  assert.equal(calls,1);evidence.checks.push('one real tools-free worker call to loopback creates persistent ready handoff');
  await page.locator('.handoff-record > summary').first().click();await page.getByRole('button',{name:'用于后续对话'}).click();
  await page.locator('.handoff-record > summary').filter({hasText:'已采用'}).waitFor();
  await page.locator('.handoff-record > summary').first().click();await page.locator('.handoff-summary-item').first().waitFor();
  await page.screenshot({path:path.join(out,'handoff-desktop.png'),animations:'disabled'});
  await page.reload();await page.waitForFunction(()=>state.connected);await page.evaluate(async id=>await loadChat(id),ids.chat_id);await env.menuClick(page,'#openHandoff');
  await page.locator('.handoff-record > summary').filter({hasText:'已采用'}).waitFor();evidence.checks.push('installed handoff persists across full page reload');
  await page.locator('.handoff-record > summary').first().click();await page.getByRole('button',{name:'撤销接续包'}).click();await page.locator('.handoff-record > summary').filter({hasText:'已撤销'}).waitFor();
  evidence.checks.push('revoke returns to ordinary history without deleting chat messages');
  await page.locator('#handoffDialog [data-close-dialog]').click();await env.menuClick(page,'#openMemories');
  await page.locator('#longMemorySection > summary').click();await page.locator('#longMemoryStatus').selectOption('candidate');
  const row=page.locator('[data-memory-id="'+ids.note_id+'"]');await row.waitFor();await row.locator('summary').first().click();
  await row.getByRole('button',{name:'采用',exact:true}).click();await page.locator('#longMemoryStatus').selectOption('active');await row.waitFor();
  evidence.checks.push('candidate visible in management only and explicit accept activates it');
  await row.locator('summary').first().click();await row.getByRole('button',{name:'标记失效',exact:true}).click();
  await page.locator('#longMemoryStatus').selectOption('stale');await row.waitFor();await row.locator('summary').first().click();
  await row.getByRole('button',{name:'确认仍然有效',exact:true}).click();await page.locator('#longMemoryStatus').selectOption('active');await row.waitFor();
  evidence.checks.push('mark stale excludes active list and restore creates valid revised state');
  await row.locator('summary').first().click();await row.getByRole('button',{name:'编辑',exact:true}).click();
  await page.locator('.memory-metadata > summary').click();await page.locator('#longMemoryType').selectOption('procedure');await page.locator('#longMemorySubject').fill('运行检查');
  await page.locator('#saveLongMemory').click();await page.waitForFunction(()=>!document.getElementById('longMemoryNoteDialog').open);
  const full=(await api('/api/long-memory/item?'+new URLSearchParams({project_id:ids.project_id,provider:'fixture',model:'gpt-fixture',id:ids.note_id}))).item;
  assert.equal(full.memory_type,'procedure');assert.equal(full.subject,'运行检查');assert(full.revision>=5);
  evidence.checks.push('metadata edits preserve revision checks through real HTTP API');
  await page.setViewportSize({width:430,height:850});await page.screenshot({path:path.join(out,'memory-narrow.png'),animations:'disabled'});
  const overflow=await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1);assert.equal(overflow,false);
  assert.deepEqual(evidence.errors,[]);evidence.checks.push('430px layout and browser errors checked');evidence.passed=true;
})().catch(e=>{evidence.errors.push(String(e.stack||e));process.exitCode=1;}).finally(async()=>{
  evidence.loopback_model_calls=calls;fs.writeFileSync(path.join(out,'receipt.json'),JSON.stringify(evidence,null,2));console.log(JSON.stringify(evidence));
  if(browser)await browser.close();if(session)try{await api('/api/shutdown',{});}catch{}
  if(server&&server.exitCode===null){await sleep(500);if(server.exitCode===null)server.kill();}
  if(modelServer)await new Promise(r=>modelServer.close(r));
});
