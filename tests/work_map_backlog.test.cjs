// Real isolated Edge and temporary server. Refile the oldest record beyond the first API page.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),os=require('os'),path=require('path'),cp=require('child_process'),assert=require('assert');
const root=path.resolve(__dirname,'..'),data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-map-backlog-')),output=env.outputDir('work-map-backlog');
const delay=ms=>new Promise(r=>setTimeout(r,ms));let server,browser,session,base;const errors=[];
async function api(route,body){const r=await fetch(base+route,{method:body===undefined?'GET':'POST',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});const j=await r.json();assert.equal(r.status,200,JSON.stringify(j));return j;}
async function main(){
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'api_fixture',label:'Synthetic API',protocol:'anthropic',base_url:'https://synthetic.invalid',model:'fixture-model',auth:{mode:'none'},models:['fixture-model']}]}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false}));
  const seeded=cp.spawnSync(env.pythonExe(),['-B',path.join(__dirname,'work_graph_seed.py'),data,'--backlog'],{encoding:'utf8',env:{...process.env,PYTHONIOENCODING:'utf-8'}});assert.equal(seeded.status,0,seeded.stderr);
  const seed=JSON.parse(seeded.stdout.trim().split('\n').pop());
  server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--idle-seconds','0'],{windowsHide:true,stdio:['ignore','ignore','pipe']});let stderr='';server.stderr.on('data',c=>stderr+=c);
  for(let i=0;i<100;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await delay(100);}assert(session,stderr);base='http://127.0.0.1:'+session.port;
  browser=await chromium.launch({channel:'msedge',headless:true});const page=await browser.newPage({viewport:{width:1440,height:950}});page.setDefaultTimeout(15000);page.on('pageerror',e=>errors.push(e.message));
  const answers=[];page.on('dialog',d=>{const a=answers.shift();if(a===undefined)d.dismiss();else d.accept(a);});
  await page.goto(base+'/#token='+session.token+'&chat='+seed.chats['做工作地图']);await page.waitForFunction(id=>state.chat?.id===id,seed.chats['做工作地图']);
  await page.evaluate(()=>MWWorkMap.open());
  await page.waitForFunction(()=>MWWorkMap.state.data?.unfiled_total===65);
  assert.equal(await page.evaluate(()=>MWWorkMap.state.data.inbox.filter(i=>i.kind==='unfiled').length),64,'keep the historical row outside the current inbox');
  const inbox=page.locator('.map-inbox-list'),toggle=page.locator('.map-inbox-toggle');
  assert(await inbox.isHidden(),'the backlog starts folded');
  await toggle.click();await inbox.waitFor();
  const filter=page.locator('.map-inbox-filter');
  await filter.selectOption('file');
  assert.equal(await filter.locator('option[value=file]').textContent(),'待归入 64');
  assert.equal(await page.locator('.map-inbox-row:not(.file)').count(),0);
  for(let i=0;i<3;i++)await page.locator('.map-inbox-more').click();
  const pending=page.locator('.map-inbox-row.file .map-inbox-title');
  assert.equal(await pending.count(),64);
  assert.equal(await pending.filter({hasText:'需要确认方向'}).count(),0);
  assert.equal(await page.locator('.map-inbox-row.file select.work-move').count(),64);
  assert.equal(await inbox.getByRole('button',{name:'验收通过'}).count(),0);
  await pending.last().click();
  await inbox.waitFor({state:'hidden'});assert.equal(await toggle.getAttribute('aria-expanded'),'false');
  await delay(360);
  await page.locator('.map-unfiled-row').first().getByText('积压记录 0',{exact:true}).waitFor();
  await toggle.click();await inbox.waitFor();
  await pending.first().click();
  await inbox.waitFor({state:'hidden'});await delay(360);
  const rows=page.locator('.map-unfiled-row'),more=page.locator('.map-unfiled-more');
  await more.waitFor();assert.equal(await rows.count(),12);
  for(let shown of [24,36,48,60,65]){
    await more.click();
    await page.waitForFunction(n=>document.querySelectorAll('.map-unfiled-row').length===n,shown);
  }
  assert.equal(await more.count(),0);
  assert.equal(new Set(await rows.evaluateAll(items=>items.map(el=>el.dataset.closeoutId))).size,65);
  const last=rows.last();
  assert((await last.innerText()).includes('需要确认方向'));
  await last.scrollIntoViewIfNeeded();
  await page.screenshot({path:path.join(output,'oldest.png')});
  await last.locator('select').selectOption(seed.nodes['桌宠/人格设定']);
  await page.waitForFunction(()=>MWWorkMap.state.data.unfiled_total===64);
  assert.equal((await api('/api/work-graph?project_id='+seed.projects['项目甲'])).unfiled_total,0);
  assert.deepEqual(errors,[]);console.log('work map backlog OK');
}
main().catch(e=>{console.error(e);if(errors.length)console.error('page errors:',errors.join(' | '));process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();if(server){try{await api('/api/shutdown',{});}catch{}for(let i=0;i<30&&server.exitCode===null;i++)await delay(100);if(server.exitCode===null)server.kill();await delay(200);}const r=path.resolve(data),tmp=path.resolve(os.tmpdir())+path.sep;if(r.startsWith(tmp)&&path.basename(r).startsWith('mw-map-backlog-'))fs.rmSync(r,{recursive:true,force:true});});
