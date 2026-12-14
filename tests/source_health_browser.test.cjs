// Real browser + server (2026-12-06): a confirmed unavailable model disappears from the full-agent picker,
// a later successful turn replaces the mark with 「最近正常」, and GET /api/source-health reports both states.
// Synthetic data directory, offline fake worker; never touches the running workbench.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),os=require('os'),path=require('path'),cp=require('child_process'),assert=require('assert');
const root=path.resolve(__dirname,'..'),data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-source-health-'));
const delay=ms=>new Promise(r=>setTimeout(r,ms));let server,browser,session,base;const errors=[];
async function api(route,body){const r=await fetch(base+route,{method:body===undefined?'GET':'POST',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});const j=await r.json();assert(r.ok,route+': '+JSON.stringify(j));return j;}
async function main(){
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'api_fixture',label:'Synthetic API',protocol:'anthropic',base_url:'https://synthetic.invalid',model:'mimo-v2.6-pro',auth:{mode:'none'},models:['mimo-v2.6-pro','minimax-m3']}]}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false}));
  const workspace=fs.mkdtempSync(path.join(os.tmpdir(),'mw-source-health-project-'));
  server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--worker',path.join(__dirname,'ui_fake_worker.py'),'--idle-seconds','0'],{windowsHide:true,stdio:['ignore','ignore','pipe']});let stderr='';server.stderr.on('data',c=>stderr+=c);
  for(let i=0;i<100;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await delay(100);}assert(session,stderr);base='http://127.0.0.1:'+session.port;
  const project=(await api('/api/projects',{name:'健康标记合成项目',path:workspace})).project;
  const chat=(await api('/api/chats',{project_id:project.id,provider:'api_fixture',model:'mimo-v2.6-pro',title:'健康标记'})).chat;
  assert.deepEqual((await api('/api/source-health')).health.providers,{},'no marks before any turn');
  // Context windows (2026-12-06): synthetic models have no documented window, so the long-context assumption.
  const windows=await api('/api/context-windows');
  assert.equal(windows.providers.api_fixture['mimo-v2.6-pro'].source,'assumed');
  assert.equal(windows.providers.api_fixture['mimo-v2.6-pro'].tokens,windows.assumed_tokens);

  browser=await chromium.launch({channel:'msedge',headless:true});const page=await browser.newPage({viewport:{width:1440,height:950}});page.setDefaultTimeout(15000);page.on('pageerror',e=>errors.push(e.message));
  await page.goto(base+'/#token='+session.token+'&chat='+chat.id);await page.waitForFunction(id=>state.chat?.id===id,chat.id);
  const send=async text=>{await page.locator('#promptInput').fill(text);await page.locator('#sendMessage').click();
    await page.waitForFunction(()=>!document.querySelector('#stopRun').hidden);
    await page.waitForFunction(()=>document.querySelector('#stopRun').hidden&&!state.runs.size,null,{timeout:15000});};
  const tagFor=async model=>{await page.evaluate(()=>{if(document.querySelector('#modelDialog').open)document.querySelector('#modelDialog').close();});
    await page.evaluate(()=>openModelPicker());await page.waitForFunction(()=>document.querySelector('#modelDialog').open);
    return page.evaluate(async model=>{for(let i=0;i<50;i++){const rows=[...document.querySelectorAll('#modelCatalog .model-option')];
      const row=rows.find(r=>r.querySelector('.model-option-main strong')?.textContent===model);const tag=row?.querySelector('.model-tag[class*="health-"]');
      if(tag)return {cls:tag.className,text:tag.textContent,title:tag.title};await new Promise(r=>setTimeout(r,100));}return null;},model);};

  // 1. An upstream 503 (unsupported_model) marks the model; its sibling stays unmarked.
  await send('测试来源异常');
  let health=(await api('/api/source-health')).health.providers.api_fixture;
  assert.equal(health.models['mimo-v2.6-pro'].state,'problem',JSON.stringify(health));
  assert.equal(health.models['mimo-v2.6-pro'].kind,'model_unavailable');
  assert.equal(health.models['mimo-v2.6-pro'].http_status,503);
  assert.equal(health.models['mimo-v2.6-pro'].origin,'actual_use');
  await page.evaluate(()=>openModelPicker());
  await page.waitForFunction(()=>![...document.querySelectorAll('#modelCatalog .model-option strong')].some(n=>n.textContent==='mimo-v2.6-pro'));
  const windowTag=await page.evaluate(async()=>{for(let i=0;i<50;i++){const row=[...document.querySelectorAll('#modelCatalog .model-option')]
    .find(r=>r.querySelector('.model-option-main strong')?.textContent==='minimax-m3');const t=row?.querySelector('.model-tag.window-assumed');
    if(t)return {text:t.textContent,title:t.title};await new Promise(r=>setTimeout(r,100));}return null;});
  assert(windowTag,'assumed-window tag shown');assert.equal(windowTag.text,'窗口未登记');assert.match(windowTag.title,/128K/);
  assert.equal(await page.evaluate(()=>[...document.querySelectorAll('#modelCatalog .model-option')].find(r=>r.querySelector('.model-option-main strong')?.textContent==='minimax-m3')?.querySelector('.model-tag[class*="health-"]')??null),null);

  // 2. The next successful turn replaces the problem mark.
  await page.evaluate(()=>document.querySelector('#modelDialog').close());
  await send('测试请求时间线');
  health=(await api('/api/source-health')).health.providers.api_fixture;
  assert.equal(health.models['mimo-v2.6-pro'].state,'healthy',JSON.stringify(health));
  assert.equal(health.state,'healthy','source rollup follows the newest event');
  const tag=await tagFor('mimo-v2.6-pro');
  assert(tag,'healthy tag shown');assert.match(tag.cls,/health-healthy/);assert.equal(tag.text,'最近正常');assert.match(tag.title,/实际使用/);

  assert.deepEqual(errors,[]);console.log('source_health_browser OK');
  fs.rmSync(workspace,{recursive:true,force:true});
}
main().catch(e=>{console.error(e);if(errors.length)console.error('page errors:',errors.join(' | '));process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();if(server){try{await api('/api/shutdown',{});}catch{}for(let i=0;i<30&&server.exitCode===null;i++)await delay(100);if(server.exitCode===null)server.kill();await delay(200);}const r=path.resolve(data),tmp=path.resolve(os.tmpdir())+path.sep;if(r.startsWith(tmp)&&path.basename(r).startsWith('mw-source-health-')){fs.rmSync(r,{recursive:true,force:true});fs.rmSync(r+'-workspaces',{recursive:true,force:true});}});
