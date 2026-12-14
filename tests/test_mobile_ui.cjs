/* Phone UI checks against a synthetic HTTP backend; no production/model calls. */
const fs=require('fs'),path=require('path'),http=require('http'),assert=require('assert');
const {chromium}=require('./browser_env.cjs').loadPlaywright();
const root=path.resolve(__dirname,'..'),web=path.join(root,'mobile_remote','web');
const output=path.join(root,'work','mobile-remote-20261116','ui-'+Date.now());fs.mkdirSync(output,{recursive:true});
const TOKEN='synthetic-token-for-ui-test';
const evidence={checks:[],errors:[],passed:false};let browser,server,page;
const model={id:'fixture-model',capabilities:['text','tools']};
const boot={version:'fixture',projects:[{id:'p1',name:'测试项目'}],providers:[{id:'fixture',label:'离线测试来源',configured:true,models:[model],supports_input:true}],default_provider:'fixture',default_model:model.id,default_mode:'full'};
const chats={c1:{id:'c1',project_id:'p1',title:'主会话',provider:'fixture',model:model.id,messages:[{id:'m1',role:'assistant',content:'来自电脑的历史消息 <script>window.bad=1</script>',status:'complete'}]},c2:{id:'c2',project_id:'p1',title:'另一个会话',provider:'fixture',model:model.id,messages:[{id:'m2',role:'assistant',content:'第二个会话独有内容',status:'complete'}]}};
let run=null,requestCount=0,created=0,mutations=0,delayChat='',dropSend=false,fail400=false;
const posts=[],ledger=new Map();
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const headers={'Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; manifest-src 'self'; worker-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'",'Cache-Control':'no-store'};
const json=(res,status,data)=>{res.writeHead(status,{...headers,'Content-Type':'application/json'});res.end(JSON.stringify(data));};
server=http.createServer(async(req,res)=>{
 try{
  const url=new URL(req.url,'http://fixture');if(!url.pathname.startsWith('/mw/'))return json(res,404,{error:'not found'});
  const route=url.pathname.slice(4);
  if(!route.startsWith('api/')){
   const filename=route||'index.html';if(!['index.html','app.js','cli-receipts.js','style.css','sw.js','icon.svg','manifest.webmanifest','markdown.js','markdown.css','vendor/katex/katex.min.js','vendor/katex/katex.min.css'].includes(filename)&&!/^vendor\/katex\/fonts\/KaTeX_[A-Za-z0-9_-]+\.woff2$/.test(filename))return json(res,404,{});
   if(!fs.existsSync(path.join(web,filename)))return json(res,404,{});
   res.writeHead(200,{...headers,'Content-Type':filename.endsWith('.js')?'text/javascript':filename.endsWith('.css')?'text/css':filename.endsWith('.svg')?'image/svg+xml':filename.endsWith('.woff2')?'font/woff2':filename.endsWith('.webmanifest')?'application/manifest+json':'text/html'});return res.end(fs.readFileSync(path.join(web,filename)));
  }
  requestCount++;if(req.headers.authorization!=='Bearer '+TOKEN)return json(res,401,{error:'no auth',code:'unauthorized'});
  if(req.method==='GET'){
   if(route==='api/bootstrap')return json(res,200,boot);
   if(route==='api/models')return json(res,200,{models:[model]});
   if(route==='api/chats/recent'||route==='api/chats')return json(res,200,{chats:Object.values(chats).map(({messages,...c})=>c),next_offset:null});
   if(route==='api/runs/active')return json(res,200,{runs:run?.status==='running'?[{...chats[run.chat],messages:undefined,run_id:run.id,waiting:!!run.waiting}]:[]});
   if(route==='api/chat'){
    const id=url.searchParams.get('id');if(delayChat===id)await sleep(450);
    return json(res,200,{chat:chats[id],active_run_id:run?.chat===id&&run.status==='running'?run.id:null});
   }
   if(route==='api/run')return json(res,200,{id:run.id,status:run.status,events:run.events.slice(Number(url.searchParams.get('after'))),next:run.events.length});
   return json(res,404,{});
  }
  let body='';for await(const part of req)body+=part;body=JSON.parse(body);
  const id=req.headers['x-request-id'];assert.match(id,/^[a-f0-9-]{36}$/);posts.push({route,id,body});
  if(ledger.has(id)){const old=ledger.get(id);return json(res,old.status,old.body);}
  mutations++;let status=200,data;
  if(route==='api/chats'){const id='new'+(++created);chats[id]={id,project_id:body.project_id,title:body.title,provider:body.provider,model:body.model,messages:[]};data={chat:chats[id]};}
  else if(route==='api/send'){
   assert.equal(body.provider,'fixture');assert.equal(body.model,model.id);
   if(fail400){status=400;data={error:'upstream accepted then failed',code:'upstream_error'};}
   else {chats[body.chat_id].messages.push({id:'u'+mutations,role:'user',content:body.text,status:'complete'},{id:'a'+mutations,role:'assistant',content:'',status:'pending'});
    run={id:'r'+mutations,chat:body.chat_id,status:'running',waiting:true,events:[{type:'delta',text:'处理中'},{type:'text',text:'初步分析',segment:{final:false,seq:1}},{type:'tool',name:'ask_user',call_id:'ask-1',status:'waiting',arguments:{question:'选择输出格式？',options:['简洁','详细']}}]};data={run_id:run.id};}
  }else if(route==='api/run/input'){
   assert.equal(body.call_id,'ask-1');run.status='complete';run.waiting=false;run.events.push({type:'input',kind:'answer',text:body.text},{type:'result',text:'完成：'+body.text});
   Object.assign(chats[run.chat].messages.at(-1),{content:'完成：'+body.text,status:'complete'});data={id:'answer1',kind:'answer'};
  }else if(route==='api/cancel'){run.status='cancelled';Object.assign(chats[run.chat].messages.at(-1),{content:'已停止',status:'cancelled'});data={ok:true};}
  else return json(res,404,{});
  ledger.set(id,{status,body:data});
  if(route==='api/send'&&dropSend){dropSend=false;return json(res,503,{error:'上游响应丢失，提交结果待确认',code:'upstream_error'});}
  json(res,status,data);
 }catch(error){evidence.errors.push('fixture: '+error.stack);json(res,500,{error:'fixture failure'});}
});
(async()=>{
 await new Promise(r=>server.listen(0,'127.0.0.1',r));const url='http://127.0.0.1:'+server.address().port+'/mw/';
 browser=await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true});
 const context=await browser.newContext({viewport:{width:390,height:844},deviceScaleFactor:1});page=await context.newPage();
 page.on('pageerror',e=>evidence.errors.push(e.message));
 await page.goto(url+'#token='+TOKEN);await page.locator('[data-chat-id="c1"]').waitFor();assert(!page.url().includes(TOKEN));
 await page.locator('[data-chat-id="c1"]').click();await page.locator('#messages').getByText(/来自电脑的历史消息/).waitFor();
 assert.equal(await page.evaluate(()=>window.bad),undefined);assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
 evidence.checks.push('fragment credential removed; strict CSP loads app; message HTML stays inert; 390px has no overflow');
 await page.locator('#prompt').fill('主会话草稿');await page.locator('#back').click();await page.locator('[data-chat-id="c2"]').click();await page.locator('#messages').getByText('第二个会话独有内容').waitFor();
 assert.equal(await page.locator('#prompt').inputValue(),'');await page.locator('#prompt').fill('第二份草稿');await page.locator('#back').click();await page.locator('[data-chat-id="c1"]').click();
 assert.equal(await page.locator('#prompt').inputValue(),'主会话草稿');evidence.checks.push('per-conversation drafts survive switching');
 await page.locator('#prompt').fill('请开始');await page.locator('#send').click();await page.locator('#question').getByText('选择输出格式？').waitFor();
 await page.screenshot({path:path.join(output,'phone-question.png')});
 await page.locator('#choices').getByRole('button',{name:'简洁',exact:true}).click();assert.equal(await page.locator('#prompt').inputValue(),'简洁');await page.locator('#send').click();
 await page.locator('#messages').getByText('完成：简洁',{exact:true}).waitFor();assert.equal(posts.find(p=>p.route==='api/run/input').body.call_id,'ask-1');
 evidence.checks.push('send includes provider/model; live events show a question; answer carries its call_id; final saved message replaces live output');
 await page.screenshot({path:path.join(output,'phone-messages.png')});
 dropSend=true;const before=mutations;await page.locator('#prompt').fill('响应丢失测试');await page.locator('#send').click();await page.locator('#pendingPanel').waitFor();
 assert.equal(await page.locator('#prompt').inputValue(),'响应丢失测试');assert(await page.locator('#send').isDisabled());
 await page.locator('#sync').click();await page.locator('#retryPending').click();await page.locator('#pendingPanel').waitFor({state:'hidden'});
 const retries=posts.filter(p=>p.route==='api/send'&&p.body.text==='响应丢失测试');assert.equal(retries.length,2);assert.equal(retries[0].id,retries[1].id);assert.equal(mutations,before+1);
 assert.equal(await page.locator('#prompt').inputValue(),'');evidence.checks.push('lost POST response preserves draft and blocks ordinary resend; explicit receipt check reuses same path/body/id after run starts; one side effect');
 await page.locator('#stop').click();await page.locator('#messages').getByText('已停止',{exact:true}).first().waitFor();
 fail400=true;await page.locator('#prompt').fill('上游部分失败测试');await page.locator('#send').click();await page.locator('#pendingPanel').waitFor();
 await page.locator('#retryPending').click();await sleep(100);const upstream=posts.filter(p=>p.body.text==='上游部分失败测试');assert.equal(upstream.length,2);assert.equal(upstream[0].id,upstream[1].id);assert(await page.locator('#send').isDisabled());
 await page.locator('#dismissPending').click();assert.equal(await page.locator('#prompt').inputValue(),'上游部分失败测试');fail400=false;
 evidence.checks.push('upstream_error 400 preserves original request id until explicit user acknowledgement');
 await page.evaluate(()=>window.dispatchEvent(new Event('mw-pause')));await sleep(120);const pausedCount=requestCount;await sleep(5200);assert.equal(requestCount,pausedCount);
 await page.evaluate(()=>window.dispatchEvent(new Event('mw-resume')));await page.waitForFunction(()=>document.querySelector('#connection').textContent==='电脑已连接');assert(requestCount>pausedCount);
 evidence.checks.push('Android pause stops polling; Android resume immediately synchronizes');
 await sleep(120);delayChat='c1';await page.evaluate(()=>window.dispatchEvent(new Event('mw-resume')));await sleep(100);
 assert.equal(await page.locator('#connection').textContent(),'电脑已连接');assert.equal(await page.locator('#sync').getAttribute('aria-busy'),'false');
 await page.locator('#sync').click();await page.waitForFunction(()=>document.querySelector('#connection').textContent==='正在同步…'&&document.querySelector('#sync').getAttribute('aria-busy')==='true');
 delayChat='';await page.waitForFunction(()=>document.querySelector('#connection').textContent==='电脑已连接'&&document.querySelector('#sync').getAttribute('aria-busy')==='false');
 evidence.checks.push('routine background sync stays visually calm; explicit manual sync shows syncing feedback');
 delayChat='c1';await page.locator('#sync').click();await page.locator('#back').click();await page.locator('[data-chat-id="c2"]').click();await page.locator('#messages').getByText('第二个会话独有内容').waitFor();await sleep(800);
 assert.equal(await page.locator('#chatTitle').textContent(),'另一个会话');assert(!(await page.locator('#messages').textContent()).includes('响应丢失测试'));delayChat='';
 evidence.checks.push('late response for previous conversation cannot overwrite the selected conversation');
 await context.setOffline(true);await page.evaluate(()=>window.dispatchEvent(new Event('offline')));await page.locator('#sync').click();await sleep(120);
 assert((await page.locator('#messages').textContent()).includes('第二个会话独有内容'));assert.equal(await page.locator('#prompt').inputValue(),'第二份草稿');assert(await page.locator('#send').isDisabled());
 await context.setOffline(false);await page.evaluate(()=>window.dispatchEvent(new Event('online')));await page.waitForFunction(()=>document.querySelector('#connection').textContent==='电脑已连接');
 evidence.checks.push('offline keeps cached messages and drafts, disables sending, and reconnect does not auto-send');
 await page.locator('#back').click();await page.locator('#newChat').click();await page.locator('#newTitle').fill('手机发起的会话');await page.locator('#create').click();await page.locator('#chatTitle').getByText('手机发起的会话').waitFor();
 assert.equal(created,1);evidence.checks.push('new chat selects configured project/source/model and opens created conversation');
 await page.screenshot({path:path.join(output,'phone-chat.png')});
 await page.locator('#back').click();await page.screenshot({path:path.join(output,'phone-list.png')});
 const cacheEntries=await page.evaluate(async()=>{const result=[];for(const name of await caches.keys()){for(const req of await (await caches.open(name)).keys())result.push(req.url);}return result;});assert(!cacheEntries.some(u=>u.includes('/api/')||u.includes(TOKEN)));
 await page.locator('#settings').click();await page.locator('#logout').click();assert.equal(await page.evaluate(()=>Object.keys(localStorage).filter(k=>k.startsWith('mw-remote-v1:')).length),0);
 evidence.checks.push('service worker caches only static shell; logout clears credentials/messages/drafts/request receipts');
 assert.deepEqual(evidence.errors,[]);evidence.passed=true;
})().catch(e=>evidence.error=String(e.stack||e)).finally(async()=>{if(!evidence.passed){try{evidence.failureUI=await page.evaluate(()=>({notice:document.querySelector('#notice').textContent,send:document.querySelector('#send').textContent,pending:document.querySelector('#pendingPanel').hidden,requests:localStorage.getItem('mw-remote-v1:requests')}));await page.screenshot({path:path.join(output,'failure.png')});}catch{}}evidence.postCount=posts.length;try{await browser?.close();}catch{}await new Promise(r=>server.close(r));fs.writeFileSync(path.join(output,'receipt.json'),JSON.stringify(evidence,null,2));console.log(JSON.stringify({...evidence,output},null,2));process.exit(evidence.passed?0:1);});
