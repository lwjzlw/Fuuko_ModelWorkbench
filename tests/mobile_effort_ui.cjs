/* Phone reasoning-effort chip against a synthetic backend; no production/model calls. */
const fs=require('fs'),path=require('path'),http=require('http'),assert=require('assert');
const env=require('./browser_env.cjs');const {chromium}=env.loadPlaywright();
const root=path.resolve(__dirname,'..'),web=path.join(root,'mobile_remote','web'),output=env.outputDir('mobile-effort');
const TOKEN='synthetic-token-for-effort-test';
const evidence={checks:[],errors:[],passed:false};let browser,server;
const now=new Date().toISOString();
const boot={version:'fixture',projects:[{id:'p1',name:'测试项目'}],default_provider:'ant',default_model:'claude-opus-fixture',default_mode:'full',
  providers:[{id:'ant',label:'合成 Anthropic',configured:true,models:[{id:'claude-opus-fixture'}],supports_input:true},
             {id:'agy_cli',label:'agy',configured:true,models:[{id:'gemini-4-neon-low'},{id:'gemini-4-neon-high'}],supports_input:false}]};
const chats={
  c1:{id:'c1',project_id:'p1',title:'Anthropic 会话',provider:'ant',model:'claude-opus-fixture',effort:'',updated_at:now,messages:[{id:'m1',role:'assistant',content:'历史',status:'complete'}]},
  c2:{id:'c2',project_id:'p1',title:'agy 会话',provider:'agy_cli',model:'gemini-4-neon-high',effort:'',updated_at:now,messages:[{id:'m2',role:'assistant',content:'历史 2',status:'complete'}]}};
const caps={
  'ant\nclaude-opus-fixture':{provider:'ant',model:'claude-opus-fixture',executor:'anthropic',executor_label:'Anthropic 接口',default:'medium',default_label:'中',mode:'level',current:'',note:'未实测',
    options:[{value:'low',label:'低',status:'unverified'},{value:'medium',label:'中',status:'unverified'},{value:'high',label:'高',status:'unverified'}]},
  'agy_cli\ngemini-4-neon-high':{provider:'agy_cli',model:'gemini-4-neon-high',executor:'agy',executor_label:'agy',default:'',default_label:'',mode:'variant',current:'high',note:'按模型变体切换',
    options:[{value:'low',label:'低',status:'verified',model:'gemini-4-neon-low'},{value:'high',label:'高',status:'verified',model:'gemini-4-neon-high'}]},
  'agy_cli\ngemini-4-neon-low':{provider:'agy_cli',model:'gemini-4-neon-low',executor:'agy',executor_label:'agy',default:'',default_label:'',mode:'variant',current:'low',note:'按模型变体切换',
    options:[{value:'low',label:'低',status:'verified',model:'gemini-4-neon-low'},{value:'high',label:'高',status:'verified',model:'gemini-4-neon-high'}]}};
const posts=[];let activeRun='';
const headers={'Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; manifest-src 'self'; worker-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'",'Cache-Control':'no-store'};
const json=(res,status,data)=>{res.writeHead(status,{...headers,'Content-Type':'application/json'});res.end(JSON.stringify(data));};
const listed=()=>Object.values(chats).map(({messages,...c})=>c);
server=http.createServer(async(req,res)=>{
  const url=new URL(req.url,'http://fixture');if(!url.pathname.startsWith('/mw/'))return json(res,404,{});
  const route=url.pathname.slice(4);
  if(!route.startsWith('api/')){
    const name=route||'index.html',file=path.join(web,name);
    if(!file.startsWith(web)||!fs.existsSync(file)||!fs.statSync(file).isFile())return json(res,404,{});
    res.writeHead(200,{...headers,'Content-Type':name.endsWith('.js')?'text/javascript':name.endsWith('.css')?'text/css':name.endsWith('.svg')?'image/svg+xml':name.endsWith('.json')||name.endsWith('.webmanifest')?'application/json':'text/html'});
    return res.end(fs.readFileSync(file));
  }
  if(req.headers.authorization!=='Bearer '+TOKEN)return json(res,401,{error:'no',code:'unauthorized'});
  if(req.method==='GET'){
    if(route==='api/bootstrap')return json(res,200,boot);
    if(route==='api/chats/recent'||route==='api/chats')return json(res,200,{chats:listed(),next_offset:null});
    if(route==='api/runs/active')return json(res,200,{runs:activeRun?[{id:activeRun,chat_id:'c1',status:'running'}]:[]});
    if(route==='api/chat')return json(res,200,{chat:chats[url.searchParams.get('id')],active_run_id:activeRun||null});
    if(route==='api/run'){activeRun='';caps['ant\nclaude-opus-fixture'].options.find(o=>o.value==='high').status='verified';return json(res,200,{status:'complete',events:[],next:1});}
    if(route==='api/effort'){const cap=caps[url.searchParams.get('provider')+'\n'+url.searchParams.get('model')];return cap?json(res,200,cap):json(res,400,{error:'unknown'});}
    if(route==='api/models')return json(res,200,{models:[]});
    return json(res,200,{});
  }
  let body='';for await(const chunk of req)body+=chunk;const data=JSON.parse(body||'{}');posts.push({route,data});
  if(route==='api/chat/update'){const chat=chats[data.id];for(const k of ['effort','provider','model'])if(k in data)chat[k]=data[k];return json(res,200,{chat});}
  if(route==='api/send'){activeRun='r1';return json(res,200,{run_id:'r1'});}
  return json(res,200,{ok:true});
});
(async()=>{
  await new Promise(r=>server.listen(0,'127.0.0.1',r));const base='http://127.0.0.1:'+server.address().port+'/mw/';
  browser=await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true});
  for(const [scheme,width] of [['light',390],['dark',320]]){
    chats.c1.effort='';chats.c2.model='gemini-4-neon-high';caps['ant\nclaude-opus-fixture'].options.find(o=>o.value==='high').status='unverified';
    const ctx=await browser.newContext({viewport:{width,height:780},deviceScaleFactor:2,colorScheme:scheme,hasTouch:true,isMobile:true});
    const page=await ctx.newPage();page.on('pageerror',e=>evidence.errors.push(e.message));
    await page.goto(base+'#token='+TOKEN);await page.locator('[data-chat-id="c1"]').click();
    await page.locator('#effortChip').waitFor({state:'visible'});
    assert.equal(await page.locator('#effortText').textContent(),'默认');
    assert.deepEqual(await page.locator('#effortSelect option').allTextContents(),['默认（中）','低 · 未实测','中 · 未实测','高 · 未实测']);
    await page.waitForTimeout(400);const overflow=await page.evaluate(()=>{const clipped=n=>n.scrollWidth>n.clientWidth+1;const chip=document.getElementById('effortChip').getBoundingClientRect(),text=document.getElementById('effortText').getBoundingClientRect();return {doc:document.documentElement.scrollWidth>innerWidth,mode:Boolean(document.getElementById('modeCaption')),effort:text.right>chip.right+0.5,prefix:getComputedStyle(document.querySelector('.effort-prefix')).display==='none'?'hidden':'shown'};});
    assert.deepEqual(overflow,{doc:false,mode:false,effort:false,prefix:'shown'},scheme+' overflow '+JSON.stringify(overflow));
    if(scheme==='light'){
      await page.locator('#effortSelect').selectOption('high');
      await page.waitForFunction(()=>document.getElementById('effortText').textContent==='高');
      assert.deepEqual(posts.at(-1),{route:'api/chat/update',data:{id:'c1',effort:'high'}});
      assert.equal(await page.locator('#effortChip').evaluate(n=>n.classList.contains('is-set')),true);
      await page.locator('#prompt').fill('请用高强度');await page.locator('#send').click();
      await page.waitForFunction(()=>document.querySelector('#effortSelect')?.textContent.includes('高')&&!document.querySelector('#effortSelect').textContent.includes('高 · 未实测'));
      const sent=posts.filter(p=>p.route==='api/send').at(-1);assert.equal(sent.data.effort,'high');
      evidence.checks.push('level-saved-and-sent','actual-use-success-clears-unverified');
      await page.screenshot({path:path.join(output,'effort-phone-light.png')});
      await page.locator('#back').click();await page.locator('[data-chat-id="c2"]').click();
      await page.waitForFunction(()=>document.getElementById('effortText').textContent==='高'&&!document.getElementById('effortChip').hidden);
      assert.deepEqual(await page.locator('#effortSelect option').allTextContents(),['低','高']);
      await page.locator('#effortSelect').selectOption('low');
      await page.waitForFunction(()=>document.getElementById('effortText').textContent==='低');
      assert.deepEqual(posts.at(-1),{route:'api/chat/update',data:{id:'c2',provider:'agy_cli',model:'gemini-4-neon-low'}});
      evidence.checks.push('agy-variant-switch');
    }else{
      await page.screenshot({path:path.join(output,'effort-phone-dark-320.png')});
      evidence.checks.push('dark-320-no-overflow');
    }
    await ctx.close();
  }
  assert.deepEqual(evidence.errors,[]);evidence.passed=true;evidence.output=output;
})().catch(e=>{evidence.failure=String(e.stack||e);process.exitCode=1;}).finally(async()=>{try{await browser?.close();}catch{}server.close();console.log(JSON.stringify(evidence,null,1));});
