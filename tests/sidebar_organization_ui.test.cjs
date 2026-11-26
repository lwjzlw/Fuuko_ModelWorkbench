// Sidebar checks with synthetic isolated data; no model requests.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),os=require('os'),path=require('path'),cp=require('child_process'),assert=require('assert');
const root=path.resolve(__dirname,'..'),data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-sidebar-ui-'));
const output=env.outputDir('sidebar-organization'),delay=ms=>new Promise(r=>setTimeout(r,ms));
let server,browser,session,base;const errors=[];
async function api(route,body){const r=await fetch(base+route,{method:body?'POST':'GET',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});const v=await r.json();assert.equal(r.status,200,JSON.stringify(v));return v;}
async function main(){
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'fixture',label:'离线来源',protocol:'chat_completions',base_url:'https://synthetic.invalid',model:'fixture-model',auth:{mode:'none'},models:['fixture-model']}]}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false}));
  server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--idle-seconds','0'],{windowsHide:true,stdio:['ignore','ignore','pipe']});let stderr='';server.stderr.on('data',b=>stderr+=b);
  for(let i=0;i<100;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await delay(100);}assert(session,stderr);base='http://127.0.0.1:'+session.port;
  const projectPath=path.join(data,'project'),auxPath=path.join(projectPath,'work','review');fs.mkdirSync(auxPath,{recursive:true});
  const project=(await api('/api/projects',{name:'模型工作项目',path:projectPath})).project;
  await api('/api/projects',{name:'辅助评审',path:auxPath,kind:'auxiliary',parent_project_id:project.id});
  const ids=[];for(let i=0;i<9;i++)ids.push((await api('/api/chats',{project_id:project.id,provider:'fixture',model:'fixture-model',title:'测试会话 '+i})).chat.id);
  await api('/api/chat/update',{id:ids[1],archived:true});
  const secondPath=path.join(data,'second');fs.mkdirSync(secondPath);
  const second=(await api('/api/projects',{name:'未展开的第二项目',path:secondPath})).project;
  const secondIds=[];for(let i=0;i<5;i++)secondIds.push((await api('/api/chats',{project_id:second.id,provider:'fixture',model:'fixture-model',title:'另一项目会话 '+i})).chat.id);
  browser=await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true});
  const page=await browser.newPage({viewport:{width:1280,height:800}});page.on('pageerror',e=>errors.push(e.message));
  await page.goto(base+'/#token='+session.token);const branch=page.locator('.project-branch').filter({has:page.locator('.project-tree-select',{hasText:'模型工作项目'})});
  await branch.locator('.project-tree-select').click();await page.waitForFunction(id=>state.project?.id===id&&state.projectChats.has(id),project.id);
  // One list at a time: switch to 最近 for the cross-project recent list, back to 项目 for the tree.
  await page.locator('#sidebarViewRecent').click();const recent=page.locator('.recent-group');await page.waitForFunction(()=>!recentView.loading&&recentView.chats.length===10);
  assert.equal(await page.evaluate(id=>state.projectChats.has(id),second.id),false,'unexpanded project is not cached');
  assert.equal(await recent.locator('.chat-row').count(),10);
  assert.equal(await recent.locator('.chat-name').first().innerText(),'另一项目会话 4');
  assert.equal(await recent.locator('.chat-date').count(),0,'recent is flat, not grouped by date');
  assert.equal(await recent.locator('.recent-project').first().innerText(),'未展开的第二项目');
  await recent.locator('.recent-more').click();await page.waitForFunction(()=>!recentView.loading&&recentView.chats.length===13);
  await recent.locator('.chat-name').filter({hasText:'另一项目会话 4'}).click();await page.waitForFunction(id=>state.chat?.id===id,secondIds[4]);
  assert.equal(await page.evaluate(()=>state.project.id),second.id);assert.equal(await recent.locator('.chat-row.active').count(),1);
  await page.locator('#sidebarViewProjects').click();await branch.locator('.project-tree-select').click();await page.waitForFunction(id=>state.project?.id===id&&state.chat===null,project.id);
  assert.equal(await branch.locator('.chat-row').count(),6);assert.equal(await branch.locator('.project-chat-count').innerText(),'8');
  assert.equal(await branch.locator('.chat-date').first().innerText(),'今天');assert.match(await branch.locator('.project-show-more').innerText(),/2 条/);
  await page.evaluate(id=>{const chats=state.projectChats.get(id),yesterday=new Date();yesterday.setDate(yesterday.getDate()-1);for(const c of chats.slice(2))c.updated_at=yesterday.toISOString();renderProjectTree();},project.id);
  assert.deepEqual(await branch.locator('.chat-date').allTextContents(),['今天','昨天']);
  await branch.locator('.project-show-more').click();assert.equal(await branch.locator('.chat-row').count(),8);
  await page.evaluate(id=>{state.projectLimits.delete(id);renderProjectTree();},project.id);
  await page.locator('#historySearch').fill('测试会话 0');await branch.locator('.chat-name').filter({hasText:'测试会话 0'}).click();
  await page.waitForFunction(id=>state.chat?.id===id,ids[0]);await page.locator('#historySearch').fill('');
  assert.equal(await branch.locator('.chat-row.active .chat-name').innerText(),'测试会话 0');assert.equal(await branch.locator('.chat-row').count(),7);
  assert.match(await branch.locator('.project-show-more').innerText(),/1 条/);
  await page.screenshot({path:path.join(output,'sidebar-desktop.png')});
  await env.menuClick(page,'#collapseProjects');assert.equal(await branch.locator('.project-chats').count(),0);assert.equal(await branch.locator('.auxiliary-toggle').count(),0,'folding owner hides the entire auxiliary entry');
  assert.equal(await page.evaluate(()=>state.chat.id),ids[0]);assert.equal(await page.locator('#collapseProjects').isDisabled(),true);
  await branch.locator('.project-expand').click();await branch.locator('.chat-row.active').waitFor();
  await env.menuClick(page,'#toggleArchived');assert.equal(await page.locator('#toggleArchived').getAttribute('aria-pressed'),'true');
  assert.equal(await branch.locator('.chat-name').innerText(),'测试会话 1');await env.menuClick(page,'#toggleArchived');
  await page.locator('#historySearch').fill('测试会话 0');assert.equal(await page.locator('#collapseProjects').isDisabled(),true);await page.locator('#historySearch').fill('');
  assert.equal(await page.locator('.auxiliary-project').count(),0);await page.locator('.auxiliary-toggle').click();assert.equal(await page.locator('.auxiliary-project').count(),1);
  // The complete auxiliary subtree disappears with its owner, even when expanded.
  await branch.locator(':scope > .project-tree-heading .project-expand').click();assert.equal(await branch.locator('.auxiliary-group').count(),0);
  await page.locator('#historySearch').fill('辅助评审');await page.locator('.auxiliary-project').waitFor();await page.locator('#historySearch').fill('');
  assert.equal(await branch.locator('.auxiliary-group').count(),0,'clearing search restores the collapsed owner');
  await branch.locator(':scope > .project-tree-heading .project-expand').click();await branch.locator('.auxiliary-project').waitFor();
  // Global rows support rename/archive/restore even when another project is current.
  await page.locator('#sidebarViewRecent').click();await page.waitForFunction(()=>!recentView.loading&&recentView.key===recentKey());
  let target=recent.locator('[data-chat-id="'+secondIds[4]+'"]');await target.locator('.chat-menu').click();await page.locator('.chat-menu-popover').getByRole('button',{name:'重命名',exact:true}).click();
  await page.locator('#renameInput').fill('全局重命名会话');await page.locator('#renameForm').getByRole('button',{name:'保存',exact:true}).click();await target.getByText('全局重命名会话',{exact:true}).waitFor();
  await target.locator('.chat-menu').click();await page.locator('.chat-menu-popover').getByRole('button',{name:'归档对话',exact:true}).click();await target.waitFor({state:'detached'});
  await env.menuClick(page,'#toggleArchived');await page.waitForFunction(()=>!recentView.loading&&recentView.key===recentKey());
  await recent.getByText('全局重命名会话',{exact:true}).waitFor();await page.locator('#historySearch').fill('全局重命名');await page.waitForFunction(()=>!recentView.loading&&recentView.key===recentKey());assert.equal(await recent.locator('.chat-row').count(),1);
  await recent.locator('.chat-menu').click();await page.locator('.chat-menu-popover').getByRole('button',{name:'恢复对话',exact:true}).click();await page.waitForFunction(()=>!recentView.loading&&recentView.chats.length===0);
  await page.locator('#historySearch').fill('');await env.menuClick(page,'#toggleArchived');await recent.getByText('全局重命名会话',{exact:true}).waitFor();
  // The existing stream-completion path refreshes recent activity across projects.
  await api('/api/chat/update',{id:secondIds[0],title:'流结束后的最新会话'});
  await page.route('**/api/run?*',route=>route.fulfill({status:200,contentType:'application/json',body:JSON.stringify({id:'synthetic-recent-run',status:'complete',events:[],next:0})}));
  await page.evaluate(async chatId=>{const run={id:'synthetic-recent-run',chatId,after:0,errors:0,status:'running',tools:[]};state.runs.set(chatId,run);await pollRun(run);},secondIds[0]);
  assert.equal(await recent.locator('.chat-name').first().innerText(),'流结束后的最新会话');assert.equal(await page.evaluate(id=>state.runs.has(id),secondIds[0]),false);await page.unroute('**/api/run?*');
  await page.locator('#newChat').click();await page.waitForFunction(()=>state.chat===null&&!recentView.loading);assert.equal(await recent.locator('.chat-row.active').count(),0,'new blank composer clears selection without creating an empty chat');
  const created=(await api('/api/chats',{project_id:project.id,provider:'fixture',model:'fixture-model',title:'新建后可见的会话'})).chat;
  await page.evaluate(id=>refreshChats(id),project.id);assert.equal(await recent.locator('.chat-name').first().innerText(),'新建后可见的会话');await recent.locator('[data-chat-id="'+created.id+'"] .chat-select').click();await page.waitForFunction(id=>state.chat?.id===id,created.id);assert.equal(await recent.locator('.chat-row.active').count(),1);
  // Failures are not represented as an empty successful result.
  await page.route('**/api/chats/recent?*',route=>route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({error:'synthetic recent failure'})}));
  await page.evaluate(()=>refreshRecentChats());assert.match(await recent.locator('[role="alert"]').innerText(),/synthetic recent failure/);
  await page.unroute('**/api/chats/recent?*');await recent.getByRole('button',{name:'重试',exact:true}).click();await page.waitForFunction(()=>!recentView.loading&&!recentView.error);
  // In the 最近 view the recent list is the only list: no fold toggle (it remains during search, where both lists show).
  assert.equal(await recent.locator('.recent-toggle').isHidden(),true);assert.equal(await recent.locator('.chat-row').count(),10);
  await page.screenshot({path:path.join(output,'sidebar-recent-desktop.png')});
  await page.setViewportSize({width:390,height:844});await page.locator('#toggleSidebar').click();
  await page.waitForFunction(()=>document.body.classList.contains('sidebar-open')&&document.querySelector('#sidebar').getBoundingClientRect().left>=-1);
  assert(await page.locator('#sidebar').evaluate(e=>e.scrollWidth<=e.clientWidth+1),'sidebar should not overflow horizontally');
  await page.screenshot({path:path.join(output,'sidebar-mobile.png')});assert.deepEqual(errors,[]);
  console.log('sidebar_organization_ui OK; screenshots '+output);
}
main().catch(e=>{console.error(e);process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();if(server){try{await api('/api/shutdown',{});}catch{}for(let i=0;i<30&&server.exitCode===null;i++)await delay(100);if(server.exitCode===null)server.kill();await delay(200);}const resolved=path.resolve(data);if(resolved.startsWith(path.resolve(os.tmpdir())+path.sep)&&path.basename(resolved).startsWith('mw-sidebar-ui-'))fs.rmSync(resolved,{recursive:true,force:true});});