// Real isolated HTTP/browser check: continuation selects its project without sending a model turn.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),os=require('os'),path=require('path'),cp=require('child_process'),assert=require('assert');
const root=path.resolve(__dirname,'..'),data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-continue-ui-'));
const output=env.outputDir('chat-continue'),delay=ms=>new Promise(r=>setTimeout(r,ms));
let server,browser,session,base;const errors=[];
async function api(route,body){const response=await fetch(base+route,{method:body===undefined?'GET':'POST',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});const result=await response.json();assert.equal(response.status,200,JSON.stringify(result));return result;}
async function main(){
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'fixture',label:'Fixture',protocol:'chat_completions',base_url:'https://synthetic.invalid',model:'fixture-model',auth:{mode:'none'},models:['fixture-model']}]}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false}));
  server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--idle-seconds','0'],{windowsHide:true,env:{...process.env,MODELWORKBENCH_AGY_CLI:'0'},stdio:['ignore','ignore','pipe']});let stderr='';server.stderr.on('data',b=>stderr+=b);
  for(let i=0;i<100;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await delay(100);}assert(session,stderr);base='http://127.0.0.1:'+session.port;
  const projects=[];for(const name of ['来源项目','接续目标项目','已归档项目']){const directory=path.join(data,'projects',String(projects.length));fs.mkdirSync(directory,{recursive:true});projects.push((await api('/api/projects',{name,path:directory})).project);}
  const [sourceProject,targetProject,archived]=projects;await api('/api/project/update',{id:archived.id,archived:true});
  const source=(await api('/api/chats',{project_id:sourceProject.id,provider:'fixture',model:'fixture-model',title:'原始任务'})).chat;
  browser=await chromium.launch({channel:'msedge',headless:true});const page=await browser.newPage({viewport:{width:1280,height:860}});page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',route=>new URL(route.request().url()).origin===base?route.continue():route.abort());
  await page.goto(base+'/#token='+session.token+'&chat='+source.id);await page.waitForFunction(id=>state.chat?.id===id,source.id);
  await page.locator('#promptInput').fill('来源对话的草稿');await page.locator('#continueChat').click();
  const dialog=page.getByRole('dialog',{name:'在新对话中接续'});await dialog.waitFor();
  assert.equal(await page.locator('#continueChatProject').inputValue(),sourceProject.id);
  const selectable=await page.locator('#continueChatProject option').evaluateAll(options=>options.map(option=>option.value));
  assert(selectable.includes(sourceProject.id)&&selectable.includes(targetProject.id));assert(!selectable.includes(archived.id));
  await dialog.getByRole('button',{name:'取消',exact:true}).click();assert.equal((await api('/api/chats?project_id='+targetProject.id)).chats.length,0);
  await page.locator('#continueChat').click();await page.locator('#continueChatProject').selectOption(targetProject.id);
  assert((await dialog.locator('.field-hint').innerText()).includes(targetProject.path));
  await page.screenshot({path:path.join(output,'destination-picker.png')});
  await page.setViewportSize({width:390,height:820});assert(await dialog.evaluate(e=>e.scrollWidth<=e.clientWidth+1));
  await page.screenshot({path:path.join(output,'destination-picker-narrow.png')});
  await dialog.getByRole('button',{name:'创建接续对话',exact:true}).click();await page.waitForFunction(id=>state.project?.id===id&&state.chat?.project_id===id&&!chatLinkState.continuing,targetProject.id);
  const newId=await page.evaluate(()=>state.chat.id);assert.notEqual(newId,source.id);
  assert.equal(await page.locator('#promptInput').inputValue(),'继续上一个对话的工作');
  assert((await page.locator('#chatLinks').innerText()).includes('原始任务'));
  const saved=(await api('/api/chat?id='+newId)).chat;assert.equal(saved.messages.length,0);assert.equal(saved.links[0].source_chat_id,source.id);assert.equal(saved.project_id,targetProject.id);
  // Continuation titles are provisional: the first message with real content names the chat.
  assert.equal(saved.title_source,'placeholder');assert.equal(saved.provider,source.provider);
  await page.locator('#chatLinks .chat-link-title').click();await page.waitForFunction(id=>state.chat?.id===id,source.id);
  assert.equal(await page.locator('#promptInput').inputValue(),'来源对话的草稿');
  assert.equal((await api('/api/chat?id='+source.id)).chat.project_id,sourceProject.id);
  assert.deepEqual(errors,[]);console.log('chat_continue_http_ui OK');
}
main().catch(error=>{console.error(error);process.exitCode=1;}).finally(async()=>{
  if(browser)await browser.close();
  if(server){try{await api('/api/shutdown',{});}catch{}for(let i=0;i<30&&server.exitCode===null;i++)await delay(100);if(server.exitCode===null)server.kill();await delay(200);}
  const resolved=path.resolve(data),temporaryRoot=path.resolve(os.tmpdir())+path.sep;
  if(resolved.startsWith(temporaryRoot)&&path.basename(resolved).startsWith('mw-continue-ui-'))fs.rmSync(resolved,{recursive:true,force:true});
});
