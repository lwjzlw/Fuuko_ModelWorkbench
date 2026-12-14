// Isolated real HTTP/browser test: a typed draft survives closing the window (fresh browser context, no sessionStorage).
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),os=require('os'),path=require('path'),cp=require('child_process'),assert=require('assert');
const root=path.resolve(__dirname,'..'),data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-drafts-ui-'));
const delay=ms=>new Promise(r=>setTimeout(r,ms));
let server,browser,session,base;const errors=[];
async function api(route,body){const response=await fetch(base+route,{method:body===undefined?'GET':'POST',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});const json=await response.json();assert.equal(response.status,200,JSON.stringify(json));return json;}
async function open(chat){const context=await browser.newContext({viewport:{width:1280,height:900}});const page=await context.newPage();page.setDefaultTimeout(15000);page.on('pageerror',e=>errors.push(e.message));await page.goto(base+'/#token='+session.token+'&chat='+chat.id);await page.locator('#promptInput').waitFor();await page.waitForFunction(id=>state.chat?.id===id,chat.id);return {context,page};}
async function main(){
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'api_fixture',label:'Synthetic API',protocol:'anthropic',base_url:'https://synthetic.invalid',model:'fixture-model',auth:{mode:'none'},models:['fixture-model']}]}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false}));
  server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--idle-seconds','0'],{windowsHide:true,stdio:['ignore','ignore','pipe']});let stderr='';server.stderr.on('data',c=>stderr+=c);
  for(let i=0;i<100;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await delay(100);}assert(session,stderr);base='http://127.0.0.1:'+session.port;
  const directory=path.join(data,'project');fs.mkdirSync(directory);const project=(await api('/api/projects',{name:'草稿验证',path:directory})).project;
  const chat=(await api('/api/chats',{project_id:project.id,provider:'api_fixture',model:'fixture-model',title:'草稿对话'})).chat;
  browser=await chromium.launch({channel:'msedge',headless:true});
  let {context,page}=await open(chat);
  await page.locator('#promptInput').fill('写到一半的长消息，关窗后要还在');
  await page.locator('#draftStatus',{hasText:'草稿已保存'}).waitFor();
  const saved=(await api('/api/drafts')).drafts;assert.equal(saved.length,1);assert.equal(saved[0].chat_key,chat.id);
  await context.close();
  ({context,page}=await open(chat));
  await page.waitForFunction(()=>document.querySelector('#promptInput').value.length>0);
  assert.equal(await page.locator('#promptInput').inputValue(),'写到一半的长消息，关窗后要还在');
  assert((await page.locator('#draftStatus').innerText()).includes('草稿已保存'));
  // Clearing the box removes the server draft.
  await page.locator('#promptInput').fill('');
  for(let i=0;i<40&&(await api('/api/drafts')).drafts.length;i++)await delay(100);
  assert.equal((await api('/api/drafts')).drafts.length,0);
  await context.close();
  assert.deepEqual(errors,[]);console.log('composer_drafts_http_ui OK');
}
main().catch(error=>{console.error(error);process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();if(server){try{await api('/api/shutdown',{});}catch{}for(let i=0;i<30&&server.exitCode===null;i++)await delay(100);if(server.exitCode===null)server.kill();await delay(200);}const resolved=path.resolve(data),tmp=path.resolve(os.tmpdir())+path.sep;if(resolved.startsWith(tmp)&&path.basename(resolved).startsWith('mw-drafts-ui-'))fs.rmSync(resolved,{recursive:true,force:true});});
