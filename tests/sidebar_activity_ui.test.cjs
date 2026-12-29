// Real Edge, loopback server, synthetic DB. No provider calls or real user data.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),os=require('os'),path=require('path'),cp=require('child_process'),assert=require('assert');
const root=path.resolve(__dirname,'..'),data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-activity-ui-'));
const output=env.outputDir('sidebar-activity'),delay=ms=>new Promise(r=>setTimeout(r,ms));
let server,browser,session,base,page;const errors=[];
async function api(route,body){
  const r=await fetch(base+route,{method:body?'POST':'GET',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});
  const value=await r.json();assert.equal(r.status,200,JSON.stringify(value));return value;
}
function finish(id,text='已完成'){
  cp.execFileSync(env.pythonExe(),['-B','-X','utf8','-c',
    "import sys,mw_paths;from store import Store;s=Store(sys.argv[1]);m=s.add_message(sys.argv[2],'assistant','',status='pending');s.update_message(m['id'],content=sys.argv[3],status='complete')",
    data,id,text],{cwd:root,windowsHide:true});
}
async function main(){
  const selection={provider:'fixture',model:'gpt-6.2-astra'};
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{
    id:'fixture',label:'本机测试',vendor:'Synthetic',protocol:'chat_completions',base_url:'http://127.0.0.1:1/v1',
    model:selection.model,auth:{mode:'none'},models:[{id:selection.model,capabilities:['text','tools'],verified:true}]}]}));
  fs.writeFileSync(path.join(data,'settings.json'),JSON.stringify({default_provider:'fixture',default_model:selection.model}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false}));
  server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--idle-seconds','0'],
      {windowsHide:true,env:{...process.env,MODELWORKBENCH_AGY_CLI:'0'},stdio:['ignore','ignore','pipe']});
  let stderr='';server.stderr.on('data',b=>stderr+=b);
  for(let i=0;i<100;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await delay(100);}
  assert(session,stderr);base='http://127.0.0.1:'+session.port;
  async function add(name){
    const folder=path.join(data,name);fs.mkdirSync(folder);
    return (await api('/api/projects',{name,path:folder})).project;
  }
  const a=await add('图像与插画'),b=await add('工作台设计');
  async function chat(p,title,subagent=false){
    return (await api('/api/chats',{...selection,project_id:p.id,title,subagent})).chat;
  }
  const one=await chat(a,'整理画册的批注'),two=await chat(b,'窄屏布局和对比度'),aux=await chat(a,'受本人授权 · 复核',true);
  const pin=await chat(b,'桌面交互笔记');
  await api('/api/chat/sidebar',{id:pin.id,action:'pin'});
  finish(aux.id);finish(two.id,'对比度已检查');finish(one.id,'画册批注已整理');
  browser=await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true});
  page=await browser.newPage({viewport:{width:1300,height:820}});page.setDefaultTimeout(6500);
  page.on('pageerror',e=>errors.push(e.message));
  await page.goto(base+'/#token='+session.token);
  const branch=p=>page.locator('.project-branch[data-project-id="'+p.id+'"]');
  const row=(scope,c)=>page.locator(scope+' .chat-row[data-chat-id="'+c.id+'"]');
  const ready=c=>row('.unread-group',c);
  const refresh=()=>page.evaluate(()=>refreshActiveRuns());
  await ready(one).waitFor();
  await branch(a).locator('.project-tree-select').click();
  await row('.project-branch',one).waitFor();
  assert.equal(await page.locator('.unread-group .chat-row').count(),2);
  assert.equal(await page.locator('.pinned-group .chat-row').count(),1);
  assert.equal(await page.locator('#chatList [data-chat-id="'+aux.id+'"]').count(),0);
  await page.screenshot({path:path.join(output,'unread.png')});
  await page.locator('#sidebarViewRecent').click();
  await row('.recent-group',one).locator('.unread-dot').waitFor();
  await page.locator('#sidebarViewProjects').click();
  await branch(a).locator('.project-more').click();
  await page.getByRole('button',{name:'辅助会话与子代理'}).click();
  await page.locator('.agent-item').getByText(aux.title).waitFor();
  await delay(220);await page.screenshot({path:path.join(output,'agents.png')});
  await page.locator('.agent-item').getByRole('button',{name:'移回主列表'}).click();
  await page.locator('.auxiliary-dialog .aux-none').waitFor();
  assert.equal((await api('/api/chat?id='+aux.id)).chat.subagent,'');
  await page.keyboard.press('Escape');
  // A brief detour does not dismiss a reply. A focused view of the final message does.
  await ready(one).locator('.chat-select').click();
  await page.waitForFunction(id=>state.chat?.id===id,one.id);
  await ready(two).locator('.chat-select').click();
  await ready(two).waitFor({state:'detached'});
  await ready(one).waitFor();
  await ready(one).locator('.chat-select').click();
  await ready(one).waitFor({state:'detached'});
  assert.deepEqual((await api('/api/runs/active?sidebar=1')).sidebar.items.map(i=>i.id),[pin.id]);
  // Remote completion below a reader's scroll position stays unread.
  await page.evaluate(()=>{follow.on=false;});
  finish(one.id,'分行说明\n\n'.repeat(56));await refresh();
  await ready(one).waitFor();await delay(1100);
  await ready(one).waitFor();
  await page.evaluate(()=>scrollBottom(true));
  await ready(one).waitFor({state:'detached'});
  // Simulate a background native window that still paints a visible WebView.
  await page.evaluate(()=>{document.hasFocus=()=>false;});
  finish(one.id,'窗口仍在后台');await refresh();
  await ready(one).waitFor();await delay(1050);
  assert.equal(await ready(one).count(),1);
  await page.evaluate(()=>{delete document.hasFocus;window.dispatchEvent(new Event('focus'));});
  await ready(one).waitFor({state:'detached'});
  await row('.project-branch',one).locator('.chat-menu').click();
  await page.getByRole('button',{name:'置顶会话',exact:true}).click();
  await row('.pinned-group',one).waitFor();
  await page.locator('#promptInput').fill('未发送的草稿');
  const src=row('.project-branch',one).locator('.chat-select');
  const dest=branch(b).locator('.project-tree-select');
  await src.dragTo(dest);
  await page.waitForFunction(id=>state.project?.id===id,b.id);
  await row('.project-branch',one).waitFor();
  assert.equal(await page.evaluate(()=>state.chat.id),one.id);
  assert.equal(await page.locator('#promptInput').inputValue(),'未发送的草稿');
  const draft=(await api('/api/drafts')).drafts.find(x=>x.chat_key===one.id);
  assert.equal(draft.project_id,b.id);assert.equal(draft.text,'未发送的草稿');
  assert.equal((await api('/api/chat?id='+one.id)).chat.project_id,b.id);
  await page.screenshot({path:path.join(output,'after-move.png')});
  await page.reload();await row('.pinned-group',one).waitFor();
  assert.equal(await page.locator('#promptInput').inputValue(),'未发送的草稿');
  await row('.pinned-group',one).locator('.chat-menu').click();
  await page.getByRole('button',{name:'取消置顶',exact:true}).click();
  await row('.pinned-group',one).waitFor({state:'detached'});
  await page.setViewportSize({width:520,height:780});
  await page.locator('#toggleSidebar').click();
  await row('.pinned-group',pin).locator('.chat-menu').click();
  await page.getByRole('button',{name:'移动到项目',exact:true}).click();
  const picker=page.locator('.sidebar-picker');
  await picker.getByText(a.name,{exact:true}).waitFor();
  assert(await picker.evaluate(d=>d.scrollWidth<=d.clientWidth+1));
  await delay(220);await page.screenshot({path:path.join(output,'move-narrow.png')});
  await picker.getByText(a.name,{exact:true}).click();
  await page.waitForFunction(id=>document.querySelector('.pinned-group .chat-row').dataset.projectId===id,a.id);
  assert(await page.locator('#errorBanner').isHidden());
  assert.deepEqual(errors,[]);console.log('sidebar_activity_ui OK');
}
main().catch(async e=>{
  if(page){
    console.error(await page.evaluate(()=>({focus:document.hasFocus(),error:document.querySelector('#errorText')?.textContent,
      visible:document.querySelector('#chatList')?.innerText,project:state.project?.name,chat:state.chat?.title})).catch(()=>null));
    await page.screenshot({path:path.join(output,'failure.png')}).catch(()=>{});
  }
  console.error(e,errors);process.exitCode=1;
}).finally(async()=>{
  if(browser)await browser.close();
  if(server){
    try{await api('/api/shutdown',{});}catch{}
    for(let i=0;i<30&&server.exitCode===null;i++)await delay(100);
    if(server.exitCode===null)server.kill();
    await delay(250);
  }
  const resolved=path.resolve(data);
  if(path.dirname(resolved)===path.resolve(os.tmpdir())&&path.basename(resolved).startsWith('mw-activity-ui-'))
    fs.rmSync(resolved,{recursive:true,force:true,maxRetries:3});
});
