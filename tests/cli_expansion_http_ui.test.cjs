// Actual isolated HTTP CLI settings and commands in a browser, with no model/CLI execution.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright(),fs=require('fs'),os=require('os'),path=require('path'),cp=require('child_process'),assert=require('assert');
const root=path.resolve(__dirname,'..'),data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-cli-http-ui-')),delay=ms=>new Promise(r=>setTimeout(r,ms));
let server,browser,session,base;const errors=[];
async function api(route,body){const r=await fetch(base+route,{method:body?'POST':'GET',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});const d=await r.json();assert.equal(r.status,200,JSON.stringify(d));return d;}
async function main(){
 fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'api_fixture',label:'Synthetic Anthropic',protocol:'anthropic',base_url:'https://synthetic.invalid',model:'fixture-model',auth:{mode:'none'},models:['fixture-model','fixture-next']},{id:'claude_fixture',label:'Claude synthetic reuse',protocol:'cli_claude',api_source_id:'api_fixture',cli_api_protocol:'anthropic',base_url:'https://synthetic.invalid',auth:{mode:'bearer'},model:'fixture-model'}]}));
 fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false}));
 fs.writeFileSync(path.join(data,'settings.json'),JSON.stringify({default_provider:'claude_fixture',default_model:'fixture-model'}));
 server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--worker',path.join(root,'tests','ui_fake_worker.py'),'--idle-seconds','0'],{windowsHide:true,stdio:['ignore','ignore','pipe']});let stderr='';server.stderr.on('data',x=>stderr+=x);
 for(let i=0;i<100;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await delay(100);}assert(session,stderr);base='http://127.0.0.1:'+session.port;
 const dir=path.join(data,'project');fs.mkdirSync(dir);const project=(await api('/api/projects',{name:'CLI HTTP fixture',path:dir})).project;
 const chat=(await api('/api/chats',{project_id:project.id,provider:'claude_fixture',model:'fixture-model'})).chat;
 const bindings=path.join(data,'cli-sessions','claude');fs.mkdirSync(bindings,{recursive:true});fs.writeFileSync(path.join(bindings,chat.id+'.json'),JSON.stringify({conversation_id:'11111111-2222-3333-4444-555555555555',model:'fixture-model'}));
 browser=await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true});const page=await browser.newPage({viewport:{width:1280,height:900}});page.on('pageerror',e=>errors.push(e.message));await page.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():r.abort());
 await page.goto(base+'/#token='+session.token+'&chat='+chat.id);await page.waitForFunction(id=>state.chat?.id===id,chat.id);
 await page.evaluate(()=>openCliSettings(state.provider));await page.waitForSelector('[data-cli-key="effort"]');await page.selectOption('[data-cli-key="effort"]','medium');await page.locator('#cliSaveOptions').click();await page.waitForFunction(()=>cliPanel.data.values.effort==='medium');assert.equal((await api('/api/cli/options?provider=claude_fixture')).values.effort,'medium');
 await page.locator('#cliPresets>summary').click();await page.locator('#cliApplyProfile').click();await page.waitForFunction(()=>cliPanel.data.values.effort==='high');assert.equal((await api('/api/cli/options?provider=claude_fixture')).values.effort,'high');
 await page.locator('#cliCommandsTab').click();assert(await page.locator('.cli-command-row').count()>10);await page.locator('#cliCommandInput').fill('/help');await page.locator('#cliExecuteCommand').click();await page.waitForFunction(()=>document.querySelector('#cliCommandOutput').textContent.includes('/model'));
 // User-entered private memory is local. A lookup in the UI returns the revision without a model call.
 await page.locator('#cliCommandInput').fill('/mw-remember desktop orchid | desktop fixture note');
 await page.locator('#cliExecuteCommand').click();
 await page.waitForFunction(()=>document.querySelector('#cliCommandOutput').textContent.includes('@1'));
 await page.locator('#cliCommandInput').fill('/mw-notes orchid');
 await page.locator('#cliExecuteCommand').click();
 await page.waitForFunction(()=>document.querySelector('#cliCommandOutput').textContent.includes('desktop fixture note'));
 const errorsAtEntry=await page.evaluate(async()=>{
   const errors=[];
   try {
     $('promptInput').value='/mw-remember desktop | first line\nsecond line';
     try { await sendMessage(); } catch(e) { errors.push(e.message); }
     $('promptInput').value='/mw-notes desktop';
     state.files=['synthetic-local-path'];
     try { await sendMessage(); } catch(e) { errors.push(e.message); }
     state.files=[];
     composerDraft().attachments.push({id:'unopened-fixture',status:'ready'});
     try { await executeCliCommand('/mw-use note_'+'0'.repeat(32)+'@1 answer'); } catch(e) { errors.push(e.message); }
   } finally {
     composerDraft().attachments=[]; state.files=[]; $('promptInput').value=''; saveComposerDraft();
   }
   return errors;
 });
 assert.equal(errorsAtEntry.length,3);
 assert.match(errorsAtEntry[0],/单行/);
 for(const message of errorsAtEntry.slice(1))assert.match(message,/附件/);
 assert.equal((await api('/api/chat?id='+chat.id)).chat.messages.length,0);
 const childView=await page.evaluate(async ()=>{
   const node=document.createElement('div');
   const child={name:'Read',call_id:'child-read',parent_call_id:'dispatch-1',agent_id:'child-1',agent_label:'reader',
     status:'running',arguments:{path:'project-fixture'}};
   mergeToolUpdate(child,{status:'complete',arguments:{},result:{value:'from child'}});
   renderTools(node,[child]);const entry=node.querySelector('.tool-entry');
   entry.open=true;await new Promise(resolve=>entry.addEventListener('toggle',resolve,{once:true}));
   return entry.textContent;
 });
 for(const text of ['子代理 reader','dispatch-1','child-1','project-fixture','from child'])assert(childView.includes(text));
 const dispatchView=await page.evaluate(async ()=>{
   const node=document.createElement('div');
   renderTools(node,[{name:'subagent',target_agent_id:'target-1',target_agent_label:'reader',status:'complete'}]);
   const entry=node.querySelector('.tool-entry');entry.open=true;await new Promise(resolve=>entry.addEventListener('toggle',resolve,{once:true}));
   return entry.textContent;
 });
 assert.match(dispatchView,/委派给 reader/);
 assert.match(dispatchView,/委派目标 ID：target-1/);
 // Mutating commands refresh settings/binding data before the settings page can save it again.
 await page.locator('#cliCommandInput').fill('/effort medium');await page.locator('#cliExecuteCommand').click();await page.waitForFunction(()=>cliPanel.data.values.effort==='medium'&&cliPanel.page==='commands');await page.locator('#cliSettingsTab').click();assert.equal(await page.locator('[data-cli-key="effort"]').inputValue(),'medium');const [savedOptions]=await Promise.all([
   page.waitForResponse(r=>r.url()===base+'/api/cli/options'&&r.request().method()==='POST'),
   page.locator('#cliSaveOptions').click()
 ]);
 assert.equal((await savedOptions.json()).values.effort,'medium');
 assert.equal((await api('/api/cli/options?provider=claude_fixture')).values.effort,'medium');
 await page.locator('#cliCommandsTab').click();await page.locator('#cliCommandInput').fill('/plan');await page.locator('#cliExecuteCommand').click();await page.waitForFunction(()=>cliPanel.data.values.full_mode==='plan'&&cliPanel.page==='commands');
 assert.equal(await page.evaluate(()=>cliPanel.data.conversation_id),'11111111-2222-3333-4444-555555555555');await page.locator('#cliCommandInput').fill('/clear');await page.locator('#cliExecuteCommand').click();await page.waitForFunction(()=>cliPanel.data.conversation_id===null&&cliPanel.page==='commands');assert.match(await page.locator('#cliCommandOutput').textContent(),/历史保留/);
 await page.locator('#cliCommandInput').fill('/model fixture-next');await page.locator('#cliExecuteCommand').click();await page.waitForFunction(()=>state.model==='fixture-next');assert.equal((await api('/api/chat?id='+chat.id)).chat.model,'fixture-next');
 const unknown=await page.evaluate(async()=>{try{await executeCliCommand('/not-registered');return '';}catch(e){return e.message;}});assert.match(unknown,/未登记/);
 await page.evaluate(()=>executeCliCommand('/clear',{fromComposer:true}));assert.match(await page.locator('#cliCommandOutput').textContent(),/历史保留/);assert.equal((await api('/api/chat?id='+chat.id)).chat.messages.length,0);
 await page.locator('[data-close-dialog="cliDialog"]').click();await page.evaluate(()=>{openProviderSettings();});await page.waitForFunction(()=>cliCatalog.types.some(t=>t.protocol==='cli_codex'));await page.evaluate(()=>editProvider());await page.selectOption('#providerProtocol','cli_claude');await page.selectOption('#providerApiSource','api_fixture');await page.locator('#providerName').fill('Second CLI reuse');await page.evaluate(()=>submitProvider());
 const boot=await api('/api/bootstrap'),saved=boot.providers.find(p=>p.label==='Second CLI reuse');assert(saved);assert.equal(saved.api_source_id,'api_fixture');assert.equal(saved.protocol,'cli_claude');assert(!fs.existsSync(path.join(data,'credentials',saved.id+'.dpapi')));
 assert.deepEqual(errors,[]);console.log('cli_expansion_http_ui OK: actual options/profile/commands, mutation refresh, model sync and API reuse, no message/model call');
}
main().catch(e=>{console.error(e);process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();if(server){try{await api('/api/shutdown',{});}catch{}for(let i=0;i<30&&server.exitCode===null;i++)await delay(100);if(server.exitCode===null)server.kill();await delay(200);}const target=path.resolve(data),tmp=path.resolve(os.tmpdir())+path.sep;if(target.startsWith(tmp)&&path.basename(target).startsWith('mw-cli-http-ui-'))fs.rmSync(target,{recursive:true,force:true});});
