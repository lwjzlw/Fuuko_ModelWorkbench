// Offline browser coverage. Serve only local static files and synthetic API responses.
const {loadPlaywright} = require('./browser_env.cjs');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const root = path.resolve(__dirname, '../static');
const provider = {id:'qoder_cli', protocol:'cli_qoder', kind:'cli', label:'Qoder', configured:true,
  model:'qmodel_latest', models:[{id:'qmodel_latest',label:'Qwen4-Max',capabilities:['text','tools']}]};
const project = {id:'a'.repeat(32), name:'Fixture', path:'C:/fixture'};
const chat = {id:'b'.repeat(32), project_id:project.id, provider:provider.id, model:provider.model,
  origin:'human', title:'Test', messages:[], links:[]};
const items = [
  {id:'a',status:'active',effective_active:true},
  {id:'b',status:'active',effective_active:false},
  {id:'c',status:'candidate',managed_by:'auto'},
  {id:'d',status:'candidate',managed_by:'user'},
  {id:'e',status:'retracted',archived:true},
  {id:'f',status:'superseded',archived:true}
].map(r=>({kind:'note',scope:'project',title:'Test '+r.id,content:'note',revision:2,...r}));
const terminal = [], imports = [], errors = [];
const settings={confirm_shared_notes:false}, transitions=[];
const memoryStatus=()=>({settings,pending_notes:2,settle_hours:72,
  awaiting_confirmation:items.filter(r=>r.requires_confirmation).length});
async function fixture(route) {
  const req = route.request(), url = new URL(req.url());
  if(url.origin !== 'http://fixture.test') return route.abort();
  const send = json=>route.fulfill({json});
  switch(url.pathname) {
    case '/api/bootstrap': return send({providers:[provider],projects:[project],default_provider:provider.id,
      default_model:provider.model,default_mode:'full'});
    case '/api/chats': return send({chats:[chat]});
    case '/api/chat': return send({chat});
    case '/api/cli/options': return send({label:'Qoder',cli_type:'qoder',available:true,commands:[],schema:[]});
    case '/api/cli/conversations': imports.push(url.searchParams.get('provider'));return send({items:[]});
    case '/api/cli/terminal': {
      const body = req.postDataJSON();
      terminal.push(body);
      if(body.action==='start')return send({id:'term',note:'运行中'});
      return send({text:'OK',next:1,done:true,exit:0});
    }
    case '/api/long-memory': {
      const archived=url.searchParams.get('archived')==='true', status=url.searchParams.get('status');
      return send({items:items.filter(r=>status==='active'&&archived?r.archived:status==='all'||r.status===status)});
    }
    case '/api/long-memory/item': return send({item:items.find(r=>r.id===url.searchParams.get('id'))});
    case '/api/long-memory/revisions': return send({revisions:[{id:'rev',item:{title:'Older'}}]});
    case '/api/memory/status': return send(memoryStatus());
    case '/api/memory/settings': {
      const patch=req.postDataJSON();
      assert.deepEqual(Object.keys(patch),['confirm_shared_notes']);
      Object.assign(settings,patch);
      for(const row of items)row.requires_confirmation=settings.confirm_shared_notes&&row.managed_by==='auto'&&row.status==='candidate';
      return send(memoryStatus());
    }
    case '/api/long-memory/transition': {
      const body=req.postDataJSON();
      transitions.push(body);
      const item=items.find(r=>r.id===body.id);
      Object.assign(item,{status:body.action==='accept'?'active':'retracted',requires_confirmation:false});
      return send({item});
    }
  }
  if(url.pathname.startsWith('/api/'))return send({ok:true,items:[],chats:[],models:provider.models,runs:[]});
  const file=path.resolve(root,url.pathname==='/'?'index.html':url.pathname.slice(1));
  if(!file.startsWith(root+path.sep)||!fs.existsSync(file))return route.fulfill({status:404});
  return route.fulfill({path:file});
}
async function main(){
  const browser = await loadPlaywright().chromium.launch({channel:'msedge',headless:true});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(7000);
    page.on('pageerror', e=>errors.push(e.message));
    await page.route('**/*', fixture);
    await page.goto('http://fixture.test/#token=fixture&chat='+chat.id);
    await page.waitForFunction(id=>state.chat?.id===id,chat.id);
    assert.equal(await page.locator('#openCliSessions').evaluate(n=>n.hidden),true);
    await page.evaluate(()=>openCliSettings('qoder_cli'));
    await page.click('#cliTerminalOpen');
    await page.waitForFunction(()=>document.getElementById('cliTerminalStatus').textContent.includes('终端已退出'));
    assert.equal(terminal[0].provider,provider.id);
    assert.equal(terminal[0].model,provider.model);
    assert.equal(terminal[0].project_id,project.id);
    assert.deepEqual(terminal.map(t=>t.action),['start','poll','close']);
    await page.click('#cliTerminalClose');
    await page.evaluate(async()=>{
      document.getElementById('cliDialog').close();
      state.providers.push({id:'agy_cli',protocol:'cli_agy',kind:'cli',label:'agy',configured:true});
      renderCliSessionsTrigger();
      await openCliSessions();
      document.getElementById('cliSessionsDialog').close();
    });
    await require('./browser_env.cjs').menuClick(page,'#openMemories');
    await page.click('#longMemorySection > summary');
    await page.selectOption('#longMemoryStatus','all');
    await page.waitForFunction(()=>document.getElementById('autoMemoryUsage').textContent.includes('72 小时'));
    assert.deepEqual(imports,['agy_cli']);
    assert.match(await page.textContent('#autoMemoryUsage'),/复核通过即采用.*72 小时/);
    const row = id=>page.locator('[data-memory-id="'+id+'"]');
    await row('f').waitFor({state:'attached'});
    for(const id of ['a','b','c','d','e','f']){
      await row(id).evaluate(n=>n.open=true);
      await row(id).locator('.long-note-revisions').evaluate(n=>n.open=true);
      await row(id).locator('.long-note-revision').waitFor({state:'attached'});
    }
    assert.match(await row('a').textContent(),/有效/);
    assert.match(await row('b').textContent(),/当前未生效/);
    assert.match(await row('c').textContent(),/后台复核通过后自动采用/);
    assert.match(await row('d').textContent(),/需单独采用/);
    for(const id of ['e','f']){
      const titles=await row(id).locator('button').allTextContents();
      assert.deepEqual(titles,id==='e'?['恢复条目']:['恢复这一版']);
    }
    for(const title of ['编辑','归档','恢复这次修订']) assert.ok((await row('a').locator('button').allTextContents()).includes(title));
    await page.selectOption('#longMemoryStatus','candidate');
    await row('f').waitFor({state:'detached'});
    await page.check('#longMemoryArchived');
    await row('f').waitFor({state:'attached'});
    assert.equal(await page.inputValue('#longMemoryStatus'),'all');
    assert.equal(await page.isDisabled('#longMemoryStatus'),true);
    assert.deepEqual(await page.locator('.long-memory-item').evaluateAll(ns=>ns.map(n=>n.dataset.memoryId)),['e','f']);
    await page.uncheck('#longMemoryArchived');
    await row('c').waitFor({state:'attached'});
    assert.equal(await page.inputValue('#longMemoryStatus'),'candidate');
    assert.equal(await page.isDisabled('#longMemoryStatus'),false);
    assert.equal(await page.isChecked('#longMemoryArchived'),false);
    await page.setViewportSize({width:360,height:640});
    await page.click('#autoMemorySection > summary');
    const toggle=page.locator('#confirmSharedNotes');
    assert.equal(await toggle.isChecked(),false);
    assert.ok(await toggle.evaluate(el=>{
      const r=el.closest('label').getBoundingClientRect();
      return r.left>=0&&r.right<=innerWidth&&r.width>0;
    }));
    await toggle.check();
    await page.waitForFunction(()=>document.querySelector('#autoMemoryUsage').textContent.includes('1 条共享记忆待你确认'));
    await row('c').getByText('待你确认',{exact:true}).waitFor({state:'attached'});
    await toggle.uncheck();
    await page.waitForFunction(()=>!document.querySelector('#autoMemoryUsage').textContent.includes('待你确认'));
    await row('c').getByText('暂缓生效',{exact:true}).waitFor({state:'attached'});
    await toggle.check();
    await row('c').getByText('待你确认',{exact:true}).waitFor({state:'attached'});
    await row('c').locator('summary').first().click();
    await row('c').getByText(/等待你确认/).waitFor({state:'visible'});
    assert.doesNotMatch(await row('c').textContent(),/72 小时/);
    await row('c').getByRole('button',{name:'采用',exact:true}).click();
    await row('c').waitFor({state:'detached'});
    assert.deepEqual(transitions.map(t=>[t.id,t.expected_revision,t.action]),[['c',2,'accept']]);
    await page.waitForFunction(()=>!document.querySelector('#autoMemoryUsage').textContent.includes('待你确认'));
    assert.deepEqual(errors,[]);
    console.log('PASS Qoder terminal, agy imports, effective status, settlement, actions, revisions, filters and shared confirmation at 360x640');
  } finally {await browser.close();}
}
main().catch(e=>{console.error(e);process.exitCode=1;});
