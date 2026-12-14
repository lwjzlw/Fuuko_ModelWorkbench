const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('./browser_env.cjs').loadPlaywright();

const web = path.join(__dirname,'..','mobile_remote','web');
const evidence = process.env.MW_UI_EVIDENCE_DIR;
const model = {id:'fixture'};
const provider = {id:'codex-test',label:'Codex',kind:'cli',models:[model],supports_input:true,supports_send_now:true,send_now_mode:'steer'};
const oldSource = {id:'old-source',label:'历史 CLI'}, oldModel = 'archived-model-' + 'longid'.repeat(12);
const boot = {projects:[{id:'p',name:'验收'}],providers:[provider,oldSource],remote_version:'1.8.0',version:'0.6.59',default_model:model.id,default_provider:provider.id};
const answer = {id:'a',role:'assistant',status:'pending',content:'',tools:[]};
const chat = {id:'c',project_id:'p',title:'手机工具交互',model:model.id,provider:provider.id,messages:[
  {id:'old',role:'assistant',status:'complete',content:'先前回复',provider:oldSource.id,model:oldModel},
  {id:'legacy',role:'assistant',status:'complete',content:'较早的记录'},
  {id:'u',role:'user',content:'检查文件'},answer]};
const events = [], posts = [];
let running = true;
const processRows = [{seq:1,step:1,kind:'text',text:'第一段**公开进展**'},{seq:2,step:1,kind:'text',text:'第二段公开进展'},
  {seq:4,step:1,kind:'thought',text:'',elapsed_ms:3200}];
const step = (row,extra={}) => ({type:'text',text:row.text,segment:{seq:row.seq,step:row.step,final:false,...extra}});
events.push(step(processRows[1]),step(processRows[0]),step(processRows[1]),{type:'reasoning',text:'hidden fixture'},
  step({seq:3,text:'private fixture'},{kind:'reasoning'}),step(processRows[2],{kind:'thought',elapsed_ms:3200}));
const tools = tool => events.push({type:'tool',...tool});
const initial = {name:'codex_commandExecution',call_id:'cmd1',status:'running',arguments:{command:['python','fixture.py']}};
tools(initial);
const completed = {...initial,status:'error',result:{exitCode:1,error_summary:'fixture file missing',aggregatedOutput:'一条普通输出\n'.repeat(4500)}};
const question = id => ({name:'ask_user',call_id:id,status:'waiting',arguments:{question:'选择输出格式 '+id,options:['列表','表格'],interaction_kind:'question'}});
const permission = {name:'ask_user',call_id:'perm2',status:'waiting',arguments:{question:'是否允许读取临时样例？',options:['允许本次','拒绝'],interaction_kind:'permission'}};
const saveDecision = (q,text) => ({...q,status:'complete',result:{ok:true,result:{answer:text}}});

async function runTest() {
  const browser = await chromium.launch({headless:true,executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});
  const context = await browser.newContext({viewport:{width:360,height:780},isMobile:true,hasTouch:true,deviceScaleFactor:1,reducedMotion:'reduce',serviceWorkers:'block'});
  const page = await context.newPage(), errors = [];
  page.on('pageerror',error => errors.push(error.message)); page.setDefaultTimeout(8000);
  const json = (route,body,status=200) => route.fulfill({status,json:body});
  await page.route('**/*',async route => {
    const req = route.request(), url = new URL(req.url()), p = url.pathname.slice('/mw/'.length);
    if (url.origin !== 'http://mw.localtest') return route.abort();
    if (!p.startsWith('api/')) return route.fulfill({path:path.join(web,p || 'index.html')});
    if (p === 'api/bootstrap') return json(route,boot);
    if (p === 'api/chats' || p === 'api/chats/recent') return json(route,{chats:[{...chat,messages:undefined}],next_offset:null});
    if (p === 'api/runs/active') return json(route,{runs:running?[{id:chat.id,run_id:'r',title:chat.title}]:[]});
    if (p === 'api/chat') return json(route,{chat,active_run_id:running?'r':null});
    if (p === 'api/effort') return json(route,{mode:'none',options:[]});
    if (p === 'api/run') { const after = Number(url.searchParams.get('after')); return json(route,{id:'r',status:running?'running':'complete',events:events.slice(after),next:events.length}); }
    if (p === 'api/run/input') {
      const body = req.postDataJSON(); posts.push(body);
      const id = body.input_id || String(posts.length).padStart(32,'0');
      const rec = {type:'input',id,kind:body.call_id?'answer':'note',question_id:body.call_id,send_now:!!body.send_now,delivery:body.send_now?'immediate':'queued'};
      const previous = events.find(e => e.id === id);
      events.push({...rec,text:body.text || previous?.text}); return json(route,rec);
    }
    return json(route,{},404);
  });
  async function tick() {
    const finished = page.waitForResponse(r => r.url().includes(running ? '/api/run?' : '/api/chat?'));
    await page.locator('#sync').tap(); await finished;
    await page.waitForFunction(()=>document.querySelector('#sync').getAttribute('aria-busy') === 'false');
  }
  async function snap(name) {
    if (!evidence) return;
    fs.mkdirSync(evidence,{recursive:true}); await page.locator('#toast').waitFor({state:'hidden'});
    await page.screenshot({path:path.join(evidence,name + '.png'),animations:'disabled'});
  }
  try {
    await page.goto('http://mw.localtest/mw/#token=fixture-token');
    await page.locator('[data-chat-id="c"]').tap();
    const outer = page.locator('.tool-details'), entry = outer.locator('.tool-entry').first();
    const message = page.locator('[data-message-id="a"]'), processBox = message.locator('.process-details');
    await processBox.waitFor();
    assert.equal(await page.locator('[data-message-id="old"] .message-header strong').innerText(),'历史 CLI · '+oldModel);
    assert.equal(await page.locator('[data-message-id="legacy"] .message-header strong').innerText(),'MW');
    assert.equal(await message.locator('.message-header strong').innerText(),'Codex · fixture');
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth + 1),true);
    assert.equal(await processBox.evaluate(el=>el.open),true);
    assert.equal(await outer.evaluate(el=>el.open),true,'live tool list opens by itself');
    assert.deepEqual(await processBox.locator('.process-text').allTextContents(),['第一段公开进展','第二段公开进展']);
    assert.equal(await processBox.locator('.process-thought-silent').innerText(),'思考了 3.2 秒');
    assert.match(await processBox.locator(':scope > summary').innerText(),/思考 1 次/);
    assert.equal(await processBox.locator('strong').innerText(),'公开进展');
    assert.equal(await message.locator('.message-content').innerText(),'');
    assert.doesNotMatch(await message.textContent(),/hidden fixture|private fixture/);
    await message.locator('.message-header').evaluate(el=>el.scrollIntoView({block:'start'}));
    await snap('mobile-process-model');
    await processBox.locator('summary').first().tap();
    await entry.locator(':scope > summary').tap();
    await page.waitForFunction(()=>document.querySelector('.tool-readable')?.textContent.includes('fixture.py'));
    tools({...completed,arguments:{}}); await tick();
    assert.equal(await processBox.evaluate(el=>el.open),false);
    await processBox.locator('summary').tap();
    assert.match(await entry.innerText(),/fixture file missing/);
    assert.match(await entry.innerText(),/fixture.py/);
    const original = await entry.elementHandle(), raw = entry.locator('[data-kind="result"]');
    assert.equal(await raw.evaluate(el=>el.open),false);
    await raw.locator(':scope > summary').tap();
    events.push({type:'delta',text:'仍在处理'}); await tick();
    assert.equal(await original.evaluate(el=>el.isConnected && el.open),true);
    assert.equal(await raw.evaluate(el=>el.open),true);
    await raw.locator(':scope > summary').tap();
    await entry.locator(':scope > summary').evaluate(el=>el.scrollIntoView({block:'start'})); await snap('mobile-live-receipt');

    assert.equal(await page.locator('#send').innerText(),'立即补充');
    await page.locator('#prompt').fill('先排队'); await page.locator('#alternateDelivery').tap();
    const queued = page.locator('.interaction-note',{hasText:'先排队'}), promoted = queued.locator('.promote-input');
    await promoted.waitFor(); assert.equal(posts[0].send_now,false);
    await page.locator('#prompt').fill('第二条'); await page.locator('#alternateDelivery').tap();
    await promoted.tap(); assert.equal(posts.length,3); assert.equal(posts[2].input_id,String(1).padStart(32,'0')); assert.equal(posts[2].text,undefined);
    await page.waitForFunction(()=>document.querySelector('#toast').textContent==='补充已提交，等待 CLI 接收');
    assert.match(await queued.innerText(),/等待 CLI 接收/);
    events.push({type:'input_ack',ids:[posts[2].input_id]}); await tick();
    assert.match(await queued.innerText(),/CLI 已接收/);
    assert.equal(await page.locator('.interaction-note',{hasText:'第二条'}).locator('.promote-input').count(),1);
    await page.locator('#prompt').fill('本轮补充'); await page.locator('#send').tap();
    assert.equal(posts[3].send_now,true);

    const q = question('q1');
    tools(q); await tick(); await page.locator('#choices button',{hasText:'表格'}).tap();
    tools(saveDecision(q,'由桌面回答')); tools(permission); await tick();
    assert.equal(await page.locator('#prompt').inputValue(),'表格');
    assert.equal(await page.locator('#send').isDisabled(),true);
    assert.match(await page.locator('#runStatus').innerText(),/审批/);
    events.push({type:'input',id:'late-answer',kind:'answer',question_id:q.call_id,text:'旧回答'}); await tick();
    assert.equal(await page.locator('#choices button',{hasText:'拒绝'}).isEnabled(),true);
    assert.equal(posts.length,4);
    await snap('mobile-permission');
    await page.locator('#choices button',{hasText:'拒绝'}).tap();
    assert.equal(posts.length,4,'tapping a permission choice only fills the draft');
    await page.locator('#send').tap();
    assert.equal(posts[4].call_id,'perm2'); assert.equal(posts[4].text,'拒绝'); assert.equal(posts[4].send_now,undefined);
    await page.waitForFunction(()=>document.querySelector('#choices button').disabled);
    assert.equal(await page.locator('.interaction-note',{hasText:'第二条'}).locator('.promote-input').isDisabled(),true);
    tools(saveDecision(permission,'拒绝')); await tick();
    await page.waitForFunction(()=>document.querySelector('#question').hidden);
    provider.default_send_now = false; provider.send_now_mode = 'interrupt'; await tick();
    await page.waitForFunction(()=>document.querySelector('#send').textContent === '排队');
    assert.match(await page.locator('#prompt').getAttribute('placeholder'),/立即发送会打断当前轮次/);
    assert.equal(await page.locator('#alternateDelivery').innerText(),'立即发送');
    await page.locator('#prompt').fill('立即打断'); await page.locator('#prompt').press('Control+Enter'); await page.waitForFunction(()=>document.querySelector('#prompt').value===''); assert.equal(posts[5].send_now,true);
    const note = {...initial,name:'user_followup',call_id:'note-'+posts[2].input_id,status:'complete',arguments:{text:'先排队'}};
    Object.assign(answer,{status:'complete',content:'已结束',provider:provider.id,model:'fixture-final',process:processRows,
      tools:[completed,saveDecision(q,'由桌面回答'),saveDecision(permission,'拒绝'),note]});
    events.push({type:'status',returned_inputs:['未送达的第二条'],returned_attachments:[{id:'file123',kind:'image',name:'草图.png'}]});
    running = false; await tick();
    await page.waitForFunction(()=>document.querySelector('#prompt').value==='未送达的第二条');
    assert.match(await page.locator('#draftFiles').innerText(),/草图.png/);
    assert.equal(await processBox.evaluate(el=>el.open),true,'a section the user reopened keeps that choice');
    assert.equal(await outer.evaluate(el=>el.open),false,'the automatically opened tool list folds once the run ends');
    assert.equal(await message.locator('.message-header strong').textContent(),'Codex · fixture-final');
    assert.equal(await message.locator('.message-content').innerText(),'已结束');
    assert.equal(await page.locator('.tool-entry').count(),answer.tools.length,'saved rows replace any temporary live-only entries'); await page.reload();
    await page.waitForFunction(()=>document.querySelector('.interaction-notes')?.textContent.includes('权限决定'));
    assert.equal(await processBox.evaluate(el=>el.open),false);
    await processBox.locator('summary').first().tap();
    assert.deepEqual(await processBox.locator('.process-text').allTextContents(),['第一段公开进展','第二段公开进展']);
    assert.equal(await processBox.locator('.process-thought-silent').innerText(),'思考了 3.2 秒');
    await processBox.locator('summary').first().tap();
    assert.match(await page.locator('.interaction-notes').innerText(),/由桌面回答/);
    assert.match(await page.locator('.interaction-notes').innerText(),/拒绝/);
    assert.match(await page.locator('.interaction-notes').innerText(),/CLI 已接收/);
    assert.equal(await page.locator('.tool-entry-body pre').count(),0);
    assert.equal(await page.locator('.promote-input').count(),0);
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth + 1),true);
    await page.waitForFunction(()=>document.querySelector('#connection').dataset.state==='on');
    await snap('mobile-saved-receipt'); assert.deepEqual(errors,[]);
    console.log('PASS 360x780 touch: message-specific attribution, public process order/deduplication/Markdown and saved disclosure, live command/error/lazy raw, targeted queue + ACK, steer/interrupt, explicit permission denial, saved transcript replay');
  } finally { await browser.close(); }
}
runTest().catch(error => { console.error(error); process.exitCode=1; });
