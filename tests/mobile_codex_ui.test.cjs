// Phone-only protocol and UI regression, using static assets and a synthetic API on loopback.
const fs = require('node:fs'), path = require('node:path'), http = require('node:http');
const assert = require('node:assert/strict');
const { chromium } = require('./browser_env.cjs').loadPlaywright();
const web = path.resolve(__dirname, '../mobile_remote/web'), token = 'codex-mobile-fixture';
const id = 'codex:00000000-0000-0000-0000-000000000001';
const mw = {id:'mw-1',title:'本机普通对话',project_id:'one',provider:'example',model:'fixture-model',updated_at:'2026-12-14T02:00:00Z'};
const desktop = {id,title:'电脑开的原会话',project_id:'one',project_name:'项目甲',provider:'codex_desktop',
  model:'gpt-test',native_codex:true,updated_at:'2026-12-14T03:00:00Z'};
const boot = {version:'fixture',remote_version:'1.9.0',codex_desktop:true,
  projects:[{id:'one',name:'项目甲'},{id:'two',name:'项目乙'}],
  providers:[{id:'example',name:'示例',configured:true,models:[{id:'fixture-model'}]}]};
const rows = [desktop, ...Array.from({length:45}, (_,n) => ({...desktop,id:id+'extra'+n,title:'历史 '+n,
  project_id:'two',project_name:'项目乙',updated_at:'2026-12-01T00:00:00Z'}))];
const message = (key, role, content, extra = {}) => ({id:key,role,content,status:'complete',created_at:desktop.updated_at,...extra});
const messages = [
  message('u1','user','请帮我看看'),
  message('p1','assistant','查看已有进度',{phase:'commentary'}),
  message('a1','assistant','**桌面答复** [测试路径](D:/private/test.txt)',{phase:'final_answer'})
];
const calls = [], posts = [], opens = [], seen = new Set(), errors = [];
let drop = true, listFails = false, detailFails = false, detailDelay = 0, browser;
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const server = http.createServer(async (req,res) => {
  const json = (obj,status=200) => {
    res.writeHead(status,{'Content-Type':'application/json','Cache-Control':'no-store'});
    res.end(JSON.stringify(obj));
  };
  try {
    const u = new URL(req.url,'http://fixture'), route = u.pathname.slice(4), p = u.searchParams;
    if (!u.pathname.startsWith('/mw/')) return json({},404);
    if (!route.startsWith('api/')) {
      const file = path.resolve(web,route || 'index.html');
      if (!file.startsWith(web + path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) return json({},404);
      const types = {html:'text/html',js:'text/javascript',css:'text/css',svg:'image/svg+xml',woff2:'font/woff2',webmanifest:'application/manifest+json'};
      res.writeHead(200,{'Content-Type':types[path.extname(file).slice(1)] || 'application/octet-stream'});
      return res.end(fs.readFileSync(file));
    }
    assert.equal(req.headers.authorization,'Bearer ' + token);
    calls.push({route, ...Object.fromEntries(p)});
    if (route === 'api/bootstrap') return json(boot);
    if (route === 'api/runs/active') return json({runs:[]});
    if (route === 'api/chats' || route === 'api/chats/recent') return json({chats:p.get('archived')==='true' || p.get('project_id')==='two' ? [] : [mw]});
    if (route === 'api/chat') {
      assert.equal(p.get('id'),mw.id);
      return json({chat:{...mw,messages:[message('mw1','assistant','普通 MW 正文')]}});
    }
    if (route === 'api/effort') { assert.equal(p.get('provider'),mw.provider); return json({mode:'none'}); }
    if (route === 'api/codex/threads') {
      if (listFails) return json({error:'模拟列表断开'},503);
      const limit = +p.get('limit'), offset = +p.get('offset');
      assert(limit >= 1 && limit <= 100);
      const matches = rows.filter(r => (!p.get('project_id') || r.project_id===p.get('project_id')) && r.title.includes(p.get('q')||''));
      return json({chats:matches.slice(offset,offset+limit),next_offset:offset+limit<matches.length ? offset+limit : null});
    }
    if (route === 'api/codex/thread') {
      assert.equal(p.get('id'),id);
      if (detailDelay) await sleep(detailDelay);
      if (detailFails) return json({error:'模拟读取断开'},503);
      const limit = +p.get('limit');
      assert(limit >= 12 && limit <= 100);
      const prefix = limit>12 ? [message('old','assistant','更早的内容')] : [];
      return json({chat:{...desktop,messages:[...prefix,...messages],has_more:limit===12,can_open:true,queue_count:messages.filter(m=>m.status==='queued').length}});
    }
    if (route === 'api/codex/open') {
      let raw = ''; for await (const data of req) raw += data;
      assert.equal(req.method,'POST');
      assert.deepEqual(JSON.parse(raw),{chat_id:id});
      opens.push(req.headers['x-request-id']);
      return opens.length === 1 ? json({error:'打开响应丢失',code:'upstream_error'},503) : json({opened:true});
    }
    if (route === 'api/codex/queue') {
      let raw = ''; for await (const data of req) raw += data;
      const body = JSON.parse(raw), key = req.headers['x-request-id'];
      assert.equal(req.method,'POST');
      assert.deepEqual(Object.keys(body).sort(),['chat_id','text']); assert.equal(body.chat_id,id);
      assert.equal(req.headers['x-mw-check-only'], seen.has(key) ? '1' : undefined);
      assert.match(key,/^[a-f0-9-]{36}$/);
      posts.push({key,body});
      if (!seen.has(key)) { seen.add(key); messages.push(message('queue-'+key,'user',body.text,{status:'queued'})); }
      if (drop) { drop = false; return json({error:'响应丢失',code:'upstream_error'},503); }
      return json({queued:true,client_id:key});
    }
    throw Error('unexpected ' + route);
  } catch (e) { errors.push(e.stack); json({error:e.message},500); }
});

(async () => {
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  browser = await chromium.launch({channel:'msedge',headless:true});
  const page = await browser.newPage({viewport:{width:390,height:844}});
  async function capture(name) {
    if (!process.env.WORKBENCH_UI_OUTPUT_DIR) return;
    const dir = path.resolve(process.env.WORKBENCH_UI_OUTPUT_DIR,'mobile-codex');
    fs.mkdirSync(dir,{recursive:true});
    await el('#toast').waitFor({state:'hidden'});
    await page.screenshot({path:path.join(dir,name+'.png'),animations:'disabled'});
  }
  page.setDefaultTimeout(7000);
  page.on('pageerror',e=>errors.push(e.stack));
  const el = selector => page.locator(selector), codex = el('[data-chat-id="'+id+'"]'), regular = el('[data-chat-id="mw-1"]');
  const waitText = (selector, text) => page.waitForFunction(([s,t])=>document.querySelector(s).textContent.includes(t),[selector,text]);
  const refresh = () => el('#sync').click();
  await page.goto('http://127.0.0.1:'+server.address().port+'/mw/#token='+token);
  await codex.waitFor();
  assert.equal(await el('.chat-row').first().getAttribute('data-chat-id'),id);
  assert.equal(await el('.chat-row').count(),40);
  assert.equal(await codex.locator('.codex-tag').textContent(),'Codex');
  await capture('recent');
  await el('#moreChats').click(); await el('[data-chat-id$="extra44"]').waitFor();
  assert.equal(await el('.chat-row').count(),47);
  await el('#archiveFilter').selectOption('codex'); await regular.waitFor({state:'hidden'});
  await el('#projectFilter').selectOption('one'); await page.waitForFunction(()=>document.querySelectorAll('.chat-row').length===1);
  await el('#search').fill('电脑');
  await page.waitForResponse(r=>r.url().includes('/codex/threads?') && new URL(r.url()).searchParams.get('q')==='电脑');
  await codex.click(); await waitText('#messages','桌面答复');
  assert.match(await el('#messages').textContent(),/Codex · 进度/);
  assert.match(await el('#chatMeta').textContent(),/桌面 Codex/);
  assert.equal(await el('#messages .file-reference').count(),0);
  for (const name of ['attach','chatOptions','openFiles','effortChip','stop','alternateDelivery']) assert(await el('#'+name).isHidden(),name);
  assert(await el('#chatMeta').isDisabled());
  assert.equal(await el('#send').textContent(),'排队发送');
  assert(await el('#openCodex').isHidden());
  await capture('original-thread');
  await el('#moreCodex').click(); await waitText('#messages','更早的内容');
  assert(await el('#moreCodex').isHidden());
  await el('#prompt').fill('手机端草稿'); await el('#back').click();
  await el('#archiveFilter').selectOption('mw'); await regular.click(); await waitText('#messages','普通 MW 正文');
  assert(await el('#attach').isEnabled()); assert.equal(await el('#prompt').inputValue(),'');
  await el('#back').click(); await el('#archiveFilter').selectOption('false'); await codex.click(); await waitText('#messages','桌面答复');
  assert.equal(await el('#prompt').inputValue(),'手机端草稿');
  await el('#send').click(); await el('#pendingPanel').waitFor();
  assert(await el('#send').isDisabled()); assert.equal(posts.length,1);
  await refresh(); await waitText('#messages','你 · 已排队');
  assert.equal(posts.length,1);
  await page.reload(); await waitText('#messages','你 · 已排队'); await el('#pendingPanel').waitFor();
  assert.equal(posts.length,1); assert.equal(await el('#prompt').inputValue(),'手机端草稿');
  await el('#retryPending').click(); await el('#pendingPanel').waitFor({state:'hidden'});
  assert.equal(posts.length,2); assert.deepEqual(posts[0],posts[1]); assert.equal(seen.size,1);
  assert.equal(await el('#prompt').inputValue(),''); await waitText('#composerHint','已排队 1 条');
  await capture('queued');
  await el('#prompt').fill('下一条'); await el('#prompt').press('Control+Enter'); await waitText('#composerHint','已排队 2 条');
  assert.equal(seen.size,2);
  await el('#prompt').fill('保留这条草稿');
  await el('#openCodex').click(); await el('#pendingPanel').waitFor();
  assert(await el('#send').isDisabled() && await el('#openCodex').isDisabled());
  await el('#retryPending').click(); await el('#pendingPanel').waitFor({state:'hidden'});
  assert.equal(opens.length,2); assert(opens[0]); assert.equal(opens[0],opens[1]);
  assert.equal(await el('#prompt').inputValue(),'保留这条草稿'); assert.equal(seen.size,2);
  await page.setViewportSize({width:320,height:680});
  await capture('narrow');
  assert(!(await page.evaluate(()=>localStorage.getItem('mw-remote-v1:cache'))).includes('桌面答复'));
  assert(!(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth)));
  await page.setViewportSize({width:390,height:844});
  await el('#back').click();
  messages.push(message('a2','assistant','新答复',{phase:'final_answer'}));
  await refresh(); await waitText('#toast','有新回复'); await el('#toast').click(); await waitText('#messages','新答复');
  listFails = detailFails = true; await el('#prompt').fill('待核查'); await refresh(); await waitText('#composerHint','已暂停发送');
  assert(await el('#send').isDisabled()); assert.equal(await el('#connection').textContent(),'电脑已连接');
  await el('#back').click(); await regular.click(); await waitText('#messages','普通 MW 正文');
  await el('#prompt').fill('MW 草稿'); assert(await el('#send').isEnabled());
  listFails = detailFails = false; detailDelay = 600; await el('#back').click(); await refresh(); await codex.click();
  await el('#back').click(); await regular.click(); await waitText('#messages','普通 MW 正文'); await sleep(850);
  assert(!(await el('#messages').textContent()).includes('新答复'));
  assert.equal(await el('#prompt').inputValue(),'MW 草稿');
  detailDelay = 0; await el('#back').click(); await codex.click(); await waitText('#messages','新答复');
  assert.equal(await el('#prompt').inputValue(),'待核查');
  boot.codex_desktop = false; const count = calls.filter(c=>c.route.startsWith('api/codex/')).length;
  await refresh(); await waitText('#composerHint','未提供桌面 Codex');
  assert(await el('#send').isDisabled()); assert(!(await el('#messages').textContent()).includes('新答复'));
  assert.equal(await el('#archiveFilter option').count(),2);
  await refresh(); await sleep(300);
  assert.equal(calls.filter(c=>c.route.startsWith('api/codex/')).length,count);
  assert.deepEqual(errors,[]);
  console.log('mobile_codex_ui OK: merge, filters, paging, history, draft, queue, open, receipt replay, notification, isolation, stale responses, capability removal');
})().catch(error=>{console.error(error,errors);process.exitCode=1;})
  .finally(async()=>{if(browser) await browser.close();await new Promise(resolve=>server.close(resolve));});
