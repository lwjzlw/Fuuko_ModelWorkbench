// Real desktop UI, HTTP server, inbox and Claude adapter. No model, external traffic or user profile.
const env = require('./browser_env.cjs'), {chromium} = env.loadPlaywright();
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), cp = require('node:child_process');
const root = path.resolve(__dirname, '..'), output = env.outputDir('question-cards');
const data = fs.mkdtempSync(path.join(output, 'mw-question-fixture-'));
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
let server, browser, session, base;

async function api(route, body) {
  const response = await fetch(base + route, {
    method: body === undefined ? 'GET' : 'POST',
    headers: {'X-Workbench-Token': session.token, 'Content-Type': 'application/json'},
    body: JSON.stringify(body)
  });
  const result = await response.json();
  assert.equal(response.status, 200, result.error || route);
  return result;
}

async function main() {
  const save = (name, value) => fs.writeFileSync(path.join(data, name), JSON.stringify(value));
  const model = 'fixture-model', provider = 'codex_fixture';
  save('providers.json', {schema_version: 1, providers: [
    {id: 'api_fixture', label: 'Synthetic API', protocol: 'responses', base_url: 'https://synthetic.invalid',
     model, models: [model], auth: {mode: 'none'}},
    {id: provider, label: 'Synthetic Codex', protocol: 'cli_codex', api_source_id: 'api_fixture',
     cli_api_protocol: 'responses', base_url: 'https://synthetic.invalid', model, auth: {mode: 'bearer'}}
  ]});
  save('settings.json', {default_provider: provider, default_model: model});
  save('memory_settings.json', {version: 1, auto_enabled: false, semantic_enabled: false});
  server = cp.spawn(env.pythonExe(), ['-B', path.join(root, 'server.py'), '--data-dir', data,
    '--worker', path.join(__dirname, 'question_cards_worker.py'), '--idle-seconds', '0'],
    {windowsHide: true, stdio: ['ignore', 'ignore', 'pipe'], env: {...process.env, PYTHONDONTWRITEBYTECODE: '1'}});
  let stderr = '';
  server.stderr.on('data', chunk => stderr += chunk);
  for (let i = 0; i < 150 && !session; ++i) {
    try { session = JSON.parse(fs.readFileSync(path.join(data, 'session.json'), 'utf8')); }
    catch { await delay(100); }
  }
  assert(session, stderr || 'fixture startup timed out');
  base = 'http://127.0.0.1:' + session.port;
  const directory = path.join(data, 'project');
  fs.mkdirSync(directory);
  for (const file of ['a.png','b.png','c.png']) fs.copyFileSync(path.join(root,'static','logo.png'),path.join(directory,file));
  fs.writeFileSync(path.join(directory,'说明.md'),'方案说明');
  fs.writeFileSync(path.join(directory,'私有.md'),'不属于提问');
  const {project} = await api('/api/projects', {name: '离线交互验证', path: directory});
  const {chat} = await api('/api/chats', {project_id: project.id, provider, model, title: '异步提问回归'});
  browser = await chromium.launch({channel: 'msedge', headless: true});
  const page = await browser.newPage({viewport: {width: 1280, height: 920}});
  page.setDefaultTimeout(14000);
  const errors = [], inputs = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', route => {
    const request = route.request(), url = new URL(request.url());
    if (url.origin !== base) return route.abort();
    if (url.pathname === '/api/run/input') inputs.push(request.postDataJSON());
    return route.continue();
  });
  await page.goto(base + '/#token=' + session.token + '&chat=' + chat.id);
  await page.waitForFunction(id => state.chat?.id === id, chat.id);
  await page.locator('#promptInput').fill('检查选项与图片');
  await page.locator('#sendMessage').click();
  const card = page.locator('.ask-card'), checks = card.locator('input[type=checkbox]');
  await card.locator('.ask-submit').waitFor();
  assert.equal(await checks.count(),3);
  assert.equal(await card.locator('.ask-file').count(),4);
  await card.locator('.ask-file img').first().waitFor();
  assert(await card.locator('.ask-submit').isDisabled());
  await checks.nth(0).check();await checks.nth(2).check();
  await card.locator('textarea').fill('再看一版灰色');
  const call = await card.getAttribute('data-call-id');
  const run = await page.evaluate(()=>state.runs.get(state.chat.id).id);
  await page.waitForFunction(async()=>{await state.runs.get(state.chat.id)?.saveAnswer;return true;});
  assert.equal(inputs.length,0);
  assert.equal((await api('/api/run?id='+run+'&after=0')).question_draft.custom,'再看一版灰色');
  await page.screenshot({path:path.join(output,'multiple.png')});
  await card.locator('.ask-file').filter({hasText:'a.png'}).click();
  await page.locator('.resource-preview-body img').waitFor();
  await page.keyboard.press('Escape');
  const scope = {question_id:call,run_id:run,chat_id:chat.id};
  const readRef = path => api('/api/question/file?'+new URLSearchParams({...scope,path}));
  assert.equal((await readRef('说明.md')).path,path.join(directory,'说明.md'));
  await assert.rejects(readRef('私有.md'));
  await assert.rejects(readRef('../settings.json'));
  await page.evaluate(()=>{for(const k of Object.keys(sessionStorage))if(k.startsWith('mw-answer:'))sessionStorage.removeItem(k);});
  await page.reload();
  await card.locator('.ask-submit').waitFor();
  assert.equal(await card.getAttribute('data-call-id'),call);
  assert.deepEqual(await checks.evaluateAll(xs=>xs.map(x=>x.checked)),[true,false,true]);
  assert.equal(await card.locator('textarea').inputValue(),'再看一版灰色');
  await page.setViewportSize({width:400,height:740});
  await page.evaluate(()=>closeSidebar());await page.waitForTimeout(420);
  assert(await card.evaluate(c=>c.scrollWidth<=c.clientWidth+1 && c.querySelector('.ask-submit').getBoundingClientRect().bottom<=c.getBoundingClientRect().bottom));
  await page.screenshot({path:path.join(output,'narrow.png')});
  await card.locator('.ask-submit').evaluate(b=>{b.click();b.click();});
  await card.locator('.ask-skip').waitFor();
  assert.equal(inputs.length,1);
  assert.deepEqual(inputs[0].selections,['海蓝, 浅色','松绿']);
  assert.equal(inputs[0].custom,'再看一版灰色');
  await assert.rejects(api('/api/run/input',inputs[0]));
  await card.locator('.ask-skip').click();
  await page.waitForFunction(id=>state.chat?.id===id&&!state.runs.has(id),chat.id);
  assert.equal(inputs.length,2);assert.equal(inputs[1].skipped,true);
  const last=(await api('/api/chat?id='+chat.id)).chat.messages.at(-1);
  assert.equal(last.status,'complete');assert.equal(last.content,'已收到两次回答。');
  await page.reload();
  await page.locator('.message-work-summary').last().click();
  await page.locator('.interaction-note.ask .ask-file').filter({hasText:'b.png'}).click();
  await page.locator('.resource-preview-body img').waitFor();
  assert.deepEqual(errors,[]);
  console.log('question_cards_ui OK: scoped preview, choices, draft recovery, double click, stale request, skip, history');
}

main().catch(error => { console.error(error); process.exitCode = 1; }).finally(async () => {
  if (browser) await browser.close();
  if (server && server.exitCode === null) {
    if (session && base) try { await api('/api/shutdown', {}); } catch {}
    for (let i = 0; i < 30 && server.exitCode === null; ++i) await delay(100);
    if (server.exitCode === null) server.kill();
  }
  const resolved = path.resolve(data);
  if (path.dirname(resolved) === path.resolve(output) && path.basename(resolved).startsWith('mw-question-fixture-'))
    fs.rmSync(resolved, {recursive: true, force: true, maxRetries: 8, retryDelay: 150});
});
