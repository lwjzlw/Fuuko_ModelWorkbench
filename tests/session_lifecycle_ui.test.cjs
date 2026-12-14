// Real isolated HTTP/send/fake-worker lifecycle; zero production/model requests.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright(),fs=require('fs'),os=require('os'),path=require('path'),cp=require('child_process'),assert=require('assert');
const root=path.resolve(__dirname,'..'),data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-lifecycle-ui-')),delay=ms=>new Promise(r=>setTimeout(r,ms));
let server,browser,session,base;const errors=[];
async function api(route,body){const r=await fetch(base+route,{method:body?'POST':'GET',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});const d=await r.json();assert.equal(r.status,200,JSON.stringify(d));return d;}
async function main(){
 fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'fixture',label:'Offline',protocol:'chat_completions',base_url:'https://synthetic.invalid',model:'fixture-model',auth:{mode:'none'},models:['fixture-model']}]}));
 fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false}));
 server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--worker',path.join(root,'tests','ui_fake_worker.py'),'--idle-seconds','0'],{windowsHide:true,stdio:['ignore','ignore','pipe']});let stderr='';server.stderr.on('data',x=>stderr+=x);
 for(let i=0;i<100;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await delay(100);}assert(session,stderr);base='http://127.0.0.1:'+session.port;
 const dir=path.join(data,'project');fs.mkdirSync(dir);const project=(await api('/api/projects',{name:'Synthetic lifecycle',path:dir})).project;
 const chat=(await api('/api/chats',{project_id:project.id,provider:'fixture',model:'fixture-model'})).chat;
 browser=await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true});const page=await browser.newPage({viewport:{width:1280,height:800}});page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/*',r=>new URL(r.request().url()).origin===base?r.continue():r.abort());
 await page.goto(base+'/#token='+session.token);await page.waitForFunction(()=>state.connected&&window.MWOrganization);
 await page.evaluate(id=>loadChat(id),chat.id);await page.waitForFunction(()=>document.querySelector('#currentWorkItem').textContent.includes('未分类'));
 await page.locator('#promptInput').fill('请帮我\n整理当前会话的工作项。保留旧数据');await page.evaluate(()=>sendMessage());
 await page.waitForFunction(()=>state.chat?.title_source==='auto'&&state.chat.messages.some(m=>m.role==='assistant'&&m.status==='complete'),{},{timeout:15000});
 const item=(await api('/api/work-item/for-chat?chat_id='+chat.id)).item;assert(item);assert.equal(item.state,'triage');assert.equal((await api('/api/chat?id='+chat.id)).chat.title,'整理当前会话的工作项');
 await page.waitForFunction(title=>document.querySelector('#currentWorkItem').textContent.includes(title),item.title,{timeout:2000});
 await api('/api/work-item/update',{id:item.id,revision:item.revision,next_action:'Synthetic next action'});await page.evaluate(id=>loadChat(id),chat.id);
 await page.waitForFunction(()=>document.querySelector('#currentWorkItem').textContent.includes('Synthetic next action'),{},{timeout:2000});
 // A delayed end-of-run notification can also arrive after the last updateView().
 const latest=(await api('/api/work-item/for-chat?chat_id='+chat.id)).item;
 await api('/api/work-item/update',{id:item.id,revision:latest.revision,next_action:'After final render'});
 await page.evaluate(id=>workTreeChanged(id,true),chat.id);
 await page.waitForFunction(()=>document.querySelector('#currentWorkItem').textContent.includes('After final render'),{},{timeout:2000});
 assert.equal((await api('/api/work-items?project_id='+project.id)).items.length,1);assert.deepEqual(errors,[]);console.log('session_lifecycle_ui OK: first HTTP send creates item/title and same-chat reload refreshes organization');
}
main().catch(e=>{console.error(e);process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();if(server){try{await api('/api/shutdown',{});}catch{}for(let i=0;i<30&&server.exitCode===null;i++)await delay(100);if(server.exitCode===null)server.kill();await delay(200);}fs.rmSync(data,{recursive:true,force:true});});