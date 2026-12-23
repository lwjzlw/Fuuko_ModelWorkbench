// Offline persisted parent/child UI check; seeds synthetic records, no model API.
const env=require('./browser_env.cjs');const {chromium}=env.loadPlaywright();
const fs=require('fs'),path=require('path'),cp=require('child_process'),assert=require('assert'),http=require('http');
const app=path.resolve(__dirname,'..'),evidenceDir=env.outputDir('delegation');
const data=path.join(evidenceDir,'ui-data-'+Date.now()),project=path.join(evidenceDir,'project');
fs.mkdirSync(data,{recursive:true});fs.mkdirSync(project,{recursive:true});
const python=env.pythonExe(),wait=ms=>new Promise(r=>setTimeout(r,ms));
let server,browser,modelServer,session;
const evidence={data,checks:[],errors:[],modelRequests:0,passed:false};
(async()=>{
  // The offline catalog must pass the same model picker filter as a normal source.
  const models=[{id:'gpt-6.2-astra',family:'Fixture',tier:'flagship',capabilities:['text','tools'],verified:true}];
  modelServer=http.createServer((req,res)=>{if(req.method!=='GET')evidence.modelRequests++;res.setHeader('Content-Type','application/json');res.end(JSON.stringify({data:models}));});
  await new Promise(r=>modelServer.listen(0,'127.0.0.1',r));
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'fixture',label:'离线测试来源',vendor:'Synthetic',base_url:'http://127.0.0.1:'+modelServer.address().port+'/v1',protocol:'chat_completions',model:models[0].id,auth:{mode:'none'},models}]}));
  fs.writeFileSync(path.join(data,'settings.json'),JSON.stringify({default_provider:'fixture',default_model:models[0].id}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false,idle_seconds:90,daily_calls:12}));
  const seed=String.raw`
import json,pathlib,sys
sys.path.insert(0,sys.argv[1])
import mw_paths
from store import Store
from delegation import DelegationService,checked_arguments
s=Store(sys.argv[2]); p=s.add_project('子代理离线验收',sys.argv[3])
model=sys.argv[4]
c=s.create_chat(p['id'],'fixture',model,title='父任务验收')
s.add_message(c['id'],'user','检查明确材料','fixture',model)
m=s.add_message(c['id'],'assistant','父任务已取得子结果，仍待核验。','fixture',model)
d=DelegationService(sys.argv[2])
r,_=d.store.prepare({'run_id':'synthetic-parent','chat_id':c['id'],'project_id':p['id'],'message_id':m['id'],
 'provider':'fixture','model':model,'mode':'full','depth':0,'max_steps':40,'current_step':1,'endpoint_fingerprint':'synthetic'},
 'synthetic-call',checked_arguments({'task':'核对指定测试材料','context':'EXPLICIT_CONTEXT','max_steps':3}))
child=s.create_chat(p['id'],'fixture',model,title='子任务验收',origin='delegation')
s.add_message(child['id'],'user','父任务委派：核对指定测试材料','fixture',model)
cm=s.add_message(child['id'],'assistant','合成子结果：已读取两项材料。','fixture',model)
d.store.attach(r['id'],r['generation'],{'run_id':r['child_run_id'],'chat_id':child['id'],'message_id':cm['id']})
d.store.finish(r['id'],r['generation'],'returned','合成子结果：已读取两项材料。',{'steps':2,'usage':None},stop_reason='returned')
d.mark_delivered(r['id'],'synthetic-parent')
print(json.dumps({'project_id':p['id'],'parent_chat':c['id'],'child_chat':child['id']}))
`;
  const ids=JSON.parse(cp.execFileSync(python,['-X','utf8','-B','-c',seed,app,data,project,models[0].id],{encoding:'utf8',windowsHide:true}));
  server=cp.spawn(python,['-X','utf8','-B',path.join(app,'server.py'),'--data-dir',data,'--worker',path.join(__dirname,'ui_fake_worker.py'),'--idle-seconds','0'],{windowsHide:true,stdio:['ignore','ignore','pipe']});
  let stderr='';server.stderr.on('data',s=>stderr+=s);
  for(let i=0;i<80;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await wait(150);}
  if(!session)throw Error('synthetic server not ready: '+stderr);
  browser=await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true});
  const page=await browser.newPage({viewport:{width:1280,height:800},deviceScaleFactor:1});
  page.on('pageerror',e=>evidence.errors.push(e.message));
  page.on('response',response=>{
    const route=new URL(response.url()).pathname;
    if(route.startsWith('/api/')&&response.status()>=400)evidence.errors.push(route+' HTTP '+response.status());
  });
  await page.goto('http://127.0.0.1:'+session.port+'/#token='+session.token);
  const projectBranch=page.locator(`.project-branch[data-project-id="${ids.project_id}"]`);
  await projectBranch.locator('.project-tree-select').filter({hasText:'子代理离线验收'}).click();
  // Recent sessions repeats human chats; exercise the project-tree entry explicitly.
  await projectBranch.locator('.chat-select').filter({hasText:'父任务验收'}).click();
  await page.waitForFunction(id=>state.chat?.id===id,ids.parent_chat);
  const agents=page.locator('#messageList .agent-groups');
  const row=agents.locator('.agent-row[data-kind="delegation"]');
  const inspector=page.locator('#agentInspector'),archive=inspector.locator('.agent-archive');
  const manager=page.locator('#delegationPanel'),trigger=page.locator('#openDelegations');
  async function expandReturned(){
    await agents.locator('.agent-heading').waitFor();
    assert.equal(await agents.count(),1);
    assert.equal(await agents.evaluate(n=>n.open),false);
    assert.equal(await agents.locator('.agent-total').textContent(),'1');
    await agents.locator('.agent-heading').click();
    await row.waitFor();
    assert.equal(await row.count(),1);
    assert.equal(await row.locator('.agent-name').textContent(),'核对指定测试材料');
    assert.equal(await row.locator('.agent-status').textContent(),'已返回，待核验');
  }
  await expandReturned();
  assert.equal(await page.locator('#messageList .delegation-chip,#messageList .delegation-card').count(),0);
  assert.equal(await inspector.isHidden(),true);
  assert.equal(await page.locator('#delegationPanel').isHidden(),true);
  assert.equal(await page.locator('#openDelegations').isVisible(),true);
  assert.equal(await page.locator('#delegationCount').textContent(),'1');
  assert.equal(await page.locator('.chat-select').filter({hasText:'子任务验收'}).count(),0);
  evidence.checks.push('one returned delegation in the folded agent list, no duplicate chip or sidebar chat; topbar counts 1');
  await row.click();
  await archive.locator('.delegation-message.reply').waitFor();
  assert.equal(await inspector.locator('.agent-status').textContent(),'已返回，待核验');
  assert((await archive.textContent()).includes('合成子结果：已读取两项材料。'));
  assert.equal(await archive.locator('.delegation-open').textContent(),'单独打开');
  assert.equal(await manager.isHidden(),true);
  await checkDock(page,'#agentInspector');
  await page.keyboard.press('Escape');
  await inspector.waitFor({state:'hidden'});
  assert.equal(await row.evaluate(n=>n===document.activeElement),true);
  evidence.checks.push('delegation row opens its archive beside the conversation and Escape restores focus');
  await trigger.click();
  await manager.locator('.delegation-row').click();
  await page.locator('#delegationPanel .delegation-body .delegation-message.reply').waitFor();
  assert.equal(await page.locator('#delegationPanel .delegation-row').count(),1);
  assert((await page.locator('#delegationPanel .delegation-status').textContent()).includes('已返回，待核验'));
  assert((await page.locator('#delegationPanel .delegation-body').textContent()).includes('合成子结果：已读取两项材料。'));
  assert.equal(await page.locator('#delegationPanel .delegation-body .delegation-open').textContent(),'单独打开');
  await checkDock(page,'#delegationPanel');
  evidence.checks.push('topbar opens the management panel beside the conversation and expands the same child');
  await page.keyboard.press('Escape');
  assert.equal(await page.locator('#delegationPanel').isHidden(),true);
  await page.locator('#openDelegations').click();
  assert.equal(await page.locator('#delegationPanel').isVisible(),true);
  await env.menuClick(page,'#openMemories');
  await page.locator('#memoryPanel').waitFor();
  assert.equal(await page.locator('#delegationPanel').isHidden(),true);
  await row.click();
  assert.equal(await page.locator('#memoryPanel').isHidden(),true);
  await archive.locator('.delegation-message.reply').waitFor();
  assert.equal(await manager.isHidden(),true);
  evidence.checks.push('Escape closes management; opening memories closes management and opening the inspector closes memories');
  for(const [selector,panel,activate] of [
    ['agent-row',inspector,()=>row.click()],
    ['openDelegations',manager,()=>trigger.press('Enter')]
  ]){
    await env.menuClick(page,'#openMemories');
    await page.locator('#memoryPanel').waitFor();
    await inspector.waitFor({state:'hidden'});
    await manager.waitFor({state:'hidden'});
    const draft='unsaved memory fixture '+selector;
    await page.locator('#memoryEditor').fill(draft);
    const prompts=[];
    page.once('dialog',async dialog=>{prompts.push(dialog.message());await dialog.dismiss();});
    await activate();
    assert.equal(prompts.length,1,selector+' should ask once before discarding the draft');
    assert.equal(await page.locator('#memoryPanel').isVisible(),true);
    assert.equal(await manager.isHidden(),true);
    assert.equal(await inspector.isHidden(),true);
    assert.equal(await page.locator('#memoryEditor').inputValue(),draft);
    assert.equal(await page.evaluate(()=>state.memoryDirty),true);
    assert.equal(await page.evaluate(()=>state.memoryDrafts.get(draftKey())),draft);
    page.once('dialog',async dialog=>{prompts.push(dialog.message());await dialog.accept();});
    await activate();
    assert.equal(prompts.length,2,selector+' should allow an explicit discard');
    assert.equal(await page.locator('#memoryPanel').isHidden(),true);
    await panel.waitFor();
    assert.equal(await (panel===manager?inspector:manager).isHidden(),true);
    assert.equal(await page.evaluate(()=>state.memoryDirty),false);
  }
  evidence.checks.push('row by mouse and topbar by keyboard preserve dirty memory/current panel on cancelled discard; explicit discard switches panels');
  await manager.locator('.delegation-body .delegation-message.reply').waitFor();
  await checkDelegationRefresh(page,ids,evidence);
  await page.reload();
  await page.waitForFunction(id=>state.chat?.id===id,ids.parent_chat);
  await expandReturned();
  evidence.checks.push('parent-child link and returned status survive full page reload');
  await row.click();
  await archive.locator('.delegation-open').waitFor();
  await page.screenshot({path:path.join(evidenceDir,'parent.png'),animations:'disabled'});
  await archive.locator('.delegation-open').click();
  await page.waitForFunction(id=>state.chat?.id===id,ids.child_chat);
  await inspector.waitFor({state:'hidden'});
  await page.getByRole('button',{name:'返回父对话',exact:true}).waitFor();
  assert.equal(await page.locator('#promptInput').isDisabled(),true);
  assert.equal(await page.locator('#sendMessage').isDisabled(),true);
  assert((await page.locator('#messageList').textContent()).includes('合成子结果：已读取两项材料。'));
  assert((await page.locator('#promptInput').getAttribute('placeholder')).includes('回父对话'));
  evidence.checks.push('child public archive opens with explicit parent link and read-only composer');
  await page.reload();
  await page.waitForFunction(id=>state.chat?.id===id,ids.child_chat);
  await page.getByRole('button',{name:'返回父对话',exact:true}).waitFor();
  assert.equal(await page.locator('#promptInput').isDisabled(),true);
  evidence.checks.push('child origin and read-only state survive reload');
  await page.screenshot({path:path.join(evidenceDir,'child.png'),animations:'disabled'});
  await page.getByRole('button',{name:'返回父对话',exact:true}).click();
  await page.waitForFunction(id=>state.chat?.id===id,ids.parent_chat);
  assert.equal(await page.locator('#promptInput').isDisabled(),false);
  await page.locator('#promptInput').fill('父任务后续草稿');
  assert.equal(await page.locator('#promptInput').inputValue(),'父任务后续草稿');
  evidence.checks.push('returning to parent restores editable composer');
  assert.deepEqual(evidence.errors,[]);assert.equal(evidence.modelRequests,0);
  evidence.checks.push('no browser exception and no model generation request');
  evidence.passed=true;
})().catch(e=>{evidence.error=String(e&&e.stack||e);}).finally(async()=>{
  try{await browser?.close();}catch{}
  if(server&&server.exitCode===null){const exited=new Promise(r=>server.once('exit',r));server.kill();await Promise.race([exited,wait(5000)]);}
  if(modelServer)await new Promise(r=>modelServer.close(r));
  fs.writeFileSync(path.join(evidenceDir,'delegation-receipt.json'),JSON.stringify(evidence,null,2));
  console.log(JSON.stringify(evidence,null,2));process.exit(evidence.passed?0:1);
});

async function checkDock(page,selector){
  const layout=await page.locator(selector).evaluate(async node=>{
    await Promise.all(node.getAnimations().map(a=>a.finished));
    const panel=node.getBoundingClientRect(),main=document.querySelector('.main-shell').getBoundingClientRect();
    return {panelRight:Math.round(panel.right),width:innerWidth,mainRight:Math.round(main.right),panelLeft:Math.round(panel.left)};
  });
  assert.equal(layout.panelRight,layout.width);
  assert(layout.mainRight<=layout.panelLeft+1,JSON.stringify(layout));
}

// Exercise the actual page renderer against controlled asynchronous responses. All fixtures
// remain on this synthetic page; the original API is restored before navigation/reload tests.
async function checkDelegationRefresh(page,ids,evidence){
  await page.evaluate(async ids=>{
    const archive=await api('/api/chat?'+new URLSearchParams({id:ids.child_chat}));
    const f=window.delegationFixture={originalApi:api,savedChat:state.chat,rows:structuredClone(state.chat.delegations),archive,reads:0,archivePending:[],delegationPending:[]};
    f.archive.chat.messages.at(-1).tools=[{call_id:'inline-tool',name:'read_file',status:'complete',arguments:{path:'fixture.txt'},result:{text:'first evidence'}}];
    api=async(path,body)=>{
      if(path.startsWith('/api/delegations?')){
        if(f.deferDelegations)return new Promise(resolve=>f.delegationPending.push(resolve));
        return {delegations:structuredClone(f.rows)};
      }
      if(path==='/api/chat?'+new URLSearchParams({id:ids.child_chat})){
        f.reads++;
        if(f.deferArchive)return new Promise(resolve=>f.archivePending.push(resolve));
        return structuredClone(f.archive);
      }
      return f.originalApi(path,body);
    };
    f.rows[0].updated_at='fixture-1';await refreshDelegations(state.chat.id);
  },ids);
  await page.locator('.delegation-body .tool-details').waitFor();
  await page.locator('.delegation-message.task > summary').click();
  await page.locator('.delegation-body .tool-details > summary').click();
  // The heading now carries file-reference buttons; click the sequence number, not the middle of the row.
  await page.locator('.delegation-body .tool-entry > summary .tool-seq').click();
  await page.waitForFunction(()=>document.querySelector('.delegation-body .tool-value[data-kind="result"]'));
  const unchanged=await page.evaluate(async()=>{
    const f=delegationFixture,task=document.querySelector('.delegation-message.task'),tool=document.querySelector('.delegation-body .tool-entry'),result=tool.querySelector('[data-kind="result"]');
    result.open=false;const before=f.reads;
    await refreshDelegations(state.chat.id);
    // A terminal chat reload uses a new object but should retain the same evidence nodes.
    state.chat=structuredClone(state.chat);renderMessages();
    return {sameTask:task===document.querySelector('.delegation-message.task'),sameTool:tool===document.querySelector('.delegation-body .tool-entry'),taskOpen:task.open,toolOpen:tool.open,resultClosed:!result.open,readsBefore:before,readsAfter:f.reads};
  });
  assert.deepEqual(unchanged,{sameTask:true,sameTool:true,taskOpen:true,toolOpen:true,resultClosed:true,readsBefore:1,readsAfter:1});
  evidence.checks.push('unchanged returned child keeps task/tool/value expansion and DOM nodes, including parent redraw, with no duplicate archive request');

  await page.evaluate(async()=>{const f=delegationFixture;f.rows[0].status='running';f.rows[0].updated_at='fixture-2';f.archive.chat.messages.at(-1).content='live evidence one';await refreshDelegations(state.chat.id);});
  await page.waitForFunction(()=>document.querySelector('#delegationPanel .delegation-message.reply .message-content').textContent.includes('live evidence one'));
  assert.equal(await page.locator('#messageList .agent-row[data-kind="delegation"] .agent-status').textContent(),'执行中');
  await page.evaluate(async()=>{
    const f=delegationFixture;f.liveTask=document.querySelector('.delegation-message.task');f.liveTool=document.querySelector('.delegation-body .tool-entry');
    f.archive.chat.messages.at(-1).content='live evidence two';f.archive.chat.messages.at(-1).tools[0].result.text='updated evidence';
    await refreshDelegations(state.chat.id);
  });
  await page.waitForFunction(()=>document.querySelector('#delegationPanel .delegation-message.reply .message-content').textContent.includes('live evidence two'));
  assert.deepEqual(await page.evaluate(()=>({sameTask:delegationFixture.liveTask===document.querySelector('.delegation-message.task'),sameTool:delegationFixture.liveTool===document.querySelector('.delegation-body .tool-entry'),taskOpen:delegationFixture.liveTask.open,toolOpen:delegationFixture.liveTool.open,resultClosed:!delegationFixture.liveTool.querySelector('[data-kind="result"]').open,text:delegationFixture.liveTool.querySelector('.tool-result').textContent})),{sameTask:true,sameTool:true,taskOpen:true,toolOpen:true,resultClosed:true,text:'{\n  "text": "updated evidence"\n}'});
  evidence.checks.push('running child archive still updates without lifecycle timestamp changes and preserves internal disclosure choices');

  const inFlight=await page.evaluate(async()=>{
    const f=delegationFixture;f.deferArchive=true;await refreshDelegations(state.chat.id);const before=f.reads;
    await refreshDelegations(state.chat.id);return {pending:f.archivePending.length,before,after:f.reads};
  });
  assert.equal(inFlight.pending,1);assert.equal(inFlight.before,inFlight.after);
  await page.evaluate(async()=>{
    const f=delegationFixture;f.rows[0].status='returned';f.rows[0].updated_at='fixture-3';await refreshDelegations(state.chat.id);
    const newest=structuredClone(f.archive);newest.chat.messages.at(-1).content='new completed evidence';f.archivePending[1](newest);
  });
  await page.waitForFunction(()=>document.querySelector('.delegation-message.reply .message-content').textContent.includes('new completed evidence'));
  await page.evaluate(()=>{const f=delegationFixture,old=structuredClone(f.archive);old.chat.messages.at(-1).content='STALE running archive';f.archivePending[0](old);f.deferArchive=false;});
  assert((await page.locator('.delegation-message.reply .message-content').textContent()).includes('new completed evidence'));
  evidence.checks.push('same-version archive requests coalesce; old running archive cannot replace a newer completed archive');

  const reversed=await page.evaluate(async()=>{
    const f=delegationFixture;f.deferDelegations=true;
    const first=refreshDelegations(state.chat.id),second=refreshDelegations(state.chat.id);
    f.delegationPending[1]({delegations:structuredClone(f.rows)});await second;
    const stale=structuredClone(f.rows);stale[0].status='running';f.delegationPending[0]({delegations:stale});await first;
    return state.chat.delegations[0].status;
  });
  assert.equal(reversed,'returned');
  const terminal=await page.evaluate(async()=>{
    const f=delegationFixture,pending=refreshDelegations(state.chat.id);
    state.chat=structuredClone(state.chat);renderMessages();
    const stale=structuredClone(f.rows);stale[0].status='running';f.delegationPending[2]({delegations:stale});await pending;
    return state.chat.delegations[0].status;
  });
  assert.equal(terminal,'returned');
  assert.equal(await page.locator('#messageList .agent-row[data-kind="delegation"] .agent-status').textContent(),'已返回，待核验');
  evidence.checks.push('out-of-order delegation responses and a response from before terminal chat replacement cannot regress final state');

  const versionGuard=await page.evaluate(async()=>{
    const f=delegationFixture,pending=refreshDelegations(state.chat.id);state.chatVersion++;
    const stale=structuredClone(f.rows);stale[0].status='running';f.delegationPending[3]({delegations:stale});await pending;f.deferDelegations=false;
    return state.chat.delegations[0].status;
  });
  assert.equal(versionGuard,'returned');
  await page.evaluate(async()=>{
    const f=delegationFixture;f.rows[0].status='running';f.rows[0].updated_at='fixture-4';f.deferArchive=true;
    await refreshDelegations(state.chat.id);f.detachedBody=document.querySelector('.delegation-body');f.detachedHTML=f.detachedBody.innerHTML;
    state.chat={...state.chat,id:'other-chat-fixture',messages:[],delegations:[]};state.chatVersion++;renderMessages();
    const stale=structuredClone(f.archive);stale.chat.messages.at(-1).content='STALE after navigation';f.archivePending[2](stale);
  });
  assert.deepEqual(await page.evaluate(()=>({empty:!document.querySelector('.delegation-card'),unchanged:delegationFixture.detachedBody.innerHTML===delegationFixture.detachedHTML})),{empty:true,unchanged:true});
  evidence.checks.push('chat navigation/version invalidates pending status and archive responses, including detached cards');
  await page.evaluate(()=>{const f=delegationFixture;api=f.originalApi;state.chat=f.savedChat;state.chatVersion++;renderMessages();delete window.delegationFixture;});
}
