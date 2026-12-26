// Real loopback server, SQLite and Edge. Only the offline worker receives a send.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),path=require('path'),cp=require('child_process'),assert=require('assert/strict');
const root=path.resolve(__dirname,'..'),out=env.outputDir('composer-preferences');
const data=fs.mkdtempSync(path.join(out,'fixture-')),wait=ms=>new Promise(r=>setTimeout(r,ms));
const first='claude-opus-5-5',second='gpt-6.2-sol',errors=[],sends=[];
let server,browser,session,base;
async function api(route,body){
  const response=await fetch(base+route,{method:body===undefined?'GET':'POST',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});
  const json=await response.json();assert.equal(response.status,200,JSON.stringify(json));return json;
}
async function open(id,{hideSource=false}={}){
  const context=await browser.newContext({viewport:{width:1240,height:850}});
  const page=await context.newPage();page.setDefaultTimeout(15000);page.on('pageerror',e=>errors.push(e.message));
  page.on('request',req=>{if(new URL(req.url()).pathname==='/api/send')sends.push(req.postDataJSON());});
  if(hideSource)await page.route('**/api/bootstrap',async route=>{
    const response=await route.fetch(),json=await response.json();json.providers=json.providers.filter(p=>p.id!=='resp');
    await route.fulfill({response,json});
  });
  await page.goto(base+'/#token='+session.token);
  await page.waitForFunction(()=>Boolean(activeRuns.timer));
  await page.evaluate(id=>loadChat(id),id);
  return page;
}
async function expectDraft(page,text,provider,model,effort){
  await page.waitForFunction(([provider,model])=>state.effortCap?.provider===provider&&state.effortCap.model===model,[provider,model]);
  assert.deepEqual(await page.evaluate(()=>[$('promptInput').value,state.provider,state.model,$('effortSelect').value]),[text,provider,model,effort]);
}
async function main(){
  const provider=(id,protocol,model)=>({id,label:'合成 '+id,protocol,base_url:'http://127.0.0.1:9',auth:{mode:'none'},model,models:[{id:model,capabilities:['text','tools']}]});
  const fixture=(name,value)=>fs.writeFileSync(path.join(data,name+'.json'),JSON.stringify(value));
  fixture('providers',{schema_version:1,providers:[provider('ant','anthropic',first),provider('resp','responses',second)]});
  fixture('settings',{default_provider:'ant',default_model:first});
  fixture('memory_settings',{version:1,auto_enabled:false,semantic_enabled:false});
  server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--worker',path.join(__dirname,'effort_fake_worker.py'),'--idle-seconds','0'],{windowsHide:true,stdio:['ignore','ignore','pipe']});
  let stderr='';server.stderr.on('data',c=>stderr+=c);
  for(let i=0;i<120;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{await wait(100);}}
  assert(session,stderr);base='http://127.0.0.1:'+session.port;
  const add=async name=>{const dir=path.join(data,name);fs.mkdirSync(dir);return (await api('/api/projects',{name,path:dir})).project.id;};
  const a=await add('草稿甲'),b=await add('草稿乙');
  const c=await add('旧档位'),team=await add('托管草稿');
  await api('/api/draft',{project_id:c,chat_key:'new',text:'原文保留',
    settings:{provider:'ant',model:first,effort:'unavailable'}});
  await api('/api/draft',{project_id:team,chat_key:'new',text:'本轮负责人',
    settings:{provider:'ant',model:first,team_selection:{mode:'auto'},team_effort:'high'}});
  const chat=(await api('/api/chats',{project_id:a,provider:'ant',model:first,title:'原会话'})).chat.id;
  const draft=async (project,key='new')=>(await api('/api/drafts')).drafts.find(r=>r.project_id===project&&r.chat_key===key);
  browser=await chromium.launch({channel:'msedge',headless:true});
  let p=await open(chat);
  await p.fill('#promptInput','原会话草稿');
  await p.evaluate(()=>{composerDraft().questionId='q-123';saveComposerDraft();});
  await p.selectOption('#effortSelect','low');
  await p.waitForFunction(()=>state.chat.effort==='low');
  await p.evaluate(()=>newChat());
  await p.evaluate(id=>changeModel('resp',id),second);
  await p.selectOption('#effortSelect','high');
  await p.fill('#promptInput','新会话草稿 A');
  await p.evaluate(id=>chooseProject(id),b);
  await p.evaluate(id=>changeModel('ant',id),first);
  await p.selectOption('#effortSelect','medium');
  await p.evaluate(()=>syncDrafts());
  assert.equal((await draft(b)).settings.effort,'medium','explicit choice before typing');
  await p.fill('#promptInput','另一项目草稿 B');
  await p.evaluate(id=>chooseProject(id),a);
  await expectDraft(p,'新会话草稿 A','resp',second,'high');
  // Settings-only change must sync without another keystroke.
  await p.selectOption('#effortSelect','xhigh');
  await p.locator('#draftStatus',{hasText:'草稿已保存'}).waitFor();
  assert.equal((await draft(a)).settings.effort,'xhigh');
  assert.equal((await draft(a,chat)).settings.question_id,'q-123');
  assert.equal((await draft(b)).settings.effort,'medium');
  await p.context().close();

  p=await open(chat,{hideSource:true});
  await expectDraft(p,'原会话草稿','ant',first,'low');
  assert.equal(await p.evaluate(()=>composerDraft().questionId),'q-123');
  assert.match(await p.locator('#attachmentHint').innerText(),/提问已变化/);
  assert(await p.locator('#sendMessage').isDisabled());
  await p.locator('#promptInput').press('Enter');
  assert.equal(sends.length,0);
  await p.evaluate(()=>newChat());
  assert.equal(await p.evaluate(()=>state.provider),'resp');
  assert.match(await p.locator('#attachmentHint').innerText(),/原来源.*不可用/);
  assert(await p.locator('#sendMessage').isDisabled());
  await p.evaluate(()=>bootstrap());
  assert.equal(await p.evaluate(()=>state.provider),'resp');
  await p.screenshot({path:path.join(out,'missing-source.png')});
  await p.context().close();

  p=await open(chat);
  await p.evaluate(id=>chooseProject(id),team);
  assert.equal(await p.evaluate(()=>composerMode()),'team');
  assert.equal(await p.inputValue('#effortSelect'),'high');
  assert.equal(await p.evaluate(()=>MWTeam.sendField().team_effort),'high');
  await p.evaluate(id=>chooseProject(id),c);
  await p.waitForFunction(()=>$('attachmentHint').textContent.includes('推理强度已不可用'));
  assert.equal(await p.inputValue('#effortSelect'),'unavailable');
  assert(await p.locator('#sendMessage').isDisabled());
  await p.selectOption('#effortSelect','');
  assert(await p.locator('#sendMessage').isEnabled());
  assert.equal(await p.inputValue('#promptInput'),'原文保留');
  await p.evaluate(id=>chooseProject(id),b);
  await expectDraft(p,'另一项目草稿 B','ant',first,'medium');
  await p.evaluate(id=>chooseProject(id),a);
  await expectDraft(p,'新会话草稿 A','resp',second,'xhigh');
  await p.click('#protectInput');
  await p.locator('#promptInput').press('End');await p.locator('#promptInput').press('Enter');
  assert.equal(await p.inputValue('#promptInput'),'新会话草稿 A\n');
  let dialogs=0;
  p.once('dialog',async d=>{dialogs++;await d.dismiss();});
  await p.click('#sendMessage');assert.equal(dialogs,1);assert.equal(sends.length,0);
  await p.evaluate(()=>syncDrafts());
  await p.reload();await p.waitForFunction(()=>state.project?.name==='草稿甲');
  await expectDraft(p,'新会话草稿 A\n','resp',second,'xhigh');
  assert.equal(await p.locator('#protectInput').getAttribute('aria-pressed'),'true');
  await p.screenshot({path:path.join(out,'protected-draft.png')});
  await p.locator('#promptInput').evaluate(n=>{
    n.dispatchEvent(new CompositionEvent('compositionstart',{data:'あ'}));
    n.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',ctrlKey:true,bubbles:true}));
    n.dispatchEvent(new CompositionEvent('compositionend',{data:'あ'}));
    n.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',ctrlKey:true,bubbles:true}));
  });
  await wait(120);assert.equal(sends.length,0);
  await p.locator('#promptInput').evaluate(n=>{
    for(let i=0;i<2;i++)n.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',ctrlKey:true,bubbles:true}));
  });
  await p.waitForFunction(()=>state.chat?.messages?.some(m=>m.content.includes('离线：已收到'))&&!state.runs.size);
  assert.equal(sends.length,1);assert.deepEqual([sends[0].provider,sends[0].model,sends[0].effort],['resp',second,'xhigh']);
  await p.evaluate(()=>syncDrafts());assert.equal(await draft(a),undefined);
  assert.equal((await draft(b)).text,'另一项目草稿 B');
  await p.click('#protectInput');await p.fill('#promptInput','正常发送');
  await p.locator('#promptInput').evaluate(n=>{
    for(const extra of [{isComposing:true},{keyCode:229},{repeat:true}])n.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true,...extra}));
  });
  await wait(100);assert.equal(sends.length,1);
  await p.locator('#promptInput').press('Enter');
  await p.waitForFunction(()=>state.chat.messages.filter(m=>m.role==='assistant').length===2&&!state.runs.size);
  assert.equal(sends.length,2);
  await p.click('#protectInput');await p.fill('#promptInput','点击确认发送');
  p.once('dialog',async d=>{dialogs++;await d.accept();});
  await p.click('#sendMessage');
  await p.waitForFunction(()=>state.chat.messages.filter(m=>m.role==='assistant').length===3&&!state.runs.size);
  assert.equal(dialogs,2);assert.equal(sends.length,3);assert.deepEqual(errors,[]);
  const records=path.join(data,'effort-requests.jsonl');
  const receipts=fs.readFileSync(records,'utf8').trim().split('\n').map(JSON.parse);
  assert.equal(receipts.length,3);
  assert.deepEqual(receipts[0],{provider:'resp',model:second,effort:'xhigh'});
  fs.copyFileSync(records,path.join(out,'effort-requests.jsonl'));
  console.log('composer_preferences_http_ui OK: project/chat isolation, settings before typing, question ID, team effort, missing source or effort, fresh context, protected reload, IME, cancelled and confirmed click, single send and normal Enter');
}
main().catch(e=>{console.error(e);process.exitCode=1;}).finally(async()=>{
  if(browser)await browser.close();
  if(server){try{await api('/api/shutdown',{});}catch{}for(let i=0;i<30&&server.exitCode===null;i++)await wait(100);if(server.exitCode===null)server.kill();}
  for(const dir of [data,data+'-workspaces']){
    if(!fs.existsSync(dir))continue;
    const target=fs.realpathSync(dir);
    assert.equal(path.dirname(target),fs.realpathSync(out));
    assert.match(path.basename(target),/^fixture-[a-zA-Z0-9]{6}(-workspaces)?$/);
    fs.rmSync(target,{recursive:true,force:true,maxRetries:5});
  }
});
