// Real local server + headless browser; no model calls or production data.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),os=require('os'),path=require('path'),cp=require('child_process'),assert=require('assert');
const root=path.resolve(__dirname,'..'),data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-project-ui-'));
const output=env.outputDir('project-organization'),delay=ms=>new Promise(r=>setTimeout(r,ms));
let server,browser,session,base;const errors=[];
async function api(route,body){const r=await fetch(base+route,{method:body?'POST':'GET',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});const v=await r.json();assert.equal(r.status,200,JSON.stringify(v));return v;}
async function checkAuxiliaryIndex(page,main,aux,chat){
  const dialog=page.locator('.auxiliary-dialog'),list=dialog.locator('.aux-index-list');
  const open=async()=>{await page.locator('#auxiliaryAll').click();await dialog.waitFor();};
  const lookup='**/api/auxiliary-index*';
  // Exercise the old-host fallback as well as the unified metadata API.
  await page.route(lookup,r=>r.fulfill({status:404,json:{error:'旧服务'}}));
  await open();
  await list.getByText(chat.title).waitFor();
  assert((await dialog.innerText()).includes('当前后台仅能'));
  await page.keyboard.press('Escape');await dialog.waitFor({state:'detached'});
  await page.unroute(lookup);
  const base={project_id:aux.id,project_name:aux.name,owner_project_id:main.id,owner_project_name:main.name,
    kind:'auxiliary',parents:[],archived:false,status:'complete',model:'fixture-model',updated_at:'2026-12-03T10:00:00Z'};
  const rows=Array.from({length:203},(_,i)=>({...base,id:'c'+i,title:'评审草稿 '+i,archived:i>=94}));
  rows[0]={...base,id:'delegated',kind:'delegation',title:'验证第三版',status:'running',parents:[
    {id:chat.id,title:chat.title,project_id:aux.id,count:3},{id:'prior',title:'上次专题',project_id:main.id,count:1}]};
  rows[1]={...base,id:'team',kind:'team',title:'托管成员',parents:[{id:'owner',title:'周报',project_id:main.id}]};
  rows[2]={...base,id:'other',kind:'worker',title:'等待澄清',status:'waiting',project_id:'another',project_name:'另一个辅助项目'};
  rows[4].title='第 4 轮·'+'这是超长子会话标题'.repeat(28);
  rows[1].parents[0].title='周报 '+'超长主对话标题'.repeat(30);
  rows[3]={...base,id:'unowned',title:'归属未知',project_id:'unowned',project_name:'独立的辅助项目',owner_project_id:null,owner_project_name:''};
  rows[202].project_archived=true;
  await page.route(lookup,r=>{
    const id=new URL(r.request().url()).searchParams.get('project_id');
    return r.fulfill({json:{rows:id?rows.filter(c=>c.owner_project_id===id):rows}});
  });
  await open();await list.getByText('验证第三版',{exact:false}).waitFor();
  const mode=name=>dialog.getByRole('button',{name,exact:true});
  const search=dialog.getByLabel('查找辅助会话');
  assert.equal(await dialog.locator('.aux-total').innerText(),'203 条');
  assert.equal(await list.locator('.aux-archive').count(),1);
  assert.equal(await list.locator('[data-aux-chat=delegated]').count(),1);
  await list.getByText('还关联 1 个主对话').click();
  await list.getByText('上次专题').waitFor();
  await page.screenshot({path:path.join(output,'index.png'),animations:'disabled'});
  await list.locator('.aux-more>summary').click();
  await list.locator('[data-aux-chat=c93]').waitFor();
  await mode('本对话').click();
  assert.equal(await list.locator('.agent-item').count(),1);
  await mode('运行中').click();
  assert.equal(await list.locator('.agent-item').count(),2);
  await mode('已归档').click();
  assert.equal(await dialog.locator('.aux-total').innerText(),'109 条');
  await search.fill('评审草稿 202');
  assert(await list.locator('[data-aux-chat=c202] button').isDisabled());
  await search.fill('');await mode('未关联').click();
  assert.equal(await list.locator('.aux-location').count(),3);
  await mode('全部').click();
  await search.fill('上次专题');
  assert.equal(await list.locator('.agent-item').count(),1,'search includes alternate confirmed parents');
  await search.fill('评审草稿 192');
  assert.equal(await list.locator('.agent-item').count(),1,'search includes folded archived records');
  await search.fill('');
  await dialog.getByLabel('会话来源').selectOption('team');
  assert.equal(await list.locator('.agent-item').count(),1);
  await dialog.getByLabel('会话来源').selectOption('');
  await dialog.getByLabel('所属主项目').selectOption('unassigned');
  await dialog.getByText('1 条',{exact:true}).waitFor();
  await list.getByText('归属未知').waitFor();
  await dialog.getByLabel('所属主项目').selectOption(main.id);
  await dialog.getByText('202 条').waitFor();
  await page.setViewportSize({width:390,height:810});
  assert(await dialog.locator('.aux-filters select').evaluateAll(fields=>fields.every(el=>{
    const css=getComputedStyle(el);
    const line=css.lineHeight==='normal'?1.4*parseFloat(css.fontSize):parseFloat(css.lineHeight);
    return el.clientHeight-parseFloat(css.paddingTop)-parseFloat(css.paddingBottom)>=line;
  })),'selector must retain the full text line');
  await page.screenshot({path:path.join(output,'index-narrow.png'),animations:'disabled'});
  assert(await dialog.evaluate(d=>[d,d.querySelector('.aux-index-list')].every(e=>e.scrollWidth<=e.clientWidth+1)));
  await page.setViewportSize({width:1440,height:960});
  await page.keyboard.press('Escape');await dialog.waitFor({state:'detached'});
  await page.unroute(lookup);
  // The real endpoint must preserve the single recipient even after another revision.
  const parent=(await api('/api/chats',{project_id:main.id,provider:'fixture',model:'fixture-model',title:'真实接口主会话'})).chat;
  cp.execFileSync(env.pythonExe(),['-B','-X','utf8','-c',
    "import sys,mw_paths;from store import Store;s=Store(sys.argv[1]);p=sys.argv[2];cid=sys.argv[3];"+
    "s.add_message(p,'user','检查');mid=s.add_message(p,'assistant','',status='pending')['id'];"+
    "s.add_message(cid,'assistant','初稿',auxiliary_parent=(p,mid));"+
    "s.add_message(cid,'assistant','改稿',auxiliary_parent=(p,mid));"+
    "s.update_message(mid,content='已复核',status='complete')",data,parent.id,chat.id],{cwd:root,windowsHide:true});
  await open();
  await list.getByText(parent.title).waitFor();
  await dialog.getByLabel('会话来源').selectOption('worker');
  await list.getByText(/2 次派工/).waitFor();
  assert.equal(await list.locator('[data-aux-chat="'+chat.id+'"]').count(),1);
  await list.getByText(parent.title).click();
  await page.waitForFunction(id=>state.chat?.id===id,parent.id);
  assert(!(await page.locator('#projectOrganizerDialog').isVisible()));
  await page.evaluate(id=>loadChat(id),chat.id);
  await env.menuClick(page,'#organizeProjects');
}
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
  // A single merged entry replaces the previous independent project and agent lists.
  const ownerBranch=page.locator('.project-branch').filter({has:page.locator(':scope > .project-tree-heading .project-tree-select',{hasText:'主项目'})});
  await ownerBranch.locator(':scope > .project-tree-heading .project-more').click();
  assert.equal(await page.locator('.chat-menu-popover button').filter({hasText:/辅助工作|子代理会话|辅助会话与子代理/}).count(),1);
  await page.locator('.chat-menu-popover').getByRole('button',{name:'辅助会话与子代理'}).click();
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
  await checkAuxiliaryIndex(page,main,aux,chat);
  // A grouped display must not change the underlying project list or the selected chat.
  // Persist fixtures in this temporary server so background refreshes exercise the same data.
  const demoDir=path.join(data,'demo');
  fs.mkdirSync(demoDir);
  const demo=(await api('/api/projects',{name:'演示主项目',path:demoDir})).project;
  for(let i=0;i<36;i++){
    const dir=path.join(demoDir,'work','aux','batch-'+i);
    fs.mkdirSync(dir,{recursive:true});
    await api('/api/projects',{name:'对比批次 '+i,path:dir,kind:'auxiliary',parent_project_id:demo.id});
  }
  await page.evaluate(async()=>{await bootstrap();renderProjectOrganizer();});
  const family=page.locator('#projectOrganizerList .project-family').filter({hasText:'对比批次 35'});
  assert.equal(await family.evaluate(e=>e.open),false);
  const findProject=page.locator('#projectOrganizerFind');
  await findProject.fill('batch-35');
  assert.equal(await page.locator('#projectOrganizerList .project-organizer-row').count(),2);
  assert.equal(await family.evaluate(e=>e.open),true);
  assert((await page.locator('#projectOrganizerList').innerText()).includes('演示主项目'));
  await page.screenshot({path:path.join(output,'organizer-search.png')});
  await findProject.fill('');
  assert.equal(await page.evaluate(()=>state.chat?.id),chat.id);
  const absent='**/api/chat?id=archived-fixture';
  await page.route(absent,r=>r.fulfill({json:{chat:{id:'archived-fixture',project_id:'inactive-owner'}}}));
  assert(await page.evaluate(async()=>{
    const before=[state.project,state.chat];
    try{await loadChat('archived-fixture');return false;}catch(e){
      return /归档/.test(e.message)&&state.project===before[0]&&state.chat===before[1];
    }
  }));
  await page.unroute(absent);
  const owner=page.locator('.project-organizer-row').filter({has:page.locator('strong',{hasText:/^主项目$/})});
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
