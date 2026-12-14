/* Phone UI 1.9.0 parity checks against a synthetic backend (no production data, no model calls):
   辅助工作 stay out of the lists (one entry in the project filter); follow-up hints and receipts follow how the running
   CLI takes them; the back gesture closes one layer at a time (chat -> list) before leaving the app. */
const fs=require('fs'),os=require('os'),path=require('path'),http=require('http'),assert=require('assert');
const {chromium}=require('./browser_env.cjs').loadPlaywright();
const web=path.resolve(__dirname,'..','mobile_remote','web'),output=fs.mkdtempSync(path.join(os.tmpdir(),'mw-mobile-catchup-'));
const TOKEN='synthetic-token-for-catchup-test',errors=[],inputs=[];let browser,server,page;
const model={id:'fixture-model'};
const boot={version:'fixture',projects:[{id:'p1',name:'主项目',kind:'regular'},{id:'p2',name:'其他项目',kind:'regular'},
  {id:'aux1',name:'来源对比',kind:'auxiliary',parent_project_id:'p1'},{id:'aux2',name:'孤立探测',kind:'auxiliary',parent_project_id:'gone'}],
  providers:[{id:'kimi',label:'Kimi Code',kind:'cli',configured:true,models:[model],supports_input:true,supports_images:true,supports_send_now:true,send_now_mode:'interrupt'},
    {id:'queue',label:'排队 CLI',kind:'cli',configured:true,models:[model],supports_input:true,supports_images:false,supports_steer:false}],default_provider:'kimi',default_model:model.id};
const chats={c1:{id:'c1',project_id:'p1',title:'打断会话',provider:'kimi',model:model.id,messages:[]},
  c2:{id:'c2',project_id:'aux1',title:'对比会话',provider:'queue',model:model.id,messages:[]}};
const runs={c1:{id:'r1',status:'running',events:[]},c2:{id:'r2',status:'running',events:[]}};
const headers={'Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; worker-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'",'Cache-Control':'no-store'};
const json=(res,status,data)=>{res.writeHead(status,{...headers,'Content-Type':'application/json'});res.end(JSON.stringify(data));};
const types={js:'text/javascript',css:'text/css',svg:'image/svg+xml',woff2:'font/woff2',webmanifest:'application/manifest+json',html:'text/html'};
server=http.createServer(async(req,res)=>{try{
  const url=new URL(req.url,'http://fixture');if(!url.pathname.startsWith('/mw/'))return json(res,404,{});
  const route=url.pathname.slice(4);
  if(!route.startsWith('api/')){const name=route||'index.html',file=path.join(web,name);if(name.includes('..')||!fs.existsSync(file))return json(res,404,{});
    res.writeHead(200,{...headers,'Content-Type':types[name.split('.').pop()]||'application/octet-stream'});return res.end(fs.readFileSync(file));}
  if(req.headers.authorization!=='Bearer '+TOKEN)return json(res,401,{error:'no auth',code:'unauthorized'});
  if(req.method==='GET'){
    if(route==='api/bootstrap')return json(res,200,boot);
    if(route==='api/models')return json(res,200,{models:[model]});
    // Like the real backend: recent lists and running groups leave 辅助工作 chats out; a project listing has its own.
    const auxiliary=new Set(boot.projects.filter(p=>p.kind==='auxiliary').map(p=>p.id));
    if(route==='api/chats/recent'||route==='api/chats'){const project=url.searchParams.get('project_id');return json(res,200,{chats:Object.values(chats).filter(c=>project?c.project_id===project:!auxiliary.has(c.project_id)).map(({messages,...c})=>c),next_offset:null});}
    if(route==='api/runs/active')return json(res,200,{runs:Object.entries(runs).filter(([id])=>!auxiliary.has(chats[id].project_id)).map(([id,r])=>({...chats[id],messages:undefined,run_id:r.id,waiting:false}))});
    if(route==='api/chat'){const id=url.searchParams.get('id');return json(res,200,{chat:chats[id],active_run_id:runs[id]?.id||null});}
    if(route==='api/run'){const run=Object.values(runs).find(r=>r.id===url.searchParams.get('id'));return json(res,200,{id:run.id,status:run.status,events:run.events.slice(Number(url.searchParams.get('after'))),next:run.events.length});}
    if(route==='api/effort')return json(res,200,{mode:'none',options:[]});
    return json(res,404,{});
  }
  if(route==='api/attachments'){for await(const part of req);const name=url.searchParams.get('name');return json(res,200,{attachment:{id:'att-'+name.replace(/\W/g,''),kind:/\.png$/.test(name)?'image':'file'}});}
  let body='';for await(const part of req)body+=part;body=JSON.parse(body);
  if(route==='api/run/input'){inputs.push(body);const run=Object.values(runs).find(r=>r.id===body.run_id),now=run.id==='r1';
    run.events.push({type:'input',id:'i'+inputs.length,kind:'note',text:body.text,send_now:now,delivery:now?'immediate':'queued'});
    return json(res,200,{id:'i'+inputs.length,kind:'note',send_now:now,delivery:now?'immediate':'queued'});}
  return json(res,404,{});
}catch(error){errors.push('fixture: '+error.stack);json(res,500,{error:'fixture failure'});}});
(async()=>{
  await new Promise(r=>server.listen(0,'127.0.0.1',r));const url='http://127.0.0.1:'+server.address().port+'/mw/';
  browser=await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true});
  page=await (await browser.newContext({viewport:{width:390,height:844}})).newPage();page.on('pageerror',e=>errors.push(e.message));
  await page.goto(url+'#token='+TOKEN);await page.locator('[data-chat-id="c1"]').waitFor();
  // 辅助工作 stay out of the list and the project choices like a sub-agent's chats; the filter's last entry opens them.
  const options=await page.locator('#projectFilter option').allTextContents();
  assert.deepEqual(options,['全部项目','主项目','其他项目','辅助工作…'],options.join('|'));
  assert.equal(await page.locator('[data-chat-id="c2"]').count(),0,'辅助工作 chats are not listed');
  // Kimi-style "send now": the hint says it interrupts. HTTP acceptance is still pending CLI acknowledgement.
  await page.locator('[data-chat-id="c1"]').click();await page.waitForFunction(()=>document.querySelector('#send').textContent==='补充');
  assert.equal(await page.locator('#prompt').getAttribute('placeholder'),'补充会立即打断当前轮次并马上发送…');
  assert.equal(await page.locator('#alternateDelivery').isHidden(),true,'legacy gateway retains its original default');
  // A CLI that takes images lets the follow-up carry one (desktop "补充带图"); the sent file leaves the draft.
  assert.equal(await page.locator('#attach').isDisabled(),false);
  await page.setInputFiles('#fileInput',{name:'shot.png',mimeType:'image/png',buffer:Buffer.from('89504e470d0a1a0a','hex')});
  await page.waitForFunction(()=>document.querySelector('#draftFiles .draft-file')?.dataset.status==='ready');
  await page.locator('#prompt').fill('改成表格');await page.locator('#send').click();
  await page.waitForFunction(()=>document.querySelector('#toast').textContent==='补充已提交，等待 CLI 接收');assert.equal(inputs[0].text,'改成表格');
  assert.deepEqual(inputs[0].attachment_ids,['att-shotpng']);await page.waitForFunction(()=>document.querySelector('#draftFiles').hidden);
  assert.equal(inputs[0].send_now,undefined,'legacy request does not contain the new control field');
  await page.screenshot({path:path.join(output,'send-now.png')});
  // Back gesture (APP 1.3.4 calls window.mwBack): one layer at a time, and only the list lets the app leave.
  assert.equal(await page.evaluate(()=>window.mwBack()),true);await page.waitForFunction(()=>!document.querySelector('#workspace').classList.contains('show-chat'));
  assert.equal(await page.evaluate(()=>window.mwBack()),false,'on the list the app may go to the background');
  // A chat restored at start-up waits for a tap before it takes a history entry (Chromium skips entries made without
  // one when going back); after that tap the browser's back returns to the list instead of leaving.
  await page.locator('[data-chat-id="c1"]').click();await page.waitForFunction(()=>document.querySelector('#workspace').classList.contains('show-chat'));
  await page.reload();await page.waitForFunction(()=>document.querySelector('#workspace').classList.contains('show-chat'));
  assert.equal(await page.evaluate(()=>history.state?.mwLayer),'base','no entry pushed without a user gesture');
  await page.locator('#chatTitle').click();await page.waitForFunction(()=>history.state?.mwLayer==='chat');
  await page.goBack();await page.waitForFunction(()=>!document.querySelector('#workspace').classList.contains('show-chat'));
  // The filter's 辅助工作… entry lists them; picking one shows its chats.
  await page.locator('#projectFilter').selectOption('__auxiliary__');await page.locator('.aux-dialog').waitFor();
  assert.deepEqual((await page.locator('.aux-dialog .aux-item strong').allTextContents()).sort(),['孤立探测','来源对比']);
  await page.locator('.aux-dialog .aux-item',{hasText:'来源对比'}).click();await page.waitForFunction(()=>!document.querySelector('.aux-dialog'));
  assert.equal(await page.locator('#projectFilter').inputValue(),'aux1');
  // A CLI that cannot take input mid-turn queues it until the turn ends, and says so.
  await page.locator('[data-chat-id="c2"]').click();await page.waitForFunction(()=>document.querySelector('#chatTitle').textContent==='对比会话');
  await page.waitForFunction(()=>document.querySelector('#prompt').placeholder==='补充会在当前 CLI 轮次结束后送达…');
  assert.equal(await page.locator('#attach').isDisabled(),true,'no attachments where the CLI link cannot carry images');
  await page.locator('#prompt').fill('顺便看下日志');await page.locator('#send').click();
  await page.waitForFunction(()=>document.querySelector('#toast').textContent==='补充已排队，等待 CLI 接收');assert.equal(inputs[1].attachment_ids,undefined);
  // New chats offer the main projects only.
  await page.locator('#back').click();await page.locator('#newChat').click();
  assert.deepEqual(await page.locator('#newProject option').allTextContents(),['主项目','其他项目']);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true);
  assert.deepEqual(errors,[]);console.log('mobile_catchup_ui OK: '+output);
})().catch(e=>{console.error(e);if(errors.length)console.error('page errors:',errors.join(' | '));process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();server.close();
  if(!process.exitCode&&path.basename(output).startsWith('mw-mobile-catchup-'))fs.rmSync(output,{recursive:true,force:true});});
