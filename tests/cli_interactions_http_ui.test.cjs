// Isolated real HTTP/browser test of CLI public progress, input receipts and live title updates.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),os=require('os'),path=require('path'),cp=require('child_process'),assert=require('assert');
const root=path.resolve(__dirname,'..'),data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-cli-interactions-ui-'));
const output=env.outputDir('cli-interactions'),delay=ms=>new Promise(r=>setTimeout(r,ms));
let server,browser,session,base;const errors=[],inputRequests=[];
async function request(route,body){const response=await fetch(base+route,{method:body===undefined?'GET':'POST',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});return {status:response.status,data:await response.json()};}
async function api(route,body){const response=await request(route,body);assert.equal(response.status,200,JSON.stringify(response.data));return response.data;}
async function main(){
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'api_fixture',label:'Synthetic API',protocol:'anthropic',base_url:'https://synthetic.invalid',model:'fixture-model',auth:{mode:'none'},models:['fixture-model']},{id:'claude_fixture',label:'Synthetic CLI',protocol:'cli_claude',api_source_id:'api_fixture',cli_api_protocol:'anthropic',base_url:'https://synthetic.invalid',auth:{mode:'bearer'},model:'fixture-model'}]}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false}));
  fs.writeFileSync(path.join(data,'settings.json'),JSON.stringify({default_provider:'claude_fixture',default_model:'fixture-model'}));
  server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--worker',path.join(root,'tests','cli_interactions_fake_worker.py'),'--idle-seconds','0'],{windowsHide:true,stdio:['ignore','ignore','pipe']});let stderr='';server.stderr.on('data',chunk=>stderr+=chunk);
  for(let i=0;i<100;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await delay(100);}assert(session,stderr);base='http://127.0.0.1:'+session.port;
  const directory=path.join(data,'project');fs.mkdirSync(directory);const project=(await api('/api/projects',{name:'交互验证项目',path:directory})).project;
  const chat=(await api('/api/chats',{project_id:project.id,provider:'claude_fixture',model:'fixture-model',title:'用户指定的初始标题'})).chat;
  browser=await chromium.launch({channel:'msedge',headless:true});const page=await browser.newPage({viewport:{width:1280,height:920}});page.setDefaultTimeout(15000);page.on('pageerror',error=>errors.push(error.message));
  page.on('request',req=>{if(new URL(req.url()).pathname==='/api/run/input')inputRequests.push(JSON.parse(req.postData()));});
  await page.route('**/*',route=>{
    const url=new URL(route.request().url());if(url.origin!==base)return route.abort();
    // UI-only Send now contract check. Actual ACP delivery is tested separately.
    if(url.pathname==='/api/run/input'){
      const body=JSON.parse(route.request().postData());
      if(body.send_now||body.text==='立即发送的合成草稿')return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify({id:body.input_id||'synthetic-immediate',kind:'note',send_now:true,delivery:'immediate'})});
    }
    return route.continue();
  });
  let releaseQuestion;
  const readyForQuestion=new Promise(resolve=>{releaseQuestion=resolve;});
  await page.route('**/api/run?*',async route=>{
    if(new URL(route.request().url()).origin!==base)return route.abort();
    const response=await route.fetch();
    const data=await response.json();
    if(data.events?.some(e=>e.name==='ask_user'&&e.status==='waiting'))await readyForQuestion;
    await route.fulfill({response});
  });
  await page.goto(base+'/#token='+session.token+'&chat='+chat.id);await page.waitForFunction(id=>state.chat?.id===id,chat.id);
  await page.locator('#promptInput').fill('开始合成 CLI 交互');await page.locator('#sendMessage').click();
  await page.waitForFunction(()=>document.querySelector('#chatTitle').textContent==='运行中更新的合成标题');
  assert(await page.evaluate(()=>state.runs.has(state.chat.id)),'title updates before the run finishes');
  assert.equal(await page.locator('.message-work').evaluate(n=>n.open),true,'live work opens by itself');
  assert((await page.locator('.process-details').innerText()).includes('公开过程甲'));
  const projectTitles=await page.locator('.project-branch .chat-name').allTextContents();assert(projectTitles.includes('运行中更新的合成标题'),'project sidebar title updates during run');
  await page.locator('#sidebarViewRecent').click();const recentTitles=await page.locator('.recent-group .chat-name').allTextContents();assert(recentTitles.includes('运行中更新的合成标题'),'recent sidebar title updates during run');await page.locator('#sidebarViewProjects').click();
  const runningTitles=await page.locator('.running-group .chat-name').allTextContents();assert(runningTitles.includes('运行中更新的合成标题'),'running sidebar title updates during run');
  assert(await page.locator('#sendNowRun').isHidden(),'sources without Send now do not advertise it');
  await page.evaluate(()=>{selectedProvider().supports_send_now=true;updateComposer();});
  await page.locator('#promptInput').fill('立即发送的合成草稿');assert(await page.locator('#sendNowRun').isHidden(),'one supplement button: no separate Send now');assert.equal(await page.locator('#steerRun').innerText(),'立即补充');
  await page.setViewportSize({width:390,height:820});await delay(350);
  const narrow=await page.evaluate(()=>{const button=$('steerRun').getBoundingClientRect(),composer=$('composer').getBoundingClientRect(),left=document.querySelector('.composer-left').getBoundingClientRect(),right=document.querySelector('.composer-right').getBoundingClientRect();return {width:innerWidth,scrollWidth:document.documentElement.scrollWidth,buttonLeft:button.left,buttonRight:button.right,composerLeft:composer.left,composerRight:composer.right,toolbarGroupsOverlap:left.right>right.left+1&&right.right>left.left+1&&left.bottom>right.top+1&&right.bottom>left.top+1};});
  fs.writeFileSync(path.join(output,'narrow-layout.json'),JSON.stringify(narrow,null,2));await page.screenshot({path:path.join(output,'send-now-narrow.png')});
  assert(!narrow.toolbarGroupsOverlap,'narrow composer controls must not overlap');assert(narrow.scrollWidth<=narrow.width+1);
  await page.setViewportSize({width:1280,height:920});
  await page.evaluate(()=>{selectedProvider().default_send_now=false;updateComposer();});
  assert.equal(await page.locator('#steerRun').innerText(),'排队');
  await page.locator('#promptInput').press('Control+Enter');
  await page.evaluate(()=>{selectedProvider().default_send_now=true;updateComposer();});
  await page.waitForFunction(()=>document.querySelector('#promptInput').value==='');
  assert.equal(inputRequests[0].text,'立即发送的合成草稿');assert.equal(inputRequests[0].send_now,true,'Ctrl+Enter overrides the default queue');assert(!inputRequests[0].input_id);
  assert((await page.locator('.interaction-note.followup').innerText()).includes('正在发送'));
  await page.evaluate(()=>{const run=state.runs.get(state.chat.id);run.inputs.delete('synthetic-immediate');run.tools=run.tools.filter(tool=>tool.call_id!=='note-synthetic-immediate');paintRun(run);});
  const png=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==','base64');const uploaded=await (await fetch(base+'/api/attachments?project_id='+project.id+'&name=shot.png',{method:'POST',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/octet-stream'},body:png})).json();await page.evaluate(file=>{composerDraft().attachments.push({...file,localId:'ui-'+file.id,status:'ready'});renderDraftAttachments();updateComposer();},uploaded.attachment);await page.locator('#promptInput').fill('补充：只处理合成文件');await page.locator('#runDeliveryMenu summary').click();await page.locator('#alternateDelivery').click();
  await page.getByText('你的补充 · 等待送达',{exact:true}).waitFor();assert((await page.locator('.interaction-note.followup').innerText()).includes('只处理合成文件'));assert.deepEqual(inputRequests[1].attachment_ids,[uploaded.attachment.id]);assert.equal(await page.locator('.interaction-note.followup .attachment-card').count(),1);assert.equal(await page.locator('#attachmentChips .attachment-card').count(),0,'sent attachments leave the draft');
  const queuedId=await page.evaluate(()=>[...state.runs.get(state.chat.id).inputs.keys()].find(id=>id!=='synthetic-immediate'));
  await page.locator('.interaction-note.followup').getByRole('button',{name:'Send now',exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('.interaction-note.followup').textContent.includes('正在发送'));
  assert.equal(inputRequests[2].send_now,true);assert.equal(inputRequests[2].input_id,queuedId);assert(!Object.hasOwn(inputRequests[2],'text'),'flushing a queued input reuses its identity without duplicating text');
  assert.equal(await page.locator('.interaction-note.followup > button').count(),0);
  const merged=await page.evaluate(()=>{
    const run={inputs:new Map(),tools:[]},note={id:'replayed',kind:'note',text:'测试'};
    applyRunInput(run,{...note,send_now:true});
    ackRunInputs(run,{ids:[note.id]});
    applyRunInput(run,{...note,send_now:false});
    return [run.tools.length,run.tools[0].send_now,run.tools[0].status,run.statusText];
  });
  assert.deepEqual(merged,[1,true,'complete','模型已收到你的补充']);
  await page.screenshot({path:path.join(output,'supplement-queued.png')});
  const selected=await page.locator('.process-segment .process-text').first().evaluate(node=>{
    getSelection().selectAllChildren(node);
    return getSelection().toString();
  });
  assert(selected.includes('公开过程甲'));releaseQuestion();
  await page.locator('.ask-card').waitFor();assert((await page.locator('.ask-question').innerText()).includes('合成任务选择'));
  assert.equal(await page.evaluate(()=>getSelection().toString()),selected,'the question must not destroy selected progress');
  assert.deepEqual(await page.locator('.ask-options button').allTextContents(),['方案甲','方案乙']);
  assert.equal(await page.locator('#steerRun').innerText(),'回答');
  await page.screenshot({path:path.join(output,'selected-progress-question.png')});
  await page.evaluate(()=>getSelection().removeAllRanges());
  await page.getByText('你的补充 · 已送达',{exact:true}).waitFor();
  await page.getByText(/公开过程乙/).first().waitFor();
  await page.locator('#promptInput').fill('方案乙');await page.locator('#promptInput').press('Control+Enter');
  await page.getByText('回答已提交，等待模型接收',{exact:true}).waitFor();
  await page.evaluate(()=>Promise.all([sendRunInput('重复回答一'),sendRunInput('重复回答二')]));
  assert.equal(inputRequests.length,4,'submitted question cannot be answered twice by the UI');assert.equal(inputRequests[3].expected_waiting,'synthetic-question');assert.equal(inputRequests[3].send_now,undefined);
  assert(await page.locator('#steerRun').isDisabled());assert.equal(await page.locator('.ask-options button').count(),0);
  assert.equal(await page.locator('.ask-card strong').innerText(),'回答已提交，等待模型接收');
  assert.equal(await page.locator('.ask-card .field-hint').count(),0,'no obsolete submission instructions after answering');
  assert(await page.locator('#runDeliveryMenu').isHidden(),'a question cannot be bypassed with Send now');
  const runId=await page.evaluate(()=>state.runs.get(state.chat.id).id);
  const duplicate=await request('/api/run/input',{run_id:runId,text:'重复回答',expected_waiting:'synthetic-question'});assert.equal(duplicate.status,400);assert.match(duplicate.data.error,/已提交/);
  await page.screenshot({path:path.join(output,'answer-submitted.png')});
  await page.waitForFunction(()=>!state.runs.has(state.chat.id));
  const saved=(await api('/api/chat?id='+chat.id)).chat,assistant=saved.messages.findLast(message=>message.role==='assistant');
  assert.equal(saved.title,'运行中更新的合成标题');assert.equal(assistant.status,'complete');
  assert.deepEqual(assistant.process.map(segment=>segment.text),['公开过程甲：正在查看合成输入。','公开过程乙：已读取补充，准备确认方案。']);
  assert(!assistant.content.includes('公开过程'),'public progress stays separate from the answer');
  assert.equal(assistant.tools.filter(tool=>tool.name==='user_followup').length,1);assert.equal(assistant.tools.find(tool=>tool.name==='user_followup').arguments.attachments[0].name,'shot.png');
  assert.equal(assistant.tools.find(tool=>tool.name==='ask_user').result.result.answer,'方案乙');
  await page.reload();await page.waitForFunction(id=>state.connected&&state.chat?.id===id,chat.id);
  await page.locator('.message-work-summary').click();
  const process=page.locator('.process-details');assert((await process.innerText()).includes('公开过程乙'));
  assert((await page.locator('.interaction-note.ask').innerText()).includes('方案乙'));assert((await page.locator('.interaction-note.followup').innerText()).includes('只处理合成文件'));
  assert.equal(await page.locator('.ask-card').count(),0);await page.screenshot({path:path.join(output,'saved-history.png')});
  assert.deepEqual(errors,[]);console.log('cli_interactions_http_ui OK');
}
main().catch(error=>{console.error(error);process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();if(server){try{await api('/api/shutdown',{});}catch{}for(let i=0;i<30&&server.exitCode===null;i++)await delay(100);if(server.exitCode===null)server.kill();await delay(200);}const resolved=path.resolve(data),temporaryRoot=path.resolve(os.tmpdir())+path.sep;if(resolved.startsWith(temporaryRoot)&&path.basename(resolved).startsWith('mw-cli-interactions-ui-'))fs.rmSync(resolved,{recursive:true,force:true});});
