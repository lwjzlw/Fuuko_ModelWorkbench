// Real local server + headless browser; no model calls or production data.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),os=require('os'),path=require('path'),cp=require('child_process'),assert=require('assert');
const root=path.resolve(__dirname,'..'),data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-project-ui-'));
const output=env.outputDir('project-organization'),delay=ms=>new Promise(r=>setTimeout(r,ms));
let server,browser,session,base;const errors=[];
async function api(route,body){const r=await fetch(base+route,{method:body?'POST':'GET',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});const v=await r.json();assert.equal(r.status,200,JSON.stringify(v));return v;}
async function main(){
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'fixture',label:'Fixture',protocol:'chat_completions',base_url:'https://synthetic.invalid',model:'fixture-model',auth:{mode:'none'},models:['fixture-model']}]}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false}));
  server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--idle-seconds','0'],{windowsHide:true,env:{...process.env,MODELWORKBENCH_AGY_CLI:'0'},stdio:['ignore','ignore','pipe']});let stderr='';server.stderr.on('data',b=>stderr+=b);
  for(let i=0;i<100;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await delay(100);}assert(session,stderr);base='http://127.0.0.1:'+session.port;
  const projectPath=path.join(data,'main'),auxPath=path.join(projectPath,'work','review-20261103','claude');fs.mkdirSync(auxPath,{recursive:true});
  const main=(await api('/api/projects',{name:'主项目',path:projectPath})).project;
  const aux=(await api('/api/projects',{name:'claude',path:auxPath,kind:'auxiliary',parent_project_id:main.id})).project;
  const chat=(await api('/api/chats',{project_id:aux.id,provider:'fixture',model:'fixture-model',title:'保留的评审对话'})).chat;
  browser=await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true});
  const page=await browser.newPage({viewport:{width:1440,height:960}});page.on('pageerror',e=>errors.push(e.message));
  await page.goto(base+'/#token='+session.token);await page.locator('.project-tree-select').filter({hasText:'主项目'}).waitFor();
  // 辅助工作 stay out of the sidebar like a sub-agent's chats: no group under the owner, nothing in search.
  assert.equal(await page.locator('.auxiliary-project,.auxiliary-toggle,.auxiliary-group').count(),0,'no 辅助工作 in the tree');
  await page.locator('.project-tree-select').filter({hasText:'主项目'}).click();await page.waitForFunction(id=>state.project?.id===id&&state.projectChats.has(id),main.id);
  assert.equal(await page.locator('.auxiliary-project,.auxiliary-toggle,.auxiliary-group').count(),0,'expanding the owner shows no 辅助工作');
  await page.locator('#historySearch').fill('review-20261103');await delay(500);
  assert.equal(await page.locator('.auxiliary-project').count(),0,'search does not surface 辅助工作');
  await page.locator('#historySearch').fill('保留的评审对话');await delay(700);
  assert.equal(await page.locator('#chatList .chat-name',{hasText:'保留的评审对话'}).count(),0,'nor their chats');
  await page.locator('#historySearch').fill('');
  // The way in: the owner's ⋯ menu lists its 辅助工作 and opens their chats.
  const ownerBranch=page.locator('.project-branch').filter({has:page.locator(':scope > .project-tree-heading .project-tree-select',{hasText:'主项目'})});
  await ownerBranch.locator(':scope > .project-tree-heading .project-more').click();
  await page.locator('.chat-menu-popover').getByRole('button',{name:'辅助工作（1）'}).click();
  await page.locator('.auxiliary-dialog .auxiliary-chat').first().waitFor();
  assert((await page.locator('.auxiliary-dialog').innerText()).includes('review-20261103'),'the list says where it lives');
  await page.screenshot({path:path.join(output,'projects-auxiliary.png')});
  await page.locator('.auxiliary-dialog .auxiliary-chat',{hasText:'保留的评审对话'}).click();
  await page.waitForFunction(()=>document.querySelector('#chatTitle').textContent==='保留的评审对话');
  assert.equal(await page.locator('.auxiliary-project,.auxiliary-group').count(),0,'opening one leaves the tree as it was');
  // Reload with it open: the chat comes back although nothing in the tree points to it.
  await page.reload();await page.waitForFunction(id=>state.chat?.id===id,chat.id);
  assert.equal(await page.locator('.auxiliary-project').count(),0);
  await env.menuClick(page,'#organizeProjects');
  const owner=page.locator('.project-organizer-row').filter({has:page.locator('strong',{hasText:'主项目'})});
  await owner.getByRole('button',{name:'归档',exact:true}).click();await owner.getByRole('button',{name:'恢复',exact:true}).waitFor();
  assert.equal(await page.locator('.project-organizer-row').filter({has:page.locator('strong',{hasText:'claude'})}).count(),1,'the organizer still lists it when its owner is archived');
  await owner.getByRole('button',{name:'恢复',exact:true}).click();await owner.getByRole('button',{name:'归档',exact:true}).waitFor();
  const review=page.locator('.project-organizer-row').filter({has:page.locator('strong',{hasText:'claude'})});await review.getByRole('button',{name:'设置',exact:true}).click();
  await page.locator('#projectKind').selectOption('regular');await page.locator('#projectRenameForm').getByRole('button',{name:'保存',exact:true}).click();await page.waitForFunction(()=>!document.querySelector('#projectRenameDialog').open);
  assert.equal((await api('/api/bootstrap')).projects.find(p=>p.id===aux.id).parent_project_id,null);
  assert.equal((await api('/api/chat?id='+chat.id)).chat.project_id,aux.id,'organization preserves chat ownership');
  await review.getByText('普通项目',{exact:true}).waitFor();
  // Rename the active project's directory outside MW, keeping the existing project and chat.
  const renamed=path.join(path.dirname(auxPath),'评审 新目录');
  fs.renameSync(auxPath,renamed);
  const settings=page.locator('#projectRenameDialog'),directory=settings.locator('#projectEditDirectory');
  const save=settings.getByRole('button',{name:'保存',exact:true});
  await review.getByRole('button',{name:'设置',exact:true}).click();
  assert.equal(await directory.inputValue(),aux.path);
  await directory.fill(path.join(data,'missing-directory'));
  await save.click();
  await settings.getByRole('alert').waitFor({state:'visible'});
  assert.equal((await api('/api/bootstrap')).projects.find(p=>p.id===aux.id).path,aux.path,'invalid path leaves binding intact');
  // Stub only the native folder picker. Submit the resulting path to the real isolated server.
  await page.route('**/api/pick',route=>route.fulfill({json:{path:renamed}}),{times:1});
  await settings.locator('#pickProjectEditDirectory').click();
  await page.waitForFunction(p=>document.querySelector('#projectEditDirectory').value===p,renamed);
  assert.equal(await settings.locator('#projectRenameInput').inputValue(),aux.name);
  await save.click();
  await settings.waitFor({state:'hidden'});
  await review.getByText(renamed,{exact:true}).waitFor();
  const projects=(await api('/api/bootstrap')).projects;
  assert.equal(projects.find(p=>p.id===aux.id).path,renamed);
  assert.equal(projects.find(p=>p.id===main.id).path,main.path);
  assert.equal((await api('/api/chat?id='+chat.id)).chat.project_id,aux.id);
  assert.equal(await page.evaluate(()=>state.chat?.id),chat.id);
  assert.equal(await page.locator('#projectPath').textContent(),renamed);
  assert(!fs.existsSync(auxPath),'saving must not recreate the old directory');
  await page.locator('[data-close-dialog="projectOrganizerDialog"]').click();await page.locator('#historySearch').fill('');
  // The sidebar can reuse the same menu button when only the directory has changed.
  const more=page.locator('.project-branch[data-project-id="'+aux.id+'"] .project-more');
  await more.click();
  await page.locator('.chat-menu-popover').getByRole('button',{name:'项目设置'}).click();
  assert.equal(await directory.inputValue(),renamed);
  await page.screenshot({path:path.join(output,'projects-folder-settings.png')});
  await settings.locator('[data-close-dialog="projectRenameDialog"]').first().click();
  await page.route('**/api/open',route=>route.fulfill({json:{ok:true}}),{times:1});
  await more.click();
  const opening=page.waitForRequest('**/api/open');
  await page.locator('.chat-menu-popover').getByRole('button',{name:'打开文件夹'}).click();
  assert.equal((await opening).postDataJSON().path,renamed);
  await page.screenshot({path:path.join(output,'projects-desktop.png')});
  // Put it back into the group through the same UI, then inspect narrow management layout.
  await env.menuClick(page,'#organizeProjects');await review.getByRole('button',{name:'设置',exact:true}).click();await page.locator('#projectKind').selectOption('auxiliary');await page.locator('#projectParent').selectOption(main.id);await page.locator('#projectRenameForm').getByRole('button',{name:'保存',exact:true}).click();await page.waitForFunction(()=>!document.querySelector('#projectRenameDialog').open);
  await page.setViewportSize({width:520,height:860});await page.screenshot({path:path.join(output,'projects-narrow.png')});
  assert(await page.locator('#projectOrganizerDialog').evaluate(e=>e.scrollWidth<=e.clientWidth+1),'dialog has no horizontal overflow');
  // CLI: draft preserved and no unsupported supplement action advertised.
  await page.evaluate(()=>{state.providers.push({id:'cli-fixture',kind:'cli',protocol:'cli_agy',configured:true,model:'fixture-model'});state.provider='cli-fixture';state.model='fixture-model';state.runs.set(state.chat.id,{id:'synthetic',status:'running'});document.querySelector('#promptInput').value='下一轮草稿';updateComposer();});
  assert(await page.locator('#steerRun').isHidden());assert((await page.locator('#promptInput').getAttribute('placeholder')).includes('暂不接收补充'));assert.equal(await page.locator('#promptInput').inputValue(),'下一轮草稿');
  assert.deepEqual(errors,[]);console.log('project_organization_ui OK');
}
main().catch(e=>{console.error(e);process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();if(server){try{await api('/api/shutdown',{});}catch{}for(let i=0;i<30&&server.exitCode===null;i++)await delay(100);if(server.exitCode===null)server.kill();await delay(200);}const resolved=path.resolve(data);if(resolved.startsWith(path.resolve(os.tmpdir())+path.sep)&&path.basename(resolved).startsWith('mw-project-ui-'))fs.rmSync(resolved,{recursive:true,force:true});});
