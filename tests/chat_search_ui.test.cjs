// Real local server + headless browser; synthetic data only. The sidebar search finds a chat by a phrase from a
// reply deep inside it, shows the words around the hit and, once opened, scrolls to that message and flashes it.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),os=require('os'),path=require('path'),cp=require('child_process'),assert=require('assert');
const root=path.resolve(__dirname,'..'),data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-chat-search-ui-')),output=env.outputDir('chat-search');
const delay=ms=>new Promise(r=>setTimeout(r,ms));let server,browser,session,base;const errors=[];
const seed=`
import json, sys
from pathlib import Path
sys.path.insert(0, ${JSON.stringify(root)})
import mw_paths
from store import Store
data = Path(sys.argv[1]); (data / 'proj').mkdir(exist_ok=True)
store = Store(data)
project = store.add_project('搜索项目', data / 'proj')
chat = store.create_chat(project['id'], 'fixture', 'fixture-model', title='很长的一次排查')
target = None
for i in range(30):
    store.add_message(chat['id'], 'user', '第 %d 个问题：继续看日志' % i, 'fixture', 'fixture-model', status='complete')
    reply = store.add_message(chat['id'], 'assistant', '', 'fixture', 'fixture-model', status='pending')
    text = ('原因找到了：备份目录被另一个进程锁住，所以出现 WinError 32。' if i == 5 else '第 %d 轮：还没有发现问题。' % i)
    store.update_message(reply['id'], content=text, status='complete')
    if i == 5: target = reply['id']
other = store.create_chat(project['id'], 'fixture', 'fixture-model', title='无关的对话')
print(json.dumps({'chat': chat['id'], 'target': target, 'other': other['id']}))
`;
async function main(){
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'fixture',label:'Fixture',protocol:'chat_completions',base_url:'https://synthetic.invalid',model:'fixture-model',auth:{mode:'none'},models:['fixture-model']}]}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false}));
  const seeded=cp.spawnSync(env.pythonExe(),['-B','-c',seed,data],{encoding:'utf8',env:{...process.env,PYTHONIOENCODING:'utf-8'}});assert.equal(seeded.status,0,seeded.stderr);
  const ids=JSON.parse(seeded.stdout.trim().split('\n').pop());
  server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--idle-seconds','0'],{windowsHide:true,stdio:['ignore','ignore','pipe']});let stderr='';server.stderr.on('data',c=>stderr+=c);
  for(let i=0;i<100;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await delay(100);}assert(session,stderr);base='http://127.0.0.1:'+session.port;
  browser=await chromium.launch({channel:'msedge',headless:true});const page=await browser.newPage({viewport:{width:1280,height:860}});page.setDefaultTimeout(15000);page.on('pageerror',e=>errors.push(e.message));
  await page.goto(base+'/#token='+session.token+'&chat='+ids.other);await page.waitForFunction(id=>state.chat?.id===id,ids.other);
  await page.locator('#historySearch').fill('winerror 32');
  const row=page.locator('#chatList .recent-group .chat-row',{has:page.locator('.chat-match')});await row.waitFor();
  const excerpt=await row.locator('.chat-match').innerText();
  assert(excerpt.startsWith('模型：')&&excerpt.includes('被另一个进程锁住')&&excerpt.includes('WinError 32'),excerpt);
  assert.equal((await row.locator('.chat-match mark').innerText()).toLowerCase(),'winerror 32','the hit is marked');
  await page.screenshot({path:path.join(output,'search-excerpt.png')});
  // Chat contents arrive first; memories may arrive later. Finishing that request must not undo the search jump.
  let memoryFinished=false;
  await page.route('**/api/memories?*',async route=>{const response=await route.fetch();await delay(600);await route.fulfill({response});memoryFinished=true;});
  await row.locator('.chat-select').click();await page.waitForFunction(id=>state.chat?.id===id,ids.chat);
  await page.waitForFunction(id=>document.querySelector(`#messageList [data-message-id="${id}"]`)?.classList.contains('search-hit'),ids.target);
  for(let i=0;i<100&&!memoryFinished;i++)await delay(20);assert(memoryFinished,'delayed memories have finished');
  await delay(250);
  const visible=await page.evaluate(id=>{const n=document.querySelector(`#messageList [data-message-id="${id}"]`),box=n.getBoundingClientRect(),area=document.querySelector('#messageList').closest('.messages,.message-area,main')||document.body,view=area.getBoundingClientRect();return box.top>=view.top-2&&box.bottom<=view.bottom+2;},ids.target);
  assert(visible,'the matching message is scrolled into view');
  await page.screenshot({path:path.join(output,'search-reveal.png')});
  // Ordinary opening still starts at the newest message, and Ctrl-clicking a search result leaves this view alone.
  await page.unroute('**/api/memories?*');
  await page.evaluate(id=>loadChat(id),ids.chat);await delay(100);
  assert(await page.evaluate(()=>{const area=document.querySelector('#messagesScroll');return area.scrollHeight-area.scrollTop-area.clientHeight<5;}),'ordinary opening scrolls to the bottom');
  await page.evaluate(()=>{window.__searchOpened=[];window.open=(...args)=>{window.__searchOpened.push(args);return null;};});
  await row.locator('.chat-select').click({modifiers:['Control']});await delay(150);
  assert.equal(await page.evaluate(()=>window.__searchOpened.length),1,'Ctrl-click opens a new window');
  assert(await page.evaluate(()=>{const area=document.querySelector('#messagesScroll');return area.scrollHeight-area.scrollTop-area.clientHeight<5;}),'Ctrl-click does not move the current conversation');
  assert.deepEqual(errors,[]);console.log('chat_search_ui OK: '+output);
}
main().catch(e=>{console.error(e);if(errors.length)console.error('page errors:',errors.join(' | '));process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();if(server){try{await fetch(base+'/api/shutdown',{method:'POST',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:'{}'});}catch{}for(let i=0;i<30&&server.exitCode===null;i++)await delay(100);if(server.exitCode===null)server.kill();await delay(200);}const r=path.resolve(data),tmp=path.resolve(os.tmpdir())+path.sep;if(r.startsWith(tmp)&&path.basename(r).startsWith('mw-chat-search-ui-'))fs.rmSync(r,{recursive:true,force:true});});
