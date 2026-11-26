// UI reset checks: running/waiting emphasis, icon-only toolbars keep accessible names,
// "open in new window" deep link. Synthetic isolated data + ui_fake_worker; no model API.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),os=require('os'),path=require('path'),cp=require('child_process'),assert=require('assert');
const root=path.resolve(__dirname,'..'),data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-ui-reset-'));
const output=env.outputDir('ui-reset'),delay=ms=>new Promise(r=>setTimeout(r,ms));
let server,browser,session,base;const errors=[];
async function api(route,body){const r=await fetch(base+route,{method:body?'POST':'GET',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});const v=await r.json();assert.equal(r.status,200,JSON.stringify(v));return v;}
async function main(){
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'fixture',label:'离线来源',protocol:'chat_completions',base_url:'https://synthetic.invalid',model:'fixture-model',auth:{mode:'none'},models:['fixture-model']}]}));
  fs.writeFileSync(path.join(data,'settings.json'),JSON.stringify({default_provider:'fixture',default_model:'fixture-model'}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false}));
  server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--worker',path.join(__dirname,'ui_fake_worker.py'),'--idle-seconds','0'],{windowsHide:true,stdio:['ignore','ignore','pipe']});let stderr='';server.stderr.on('data',b=>stderr+=b);
  for(let i=0;i<100;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await delay(100);}assert(session,stderr);base='http://127.0.0.1:'+session.port;
  const projectPath=path.join(data,'project');fs.mkdirSync(projectPath);
  const project=(await api('/api/projects',{name:'界面项目',path:projectPath})).project;
  const idle=(await api('/api/chats',{project_id:project.id,provider:'fixture',model:'fixture-model',title:'空闲会话'})).chat;
  browser=await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true});
  const context=await browser.newContext({viewport:{width:1280,height:800}});const page=await context.newPage();page.on('pageerror',e=>errors.push(e.message));
  await page.goto(base+'/#token='+session.token);await page.locator('.project-tree-select',{hasText:'界面项目'}).click();
  await page.waitForFunction(id=>state.project?.id===id,project.id);

  // Icon-only toolbars stay compact; rarely used actions sit in "⋯" menus and keep their names (role menuitem).
  for(const name of ['接续','项目文件夹','额度','记忆','全部收起','已归档','管理','工作插件'])assert.equal(await page.getByRole('menuitem',{name,exact:true,includeHidden:true}).count(),1,name+' (menu)');
  for(const name of ['新建项目','模型与密钥设置'])assert.equal(await page.getByRole('button',{name,exact:true}).count(),1,name);
  assert.equal(await page.locator('.recent-hint').isVisible().catch(()=>false),false,'sub-caption removed');
  assert.equal(await env.available(page,'#openChatWindow'),false,'no window button without a chat');
  assert.equal(await page.locator('.running-group').count(),0);

  // A waiting run is emphasised in sidebar, header and above the composer.
  await page.locator('#promptInput').fill('测试追问');await page.locator('#sendMessage').click();
  await page.waitForFunction(()=>[...state.runs.values()].some(r=>r.waiting));
  const running=page.locator('.running-group');await running.waitFor();
  assert.equal(await running.locator('.chat-row').count(),1);assert.equal(await running.locator('.running-count').innerText(),'1');
  assert.equal(await running.locator('.chat-row.is-waiting .chat-run-dot').count(),1);
  assert.equal(await page.locator('#chatRunChip').innerText(),'等你回答');assert(await page.locator('#chatRunChip').isVisible());
  assert(await page.locator('#runStatus').evaluate(e=>e.classList.contains('waiting')&&!e.hidden));
  assert.match(await page.title(),/^\(1 运行中\)/);
  const runningId=await page.evaluate(()=>state.chat.id);
  assert.equal(await page.locator('.project-branch .chat-row.is-waiting').count(),1,'tree row marked too');
  await page.screenshot({path:path.join(output,'running-desktop.png')});

  // Chat menu offers "open in new window"; the new window opens exactly that chat.
  const savedChat=await page.evaluate(()=>localStorage.getItem('model-workbench-chat'));
  const row=page.locator('.project-branch .chat-row').filter({hasText:'空闲会话'});await row.locator('.chat-menu').click();
  const [popup]=await Promise.all([context.waitForEvent('page'),page.locator('.chat-menu-popover').getByRole('button',{name:'在新窗口打开',exact:true}).click()]);
  popup.on('pageerror',e=>errors.push('popup: '+e.message));
  assert.match(popup.url(),new RegExp('chat='+idle.id));
  await popup.waitForFunction(id=>typeof state!=='undefined'&&state.chat?.id===id,idle.id);
  assert(await popup.evaluate(()=>document.body.classList.contains('secondary-window')));
  assert.equal(await popup.evaluate(()=>location.hash),'','token and chat are removed from the address');
  assert.equal(await page.evaluate(()=>localStorage.getItem('model-workbench-chat')),savedChat,'secondary window does not change the restored chat');
  // The other window's run shows up through the backend.
  await popup.locator('.running-group .chat-row').waitFor();assert.equal(await popup.locator('.running-group .chat-row.is-waiting').count(),1);
  assert.match(await popup.title(),/空闲会话 · 模型工作台/);
  assert(await env.available(popup,'#openChatWindow'));
  await popup.screenshot({path:path.join(output,'secondary-window.png')});

  // Header button and Ctrl+click both open a window for the right chat.
  const [second]=await Promise.all([context.waitForEvent('page'),env.menuClick(page,'#openChatWindow')]);assert.match(second.url(),new RegExp('chat='+runningId));await second.close();
  const [third]=await Promise.all([context.waitForEvent('page'),row.locator('.chat-select').click({modifiers:['Control']})]);assert.match(third.url(),new RegExp('chat='+idle.id));await third.close();
  assert.equal(await page.evaluate(()=>state.chat.id),runningId,'ctrl+click does not switch the current window');

  // Stopping clears the emphasis everywhere.
  await page.locator('#stopRun').click();await page.waitForFunction(()=>!state.runs.size);
  await page.locator('.running-group').waitFor({state:'detached'});assert.equal(await page.locator('#chatRunChip').isVisible(),false);
  await popup.evaluate(()=>refreshActiveRuns());await popup.locator('.running-group').waitFor({state:'detached'});

  await page.setViewportSize({width:390,height:844});await delay(200);
  for(const id of ['stopRun','sendMessage','steerRun'])assert(await page.locator('#'+id).evaluate(e=>e.hidden||e.scrollWidth<=e.clientWidth+1),id+' not squeezed');
  await page.screenshot({path:path.join(output,'mobile.png')});
  assert.deepEqual(errors,[]);console.log('ui_reset_running_window OK; screenshots '+output);
}
main().catch(e=>{console.error(e);process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();if(server){try{await api('/api/shutdown',{});}catch{}for(let i=0;i<30&&server.exitCode===null;i++)await delay(100);if(server.exitCode===null)server.kill();await delay(200);}const resolved=path.resolve(data);if(resolved.startsWith(path.resolve(os.tmpdir())+path.sep)&&path.basename(resolved).startsWith('mw-ui-reset-'))fs.rmSync(resolved,{recursive:true,force:true});});
