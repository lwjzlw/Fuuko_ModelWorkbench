// Real browser + server: the conversation-bar work chip and an open work map follow what a run writes to the work tree,
// without switching chats or reloading: a plan reported mid-run (tool event), a change seen only when the run ends,
// and a run that ends in another chat while the map is open; a continuation (接续) shows its source's node at once.
// Synthetic seeded data, offline fake worker.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),os=require('os'),path=require('path'),cp=require('child_process'),assert=require('assert');
const root=path.resolve(__dirname,'..'),data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-work-map-sync-'));
const delay=ms=>new Promise(r=>setTimeout(r,ms));let server,browser,session,base;const errors=[];
async function api(route,body){const r=await fetch(base+route,{method:body===undefined?'GET':'POST',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});const j=await r.json();assert(r.ok,route+': '+JSON.stringify(j));return j;}
async function main(){
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'api_fixture',label:'Synthetic API',protocol:'anthropic',base_url:'https://synthetic.invalid',model:'fixture-model',auth:{mode:'none'},models:['fixture-model']}]}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false}));
  const seeded=cp.spawnSync(env.pythonExe(),['-B',path.join(__dirname,'work_graph_seed.py'),data],{encoding:'utf8',env:{...process.env,PYTHONIOENCODING:'utf-8'}});assert.equal(seeded.status,0,seeded.stderr);
  const seed=JSON.parse(seeded.stdout.trim().split('\n').pop()),mapNode=seed.nodes['工作台/界面/工作地图'],mapChat=seed.chats['做工作地图'];
  server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--worker',path.join(__dirname,'ui_fake_worker.py'),'--idle-seconds','0'],{windowsHide:true,stdio:['ignore','ignore','pipe']});let stderr='';server.stderr.on('data',c=>stderr+=c);
  for(let i=0;i<100;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await delay(100);}assert(session,stderr);base='http://127.0.0.1:'+session.port;
  browser=await chromium.launch({channel:'msedge',headless:true});const page=await browser.newPage({viewport:{width:1440,height:950}});page.setDefaultTimeout(15000);page.on('pageerror',e=>errors.push(e.message));
  await page.goto(base+'/#token='+session.token+'&chat='+mapChat);await page.waitForFunction(id=>state.chat?.id===id,mapChat);
  const chipText=()=>page.locator('#goalChip').innerText();
  const mapProgress=id=>page.evaluate(id=>{const n=MWWorkMap.state.byId?.get(id);return n?n.progress.done+'/'+n.progress.total:'(none)';},id);
  const send=async text=>{await page.locator('#promptInput').fill(text);await page.locator('#sendMessage').click();await page.waitForFunction(()=>!document.querySelector('#stopRun').hidden);};
  const idle=()=>page.waitForFunction(()=>document.querySelector('#stopRun').hidden&&!state.runs.size,null,{timeout:10000});
  await page.locator('#goalChip:not([hidden])').waitFor();assert((await chipText()).includes('2/3'),await chipText());

  // 1. A plan the run reports mid-run (session_organize through toolbox_call): the chip follows while the run goes on.
  await send('测试工作树计划');
  await page.waitForFunction(()=>document.querySelector('#goalChip').innerText.includes('3/3')&&!document.querySelector('#stopRun').hidden,null,{timeout:2500})
    .catch(async()=>{throw new Error('chip did not follow the mid-run plan: '+await chipText());});
  await idle();

  // 2. A change no event announced: the chip and the open map pick it up when the run ends.
  await page.evaluate(()=>MWWorkMap.open());await page.waitForFunction(id=>MWWorkMap.state.byId?.get(id)?.progress.done===3,mapNode);
  await send('测试工作树收尾');await idle();
  await page.waitForFunction(()=>document.querySelector('#goalChip').innerText.includes('1/4'),null,{timeout:3000})
    .catch(async()=>{throw new Error('chip after the run: '+await chipText());});
  await page.waitForFunction(id=>MWWorkMap.state.byId?.get(id)?.progress.total===4,mapNode,{timeout:3000})
    .catch(async()=>{throw new Error('open map after the run: '+await mapProgress(mapNode));});

  // 3. The run ends while another chat is shown: the open map still reloads; that chat's own chip is untouched.
  await send('测试工作树后台');
  const other=seed.chats['整理按钮'];await page.evaluate(()=>{window.__mapData=MWWorkMap.state.data;});
  await page.evaluate(id=>loadChat(id),other);await page.waitForFunction(id=>state.chat?.id===id,other);
  await page.waitForFunction(()=>MWWorkMap.state.data!==window.__mapData);// the switch itself reloads the open map
  assert(await page.evaluate(()=>MWWorkMap.state.open),'the map stays open across the chat switch');
  assert.equal(await mapProgress(mapNode),'1/4','the switch reload comes before the background run writes');
  await page.waitForFunction(()=>!state.runs.size,null,{timeout:10000});
  await page.waitForFunction(id=>MWWorkMap.state.byId?.get(id)?.progress.done===2,mapNode,{timeout:3000})
    .catch(async()=>{throw new Error('open map after a background run: '+await mapProgress(mapNode));});
  assert((await chipText()).includes('按钮整理'),'chip shows the current chat: '+await chipText());
  const saved=(await api('/api/work-node?id='+mapNode)).node;assert.deepEqual(saved.steps.map(s=>s.status),['done','done','pending','pending']);

  // 4. A continuation (接续) starts on its source chat's node: the chip shows it at once, before anything is filed.
  const follow=(await api('/api/chat/continue',{source_chat_id:mapChat})).chat;
  await page.evaluate(id=>loadChat(id),follow.id);await page.waitForFunction(id=>state.chat?.id===id,follow.id);
  await page.waitForFunction(()=>{const c=document.querySelector('#goalChip');return c&&!c.hidden&&c.innerText.includes('界面 / 工作地图');},null,{timeout:5000})
    .catch(async()=>{throw new Error('continuation chip: '+await chipText());});
  assert.equal((await api('/api/work-node/for-chat?chat_id='+follow.id)).node.id,mapNode);
  assert.deepEqual(errors,[]);console.log('work_map_sync_ui OK');
}
main().catch(e=>{console.error(e);if(errors.length)console.error('page errors:',errors.join(' | '));process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();if(server){try{await api('/api/shutdown',{});}catch{}for(let i=0;i<30&&server.exitCode===null;i++)await delay(100);if(server.exitCode===null)server.kill();await delay(200);}const r=path.resolve(data),tmp=path.resolve(os.tmpdir())+path.sep;if(r.startsWith(tmp)&&path.basename(r).startsWith('mw-work-map-sync-'))fs.rmSync(r,{recursive:true,force:true});});
