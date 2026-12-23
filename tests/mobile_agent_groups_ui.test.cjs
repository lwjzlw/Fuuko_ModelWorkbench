// MW Remote touch checks, using only intercepted HTTP and synthetic events.
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path');
const {chromium} = require('./browser_env.cjs').loadPlaywright();
const web = path.join(__dirname,'..','mobile_remote','web');
const origin = 'http://mw.localtest';
const source = {id:'fixture',kind:'cli',label:'Codex',supports_input:true,models:[{id:'sample'}]};
const boot = {projects:[{id:'p',name:'测试'}],providers:[source],default_model:'sample',default_provider:'fixture',
  remote_version:'1.10.0',version:'0.6.74'};
const answer = {id:'answer',role:'assistant',content:'',status:'pending',tools:[]};
const chat = {id:'c',project_id:'p',title:'分组',model:'sample',provider:'fixture',
  messages:[{role:'user',id:'u',content:'复核'},answer]};
const owner = {parent_call_id:'launch',agent_id:'one',agent_label:'/root/review'};
const calls = [
  {name:'codex_subAgentActivity',call_id:'launch',arguments:{activity:'started',agent:owner.agent_label},status:'complete'},
  {name:'cc·Read',call_id:'read',arguments:{path:'child-only.txt'},status:'running',...owner},
  {name:'cc·Agent',call_id:'nested',target_agent_id:'two',target_agent_label:'第二轮',status:'complete',...owner},
  {name:'cc·Bash',call_id:'cmd',agent_id:'two',status:'error',arguments:{command:'child-only'}},
  {name:'report_progress',call_id:'note',...owner,arguments:{summary:'子任务进展'},status:'complete'}
];
const segments = [
  {seq:1,text:'子代理 /root/review\n\n复核内容',...owner},
  {seq:2,text:'公开摘要',kind:'thought',elapsed_ms:1300,...owner},
  {seq:3,text:'子代理 第二轮\r\n\r\n历史记录'}
];
const question = {name:'ask_user',call_id:'ask',status:'waiting',...owner,
  arguments:{question:'是否允许查阅样本？',options:['允许','拒绝'],interaction_kind:'permission'}};
const asTool = t => ({type:'tool',...t});
const events = [
  {type:'delta',text:'主线草稿'},...calls.map(asTool),
  {type:'text',segment:{seq:1,final:false},text:segments[0].text,...owner},
  {type:'text',segment:{...segments[1],final:false},text:segments[1].text},
  {type:'text',segment:{seq:3,final:false},text:segments[2].text},
  ...['delta','status','result','text'].map(type => ({type,text:'子任务不覆盖主线',...owner})),
  asTool(question)
];
let running = true;
async function main() {
  const browser = await chromium.launch({channel:'msedge',headless:true});
  const page = await browser.newPage({viewport:{width:360,height:780},hasTouch:true,isMobile:true,
    deviceScaleFactor:1,reducedMotion:'reduce',serviceWorkers:'block'});
  const errors = [];
  page.setDefaultTimeout(7000);
  page.on('pageerror',error => errors.push(error.message));
  await page.route('**/*',route => {
    const url = new URL(route.request().url()), resource = url.pathname.slice('/mw/'.length);
    if (url.origin !== origin || !url.pathname.startsWith('/mw/')) return route.abort();
    if (!resource.startsWith('api/')) return route.fulfill({path:path.join(web,resource || 'index.html')});
    const respond = json => route.fulfill({json});
    switch (resource) {
      case 'api/bootstrap': return respond(boot);
      case 'api/chats': case 'api/chats/recent': return respond({chats:[{...chat,messages:undefined}]});
      case 'api/runs/active': return respond({runs:running ? [{id:'c',run_id:'r',title:chat.title}] : []});
      case 'api/effort': return respond({mode:'none',options:[]});
      case 'api/chat': return respond({chat,active_run_id:running ? 'r' : null});
      case 'api/run': return respond({id:'r',status:running ? 'running' : 'complete',
        events:events.slice(Number(url.searchParams.get('after'))),next:events.length});
      default: return route.fulfill({json:{},status:404});
    }
  });
  async function sync() {
    const next = page.waitForResponse(r => r.url().includes('/api/chat?'));
    await page.locator('#sync').tap(); await next;
    await page.waitForFunction(() => document.querySelector('#sync').getAttribute('aria-busy') === 'false');
  }
  async function snap(name) {
    if (!process.env.MW_UI_EVIDENCE_DIR) return;
    fs.mkdirSync(process.env.MW_UI_EVIDENCE_DIR,{recursive:true});
    await page.screenshot({path:path.join(process.env.MW_UI_EVIDENCE_DIR,name + '.png')});
  }
  try {
    await page.goto(origin + '/mw/#token=fixture-token');
    await page.locator('[data-chat-id="c"]').tap();
    const message = page.locator('[data-message-id="answer"]'), panel = message.locator('.agent-groups');
    const row = panel.locator('.agent-row').first(), heading = panel.locator(':scope > summary');
    assert.match(await heading.innerText(),/2 组.*6 条调用.*3 段过程.*1 次失败/);
    assert.equal(await message.locator('.tool-entry,.process-segment,.interaction-note').count(),0);
    assert.equal(await message.locator('.message-content').innerText(),'主线草稿');
    assert.match(await page.locator('#runStatus').innerText(),/审批.*review/);
    await page.locator('#choices button',{hasText:'拒绝'}).tap();
    assert.equal(await page.locator('#prompt').inputValue(),'拒绝');
    assert.equal(await page.locator('#send').isEnabled(),true);
    await snap('agent-folded');
    await heading.tap(); await row.locator(':scope > summary').tap();
    await row.getByText('复核内容',{exact:true}).waitFor();
    assert.equal(await row.locator('.process-thought[open]').count(),0);
    await row.locator('.process-thought-summary').tap();
    assert.equal(await row.locator('.tool-entry-heading strong').first().innerText(),'启动子代理');
    await row.locator('.tool-entry').first().locator(':scope > summary').tap();
    assert.equal(await row.getByText('子任务进展',{exact:true}).first().isVisible(),true);
    await snap('agent-expanded');
    const active = await row.elementHandle();
    const mainCall = {name:'codex_commandExecution',call_id:'parent',status:'complete',arguments:{command:'main'}};
    events.push(asTool({...question,status:'complete',result:{answer:'拒绝'}}),asTool(mainCall),
      {type:'text',segment:{seq:4,final:false},text:'主线进展'},
      {type:'tool',call_id:'read',status:'complete',result:{text:'子代理工具输出'}},
      {type:'status',text:'子任务不覆盖主线',...owner});
    // The persisted row can arrive before the live receipt gains its ownership fields.
    answer.process = [{seq:2,kind:'thought',text:'公开摘要',elapsed_ms:1300}];
    await sync();
    assert.equal(await active.evaluate(el => el.isConnected && el.open),true);
    assert.equal(await row.locator('.process-thought[open]').count(),1);
    assert.ok(await row.locator('.tool-entry[open]').count());
    assert.equal(await message.locator(':scope > .tool-details .tool-entry').count(),1);
    assert.equal(await message.locator(':scope > .process-details .process-text').innerText(),'主线进展');
    assert.doesNotMatch(await page.locator('#runStatus').innerText(),/子任务|child-only/);
    await panel.locator('.agent-row').last().locator(':scope > summary').tap();
    await panel.getByText('历史记录',{exact:true}).waitFor();
    running = false;
    Object.assign(answer,{content:'完成',status:'complete',process:[...segments,{seq:4,text:'主线进展'}],
      tools:[...calls,mainCall]});
    await sync();
    assert.equal(await message.locator(':scope > .process-details[open],:scope > .tool-details[open]').count(),0);
    assert.equal(await active.evaluate(el => el.isConnected && el.open),true);
    answer.tools.push(...Array.from({length:1200},(_,i)=>({name:'cc·Read',agent_id:'two',call_id:'n' + i,status:'complete'})));
    answer.process.push({seq:5,text:'子代理 ' + 'long-name-'.repeat(16) + '\n\n长标签'});
    await page.reload();
    await page.waitForFunction(() => document.querySelector('.agent-groups > summary')?.textContent.includes('1205 条调用'));
    assert.equal(await panel.evaluate(el => el.open),false);
    assert.equal(await panel.locator('.tool-entry,.process-segment').count(),0);
    await heading.tap();
    assert.equal(await panel.locator('.tool-entry,.process-segment').count(),0);
    for (const width of [390,320]) {
      await page.setViewportSize({width,height:640});
      assert.equal(await message.evaluate(el => el.scrollWidth <= el.clientWidth + 1),true);
      assert.equal(await panel.evaluate(el => el.scrollWidth <= el.clientWidth + 1),true);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1),true);
    }
    await snap('agent-narrow');
    assert.deepEqual(errors,[]);
    console.log('PASS mobile agent work: nested calls, lazy group, public summaries, permission, live merge, saved history, 1200 calls, 320px');
  } finally { await browser.close(); }
}
main().catch(error => { console.error(error); process.exitCode=1; });
