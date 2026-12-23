// Real desktop UI, HTTP server, inbox and Codex adapter. No model, external traffic or user profile.
const env = require('./browser_env.cjs'), {chromium} = env.loadPlaywright();
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), cp = require('node:child_process');
const root = path.resolve(__dirname, '..'), output = env.outputDir('async-ui');
const data = fs.mkdtempSync(path.join(output, 'mw-codex-fixture-'));
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
const choices = ['独立发布', '同一仓库', '手机私有'], freeText = '只发布桌面版，保留历史。';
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
    '--worker', path.join(__dirname, 'cli_async_questions_worker.py'), '--idle-seconds', '0'],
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
  const card = page.locator('.ask-card'), buttons = card.locator('.ask-options button');
  const waitCard = async question => {
    await card.locator('.ask-question').filter({hasText: question}).waitFor({state: 'visible'});
    assert.equal(await card.count(), 1);
    const call = await card.getAttribute('data-call-id');
    assert(call);
    return call;
  };
  await page.goto(base + '/#token=' + session.token + '&chat=' + chat.id);
  await page.waitForFunction(id => state.chat?.id === id, chat.id);
  await page.locator('#promptInput').fill('检查异步提问');
  await page.locator('#sendMessage').click();
  const first = await waitCard('希望怎样拆分？');
  assert.deepEqual(await buttons.allTextContents(), choices);
  await page.waitForFunction(() => document.querySelector('.process-details')?.textContent.includes('继续处理其余工作。'));
  await page.screenshot({path: path.join(output, 'first-question.png')});
  await page.reload();
  assert.equal(await waitCard('希望怎样拆分？'), first, 'reload must recover the same unanswered card');
  assert.deepEqual(await buttons.allTextContents(), choices);
  await buttons.nth(1).click();
  const second = await waitCard('版本说明？');
  assert.notEqual(first, second);
  assert.equal(await buttons.count(), 0);
  await page.locator('#promptInput').fill(freeText);
  await page.locator('#promptInput').press('Enter');
  await page.waitForFunction(id => state.chat?.id === id && !state.runs.has(id), chat.id);
  assert.deepEqual(inputs.map(input => [input.expected_waiting, input.text, input.send_now]),
                   [[first, choices[1], undefined], [second, freeText, undefined]]);
  const saved = (await api('/api/chat?id=' + chat.id)).chat;
  const assistant = saved.messages.findLast(message => message.role === 'assistant');
  assert.equal(assistant.status, 'complete');
  assert.equal(assistant.content, '收到两次回答，同一仓库，' + freeText);
  const asks = assistant.tools.filter(tool => tool.name === 'ask_user');
  assert.deepEqual(asks.map(tool => [tool.call_id, tool.status, tool.result.result.answer]),
                   [[first, 'complete', choices[1]], [second, 'complete', freeText]]);
  assert(!assistant.process.some(segment => segment.text.includes('- 独立发布')), 'no duplicate Markdown fallback');
  await page.reload();
  await page.waitForFunction(id => state.connected && state.chat?.id === id, chat.id);
  const work = page.locator('.message-work');
  if (!await work.evaluate(node => node.open)) await work.locator('.message-work-summary').click();
  const history = page.locator('.interaction-note.ask');
  assert.equal(await history.count(), 2);
  assert.match(await history.first().innerText(), /希望怎样拆分？[\s\S]*同一仓库/);
  assert.match(await history.last().innerText(), /版本说明？[\s\S]*只发布桌面版，保留历史。/);
  assert.equal(await card.count(), 0);
  assert.deepEqual(errors, []);
  await page.screenshot({path: path.join(output, 'answered-history.png')});
  console.log('cli_async_questions_ui OK: pending reload, 3 buttons, 2 steer replies, persisted history');
}

main().catch(error => { console.error(error); process.exitCode = 1; }).finally(async () => {
  if (browser) await browser.close();
  if (server && server.exitCode === null) {
    if (session && base) try { await api('/api/shutdown', {}); } catch {}
    for (let i = 0; i < 30 && server.exitCode === null; ++i) await delay(100);
    if (server.exitCode === null) server.kill();
  }
  const resolved = path.resolve(data);
  if (path.dirname(resolved) === path.resolve(output) && path.basename(resolved).startsWith('mw-codex-fixture-'))
    fs.rmSync(resolved, {recursive: true, force: true, maxRetries: 8, retryDelay: 150});
});
