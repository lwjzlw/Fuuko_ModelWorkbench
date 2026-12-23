// Run / closeout display: live ticking time, plan progress, state headings, waiting-card order,
// error/stopped notices and the expanded log layout. Static assets plus synthetic API data only.
const fs = require('fs');
const path = require('path');
const http = require('http');
const assert = require('assert');
const env = require('./browser_env.cjs');
const {chromium} = env.loadPlaywright();
const root = path.resolve(__dirname, '..');
const output = env.outputDir('run-closeout');

const project = {id: 'p1', name: '界面验收', path: 'D:/Synthetic'};
const provider = {id: 'fx', label: '合成模型', configured: true, protocol: 'chat_completions', model: 'gpt-6.2-astra', models: [{id: 'gpt-6.2-astra', capabilities: ['text', 'tools']}]};
const segments = [{seq: 1, step: 1, text: '先读一下消息渲染入口。', saved: true}, {seq: 2, step: 2, text: '已调整信息层级，准备运行浏览器验证。', saved: true}];
const plan = {name: 'cli_plan', call_id: 'plan-1', status: 'complete', arguments: {todos: [{content: '检查结构', status: 'completed'}, {content: '调整样式', status: 'completed'}, {content: '验证', status: 'in_progress'}]}, result: {ok: true}};
const read = {name: 'read_file', call_id: 'read-1', status: 'complete', arguments: {path: 'D:/Synthetic/static/app.js'}, result: {ok: true}};
const edit = {name: 'edit_file', call_id: 'edit-1', status: 'complete', arguments: {path: 'D:/Synthetic/static/shell.css', old: 'a', new: 'b'}, result: {ok: true}};
const command = {name: 'run_command', call_id: 'run-1', status: 'running', arguments: {command: 'python -m unittest tests.test_display'}};
const steps = [plan, read, edit, command];
const done = steps.map(tool => ({...tool, status: 'complete'}));
const activity = {events: 6, elapsed_ms: {model_step: 58200, tool_batch: 24400, user_wait: 0}};
const ago = seconds => new Date(Date.now() - seconds * 1000).toISOString();
let next = 0;
const fresh = extra => ({id: 'a' + (++next), role: 'assistant', provider: provider.id, model: provider.model, status: 'pending', content: '', created_at: ago(83), ...extra});
let chat = {id: 'c1', project_id: project.id, title: '运行与收尾', provider: provider.id, model: provider.model,
  messages: [{id: 'u1', role: 'user', status: 'complete', content: '优化运行中和结尾的显示。'}, fresh()]};
const evidence = {passed: false, output, checks: [], failures: [], pageErrors: [], externalRequests: []};

const send = (res, value) => {res.setHeader('Content-Type', 'application/json; charset=utf-8'); res.end(JSON.stringify(value));};
const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://fixture');
  res.setHeader('Cache-Control', 'no-store');
  if (url.pathname === '/api/bootstrap') return send(res, {providers: [provider], projects: [project], default_provider: provider.id, default_model: provider.model, default_mode: 'full'});
  if (url.pathname === '/api/chat') return send(res, {chat});
  if (url.pathname === '/api/chats' || url.pathname === '/api/chats/recent') return send(res, {chats: [chat], total: 1});
  if (url.pathname === '/api/runs/active') return send(res, {runs: []});
  if (url.pathname === '/api/drafts') return send(res, {drafts: []});
  if (url.pathname.startsWith('/api/')) return send(res, {});
  if (url.pathname === '/layout.css') {res.setHeader('Content-Type', 'text/css'); return res.end('');}
  const dir = path.join(root, 'static');
  const file = path.resolve(dir, url.pathname === '/' ? 'index.html' : url.pathname.slice(1));
  if (!file.startsWith(dir + path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {res.statusCode = 404; return res.end();}
  const mime = {'.html': 'text/html', '.js': 'application/javascript', '.css': 'text/css', '.woff2': 'font/woff2', '.png': 'image/png'};
  res.setHeader('Content-Type', (mime[path.extname(file)] || 'application/octet-stream') + '; charset=utf-8');
  res.end(fs.readFileSync(file));
});
async function check(name, action) {
  try {await action(); evidence.checks.push(name);} catch (error) {evidence.failures.push({name, error: String(error.stack || error)});}
}

async function main() {
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = 'http://127.0.0.1:' + server.address().port;
  const browser = await chromium.launch({channel: 'msedge', headless: true});
  try {
    const context = await browser.newContext({viewport: {width: 1280, height: 860}});
    await context.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.origin === origin || url.protocol === 'data:') return route.continue();
      evidence.externalRequests.push(url.href); return route.abort();
    });
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    page.on('pageerror', error => evidence.pageErrors.push(error.message));
    await page.goto(origin + '/#token=fx&chat=c1');
    await page.waitForFunction(() => typeof state !== 'undefined' && state.chat?.id === 'c1');
    const run = patch => page.evaluate(p => {
      let r = state.runs.get(state.chat.id);
      if (!r) {r = {id: 'r1', chatId: state.chat.id, status: 'running', statusText: '', output: '', draft: '', process: [], tools: [], after: 0}; state.runs.set(state.chat.id, r);}
      Object.assign(r, p); paintRun(r); updateComposer();
    }, patch);
    const text = selector => page.locator(selector).first().textContent();
    const reload = () => page.evaluate(async () => {state.runs.delete(state.chat.id); await loadChat('c1'); updateComposer();});

    await run({process: segments, tools: steps, activity});
    await check('running heading names the current action and shows plan progress', async () => {
      assert.equal(await text('.message-work-heading'), '正在运行命令');
      const count = await text('.message-work-count');
      assert(count.startsWith('计划 2/3 · 1 分 2'), count);
      assert.equal(await page.locator('.message-work').getAttribute('data-state'), 'running');
      assert.equal(await page.locator('.message-work').evaluate(node => node.open), true, 'live work opens by itself');
    });
    await check('live elapsed time ticks without new events', async () => {
      const before = await text('.message-work-count');
      await page.waitForTimeout(2200);
      const after = await text('.message-work-count');
      assert.notEqual(after, before, before + ' -> ' + after);
    });
    await check('expanded log hides finished-step labels and keeps running ones', async () => {
      const labels = await page.locator('.message-work-body .tool-status').evaluateAll(nodes => nodes.map(node => [node.textContent, getComputedStyle(node).display]));
      assert(labels.some(([label, display]) => label === '进行中' && display !== 'none'), JSON.stringify(labels));
      assert(labels.filter(([label]) => label === '已完成').every(([, display]) => display === 'none'), JSON.stringify(labels));
    });
    await check('process segments are not separated by an empty copy-button line', async () => {
      const gap = await page.evaluate(() => {const [a, b] = [...document.querySelectorAll('.message-work-body .process-text')]; return b.getBoundingClientRect().top - a.getBoundingClientRect().bottom;});
      assert(gap < 32, 'gap ' + gap); // was ~55px when the hidden copy button reserved a line
    });

    // The CLI's own reasoning summary: "正在思考" while thinking, then a folded "思考了 N 秒" row.
    const thought = {seq: 3, step: 3, kind: 'thought', elapsed_ms: 2500, text: '需要先确认配置文件位置。', saved: true};
    await page.evaluate(() => {const r = state.runs.get(state.chat.id); r.tools = r.tools.map(t => ({...t, status: 'complete'}));});
    await run({thinking: {preview: '正在比较两种做法'}});
    await check('thinking shows its own heading and live preview', async () => {
      assert.equal(await text('.message-work-heading'), '正在思考');
      assert.equal(await text('.message-work-latest'), '正在比较两种做法');
    });
    await run({thinking: null, process: [...segments, thought]});
    await check('thought renders as a folded row with its duration; the preview stays on public text', async () => {
      assert.equal(await text('.message-work-latest'), '已调整信息层级，准备运行浏览器验证。');
      assert.equal(await page.locator('.process-thought').count(), 1);
      assert.equal(await text('.process-thought-summary'), '思考了 2.5 秒');
      assert.equal(await page.locator('.process-thought').evaluate(node => node.open), false);
      await page.locator('.process-thought-summary').click();
      await run({process: [...segments, thought, {seq: 4, step: 4, text: '已确认位置。', saved: true}]});
      assert.equal(await page.locator('.process-thought').evaluate(node => node.open && !node.hidden), true);
      assert((await text('.process-thought .process-text')).includes('配置文件位置'));
    });
    const durations = [3300,2600,4700,3900,3100,5000,2300,4200,3000,3300,2500,7000];
    const silent = Array.from({length:407}, (_,i)=>({seq:i+4,step:i+4,kind:'thought',elapsed_ms:durations[i%12],text:i%2?'  ':'',saved:true}));
    await run({process: [...segments, thought,...silent]});
    await check('duration-only events never create rows, count as process, or hide a public summary', async () => {
      assert.equal(await page.locator('.process-thought-silent').count(), 0);
      assert.equal(await page.locator('.process-segment').count(),3);
      assert.equal(await text('.process-count'),' · 3 段');
      assert.equal(await page.locator('.process-thought[open]').count(),1);
      assert.equal(await text('.process-thought-summary'),'思考了 2.5 秒');
      assert.equal(await page.evaluate(events=>{
        const run={process:[]};
        for(const s of events)applyTextEvent(run,{text:s.text,segment:{...s,final:false}});
        return run.process.length;
      },silent),0);
    });
    await run({process:silent});
    await check('a silent-only run leaves no empty process section', async()=>{
      assert.equal(await page.locator('.process-details').count(),0);
    });
    await run({process:[...segments,thought]});
    await page.locator('.process-thought-summary').click();
    await page.screenshot({path: path.join(output, 'thought-open.png'), animations: 'disabled'});
    await run({process: segments, tools: steps});

    await run({tools: done, draft: '已优化运行状态。'});
    await check('streaming answer hides the stale progress preview', async () => {
      assert.equal(await text('.message-work-heading'), '正在回复');
      assert.equal(await text('.message-work-latest'), '');
    });

    await run({draft: '', waiting: {call_id: 'q1', question: '采用当前显示方式？', options: ['采用', '继续调整']},
      tools: [...done, {name: 'ask_user', call_id: 'q1', status: 'waiting', arguments: {question: '采用当前显示方式？', options: ['采用', '继续调整']}}]});
    await check('waiting question follows activity and resources, right before the answer', async () => {
      assert.equal(await text('.message-work-heading'), '工作过程');
      assert.equal(await text('.message-work-latest'), '');
      assert.match(await text('.ask-card'),/模型在等你回答.*采用当前显示方式/s);
      assert.equal(await page.locator('.ask-card button').count(),2);
      const order = await page.evaluate(() => [...document.querySelector('#messageList .message.assistant').children].map(node => node.className.split(' ')[0]));
      const at = name => order.indexOf(name);
      assert(at('message-work') >= 0 && at('ask-card') > at('message-work') && at('ask-card') < at('message-content'), order.join(','));
      if (at('message-resources') >= 0) assert(at('message-resources') < at('ask-card'), order.join(','));
      assert.equal(await page.locator('.ask-card').evaluate(node => getComputedStyle(node).position), 'sticky');
    });
    await run({waiting: null});
    await page.screenshot({path: path.join(output, 'running.png'), animations: 'disabled'});

    chat.messages[1] = {...chat.messages[1], status: 'complete', content: '已优化运行状态。', process: segments, tools: done, activity};
    await reload();
    await check('completed reply reads as finished with recorded time, folds by itself, clock stopped', async () => {
      assert.equal(await text('.message-work-heading'), '已处理');
      assert.equal(await text('.message-work-count'), '1 分 22 秒');
      assert.equal(await page.locator('.message-work').getAttribute('data-live-start'), null);
      assert.equal(await page.locator('.message-work').evaluate(node => node.open), false);
      await page.waitForTimeout(1200);
      assert.equal(await page.evaluate(() => workClock), 0);
    });
    await page.screenshot({path: path.join(output, 'complete.png'), animations: 'disabled'});

    chat.messages[1] = fresh({status: 'error', content: '修改样式时连接中断。\n\n来源连接中断（HTTP 502）。', process: segments, activity,
      tools: [...done.slice(0, 3), {...command, status: 'error', result: {ok: false, error: '命令超时'}}]});
    await reload();
    await check('failed reply shows 未完成 and a notice above the actions', async () => {
      assert.equal(await text('.message-work-heading'), '未完成');
      assert((await text('.message-work-count')).startsWith('1 次失败'));
      assert.equal(await page.locator('.message-status.error').count(), 1);
      assert.equal(await page.locator('.message-status').evaluate(node => node.nextElementSibling?.classList.contains('message-actions')), true);
    });
    await page.screenshot({path: path.join(output, 'error.png'), animations: 'disabled'});

    chat.messages[1] = fresh({status: 'cancelled', content: '已读取入口文件。\n\n已停止生成。', process: segments, tools: done.slice(0, 2), activity});
    await reload();
    await check('stopped reply says 已停止 once', async () => {
      assert.equal(await text('.message-work-heading'), '已停止');
      assert.equal(await page.locator('.message-status').count(), 0);
    });
    chat.messages[1] = fresh({status: 'cancelled', content: '已读取入口文件。', process: segments, tools: done.slice(0, 2), activity});
    await reload();
    await check('stopped reply without the saved stop line keeps its notice', async () => assert.equal(await page.locator('.message-status.cancelled').count(), 1));

    // A choice the user made while it ran (fold, then unfold) survives the end of the run.
    chat.messages[1] = fresh();
    await reload();
    await run({id: 'r2', status: 'running', process: segments, thinking: null, waiting: null, draft: '', output: ''});
    await check('the user\'s own unfold during the run stays after completion', async () => {
      assert.equal(await page.locator('.message-work').evaluate(node => node.open), true);
      await page.locator('.message-work-summary').click();
      assert.equal(await page.locator('.message-work').evaluate(node => node.open), false);
      await page.locator('.message-work-summary').click();
      chat.messages[1] = {...chat.messages[1], status: 'complete', content: '完成。', process: segments, activity};
      await reload();
      assert.equal(await page.locator('.message-work').evaluate(node => node.open), true);
    });

    chat.messages[1] = fresh({status: 'complete', content: '简单回复。'});
    await reload();
    await check('simple replies have no activity section', async () => assert.equal(await page.locator('.message-work').count(), 0));

    await check('a text-only reply saved as the backend exited is reconciled once, even after switching chats',async()=>{
      const notices=[];
      await page.exposeFunction('recordNotice',n=>notices.push(n));
      await page.evaluate(()=>{
        window.chrome.webview={postMessage:m=>{if(m.type==='attention')recordNotice(m.kind);}};
      });
      await page.route('**/api/run?*',r=>r.fulfill({status:400,contentType:'application/json',body:JSON.stringify({code:'run_missing',error:'任务记录不存在'})}));
      for(const switchAway of [false,true]){
        chat.messages[1]=fresh();
        await reload();
        await run({id:'missing',tools:[],process:[],waiting:null});
        chat.messages[1]={...chat.messages[1],content:'刚好完成',status:'complete'};
        const after=await page.evaluate(async away=>{
          const r=state.runs.get('c1');
          if(away)state.chat={id:'elsewhere',messages:[]};
          await pollRun(r);
          return [state.runs.has('c1'),state.chat.id,state.chat.messages.at(-1)?.content||'',$('errorBanner').hidden];
        },switchAway);
        assert.deepEqual(after,[false,switchAway?'elsewhere':'c1',switchAway?'':'刚好完成',true]);
      }
      assert.deepEqual(notices,['complete','complete']);
      await page.unroute('**/api/run?*');
    });
    await check('an adopted replay does not re-notify answered questions or resend user input',async()=>{
      chat.messages[1]=fresh();
      await reload();
      await run({id:'adopted',tools:[],process:[],draft:'旧片段',after:14,instanceId:'old'});
      const cursors=[];
      await page.route('**/api/run?*',r=>{
        const after=new URL(r.request().url()).searchParams.get('after');cursors.push(after);
        const events=after==='0'?[
          {type:'tool',name:'ask_user',status:'waiting',call_id:'q',arguments:{question:'还在吗？'}},
          {type:'input',kind:'answer',id:'a',question_id:'q',text:'在',consumed:true},
          {type:'input',kind:'note',id:'n',text:'补充',consumed:true},
          {type:'delta',text:'已恢复的片段'}]:[];
        return r.fulfill({contentType:'application/json',body:JSON.stringify({instance_id:'new',status:'running',events,next:4})});
      });
      const observed=await page.evaluate(async()=>{
        const notifications=[];window.chrome.webview.postMessage=m=>notifications.push(m.kind);
        const r=state.runs.get('c1');await pollRun(r);
        state.runs.delete('c1');
        return [r.draft,notifications,r.waiting?.submitted,r.tools.find(t=>t.call_id==='note-n')?.status];
      });
      assert.deepEqual(cursors,['14','0']);
      assert.deepEqual(observed,['已恢复的片段',[],true,'complete']);
      await page.unroute('**/api/run?*');
    });
    await page.setViewportSize({width: 390, height: 800});
    chat.messages[1] = fresh({status: 'complete', content: '已优化运行状态。', process: segments, tools: done, activity});
    await page.evaluate(async () => {closeSidebar?.(); await loadChat('c1');});
    await page.locator('.message-work-summary').click();
    await check('390px viewport has no horizontal overflow', async () => {
      const box = await page.evaluate(() => ({viewport: innerWidth, width: document.documentElement.scrollWidth}));
      assert(box.width <= box.viewport + 1, JSON.stringify(box));
    });
    await check('no runtime errors or external requests', async () => {
      assert.deepEqual(evidence.pageErrors, []); assert.deepEqual(evidence.externalRequests, []);
    });
  } finally {
    await browser.close();
  }
  evidence.passed = evidence.failures.length === 0;
}

main().catch(error => evidence.failures.push({name: 'fixture execution', error: String(error.stack || error)})).finally(async () => {
  await new Promise(resolve => server.close(resolve));
  fs.writeFileSync(path.join(output, 'receipt.json'), JSON.stringify(evidence, null, 2));
  console.log(JSON.stringify({passed: evidence.passed, checks: evidence.checks.length, failures: evidence.failures}, null, 2));
  process.exitCode = evidence.passed ? 0 : 1;
});
