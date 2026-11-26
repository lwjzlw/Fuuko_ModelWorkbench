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
  assert.equal(await page.locator('.auxiliary-project').count(),0,'auxiliary branches start folded');
  assert.equal(await page.locator('.auxiliary-toggle').count(),0,'collapsed owner hides the auxiliary entry');
  await page.locator('.project-tree-select').filter({hasText:'主项目'}).click();await page.waitForFunction(id=>state.project?.id===id&&state.projectChats.has(id),main.id);
  await page.locator('.auxiliary-toggle').click();assert.equal(await page.locator('.auxiliary-project').count(),1);
  assert((await page.locator('.auxiliary-path').innerText()).includes('review-20261103'));
  await page.locator('.auxiliary-project .project-tree-select').click();await page.locator('.project-branch .chat-name').filter({hasText:'保留的评审对话'}).waitFor();
  await page.locator('.project-branch .chat-name').filter({hasText:'保留的评审对话'}).click();await page.waitForFunction(()=>document.querySelector('#chatTitle').textContent==='保留的评审对话');assert.equal(await page.locator('#chatTitle').innerText(),'保留的评审对话');
  await page.locator('.auxiliary-toggle').click();assert.equal(await page.locator('.auxiliary-project').count(),0,'selected child group can still fold');
  await page.screenshot({path:path.join(output,'projects-grouped-folded.png')});
  await page.locator('#historySearch').fill('review-20261103');await page.locator('.auxiliary-project').waitFor();
  await page.locator('#historySearch').fill('');await env.menuClick(page,'#organizeProjects');
  const owner=page.locator('.project-organizer-row').filter({has:page.locator('strong',{hasText:'主项目'})});
  await owner.getByRole('button',{name:'归档',exact:true}).click();await owner.getByRole('button',{name:'恢复',exact:true}).waitFor();
  await page.locator('[data-close-dialog="projectOrganizerDialog"]').click();await page.locator('#historySearch').fill('review-20261103');
  await page.locator('.auxiliary-project').waitFor();assert.equal(await page.locator('.auxiliary-project .project-tree-select').count(),1,'children remain reachable when parent archived');
  // Reload with only the auxiliary project selected: no loadChat call can open its group for us.
  await page.locator('#historySearch').fill('');await page.locator('#newChat').click();
  await page.waitForFunction(id=>state.project?.id===id&&state.chat===null,aux.id);
  assert.equal(await page.evaluate(()=>localStorage.getItem('model-workbench-chat')),null);
  await page.reload();await page.waitForFunction(id=>state.project?.id===id&&state.chat===null,aux.id);
  await page.locator('.auxiliary-project .project-tree-select').waitFor();
  assert.equal(await page.locator('#historySearch').inputValue(),'');
  assert.equal(await page.locator('.auxiliary-toggle').getAttribute('aria-expanded'),'true','restore opens the visible unassigned group when the parent is archived');
  assert.equal(await page.locator('.auxiliary-project.selected .project-tree-select').count(),1,'restored current project is visible without a selected chat');
  await page.locator('.project-branch .chat-name').filter({hasText:'保留的评审对话'}).click();await page.waitForFunction(()=>state.chat?.title==='保留的评审对话');
  await env.menuClick(page,'#organizeProjects');await owner.getByRole('button',{name:'恢复',exact:true}).click();await owner.getByRole('button',{name:'归档',exact:true}).waitFor();
  const review=page.locator('.project-organizer-row').filter({has:page.locator('strong',{hasText:'claude'})});await review.getByRole('button',{name:'设置',exact:true}).click();
  await page.locator('#projectKind').selectOption('regular');await page.locator('#projectRenameForm').getByRole('button',{name:'保存',exact:true}).click();await page.waitForFunction(()=>!document.querySelector('#projectRenameDialog').open);
  assert.equal((await api('/api/bootstrap')).projects.find(p=>p.id===aux.id).parent_project_id,null);
  assert.equal((await api('/api/chat?id='+chat.id)).chat.project_id,aux.id,'organization preserves chat ownership');
  await page.locator('[data-close-dialog="projectOrganizerDialog"]').click();await page.locator('#historySearch').fill('');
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
