// Exercise the actual launcher and browser across a Windows backend replacement.
// No production session, CLI login, model requests or changes to source timestamps.
'use strict';
const assert = require('node:assert/strict');
const cp = require('node:child_process');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const env = require('./browser_env.cjs');
if (process.platform !== 'win32') {
  console.log('desktop_handover_ui SKIP (live worker adoption requires Windows)');
  process.exit(0);
}
const {chromium} = env.loadPlaywright();
const root = path.resolve(__dirname, '..');
const output = env.outputDir('desktop-handover');
const run = fs.mkdtempSync(path.join(output, 'fixture-'));
const data = path.join(run, 'data');
fs.mkdirSync(data);
const python = cp.execFileSync(env.pythonExe(), ['-B', '-c', 'import sys;print(sys.executable)'],
  {windowsHide:true, encoding:'utf8'}).trim();
const options = {cwd:root, windowsHide:true, env:{...process.env, PYTHONDONTWRITEBYTECODE:'1',
  CODEX_HOME:path.join(run, 'codex'), USERPROFILE:run, APPDATA:run, LOCALAPPDATA:run,
  TEMP:run, TMP:run, MODEL_WORKBENCH_DATA_DIR:data}};
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
const write = (name, value) => fs.writeFileSync(path.join(data, name), JSON.stringify(value));
const session = () => JSON.parse(fs.readFileSync(path.join(data, 'session.json'), 'utf8'));
const marker = name => fs.writeFileSync(path.join(data, name), '');
const draft = '这一条只是草稿，保留在输入框。';
const prefix = '升级前第一段，', preview = prefix + '升级后第二段。';
const answer = '接管完成，共收到 2 条补充。';
let server, browser, catalog;
const report = {passed:false};

async function api(auth, route, body) {
  const res = await fetch('http://127.0.0.1:' + auth.port + route, {
    headers:{'X-Workbench-Token':auth.token, 'Content-Type':'application/json'},
    method:body === undefined ? 'GET' : 'POST', body:JSON.stringify(body),
    redirect:'error', signal:AbortSignal.timeout(7000)
  });
  assert.equal(res.status, 200, route + ' HTTP ' + res.status);
  return res.json();
}

async function main() {
  const model = {id:'gpt-6.2-astra', capabilities:['text','tools'], verified:true};
  catalog = http.createServer((req,res) => {
    res.writeHead(req.method === 'GET' ? 200 : 405, {'Content-Type':'application/json'});
    res.end(JSON.stringify({data:[model]}));
  });
  await new Promise(resolve => catalog.listen(0, '127.0.0.1', resolve));
  write('providers.json', {schema_version:1, providers:[{id:'fixture', label:'离线验证', vendor:'Synthetic',
    protocol:'chat_completions', base_url:'http://127.0.0.1:' + catalog.address().port + '/v1',
    auth:{mode:'none'}, model:model.id, models:[model]}]});
  write('settings.json', {default_provider:'fixture', default_model:model.id});
  write('memory_settings.json', {version:1, auto_enabled:false, semantic_enabled:false});
  // Only this process sees an out-of-date code stamp. The launcher and the
  // replacement backend are unmodified and use their normal stale/busy checks.
  const start = "import server; server.STARTUP_CODE['server.py'] = -1; server.main()";
  server = cp.spawn(python, ['-B','-c',start,'--data-dir',data,'--no-background-memory',
    '--worker',path.join(__dirname, 'desktop_handover_fixture.py')], {...options, stdio:'ignore'});
  for (let i = 0; i < 200 && !fs.existsSync(path.join(data, 'session.json')); i++) {
    assert.equal(server.exitCode, null, 'isolated server stopped at startup');
    await delay(100);
  }
  const before = session();
  assert.equal(before.pid, server.pid);
  browser = await chromium.launch({channel:'msedge', headless:true});
  const page = await browser.newPage({viewport:{width:1320, height:900}});
  page.setDefaultTimeout(20000);
  const errors = [];
  page.on('pageerror', err => errors.push(err.message));
  await page.goto('http://127.0.0.1:' + before.port + '/#token=' + before.token);
  await page.waitForFunction(() => state.connected && state.project && state.provider === 'fixture');
  await page.evaluate(() => {
    // An automatic navigation would lose this probe even if a saved draft was restored.
    window.handoverProbe = {alerts:0, notifications:[]};
    const banner = document.getElementById('errorBanner');
    new MutationObserver(() => { if (!banner.hidden) handoverProbe.alerts++; })
      .observe(banner, {attributes:true, childList:true, subtree:true});
    window.chrome.webview = {postMessage(message) {
      if (message.type === 'attention') handoverProbe.notifications.push(message.kind);
    }};
  });
  const input = page.locator('#promptInput');
  await input.fill('离线验证后台接管');
  await page.locator('#sendMessage').click();
  await page.waitForFunction(text => state.runs.get(state.chat?.id)?.draft === text, prefix);
  const {chat, id} = await page.evaluate(() => ({chat:state.chat.id, id:state.runs.get(state.chat.id).id}));
  const route = '/api/run?id=' + id;
  // Host-generated input events are not worker journal entries. This offsets
  // the old cursor so blindly retaining it across a replay can skip text.
  for (const text of ['补充一', '补充二']) await api(before, '/api/run/input', {run_id:id, text});
  await page.waitForFunction(() => state.runs.get(state.chat.id)?.inputs?.size === 2);
  await input.fill(draft);
  await page.locator('#draftStatus', {hasText:'草稿已保存'}).waitFor();
  const oldRun = await api(before, route);
  const ping = await api(before, '/api/ping');
  assert(ping.stale && ping.busy && ping.handover);
  assert.deepEqual(ping.handover_blocked, []);
  assert(oldRun.instance_id);
  assert.equal(oldRun.status, 'running');

  // Write new deltas in the handover gap while the original worker is alive.
  server.once('exit', () => marker('continue'));
  const started = Date.now();
  marker('restart');
  for(let i=0;i<450&&!fs.existsSync(path.join(data,'launched'));i++)await delay(100);
  assert(fs.existsSync(path.join(data,'launched')),'worker did not finish its own backend upgrade');
  report.launched_by_active_worker=true;
  report.launch_ms = Date.now() - started;
  const after = session();
  assert.notEqual(after.pid, before.pid);
  assert(after.port === before.port && after.token === before.token, 'desktop session changed');
  const adopted = await api(before, route);
  assert(adopted.instance_id && adopted.instance_id !== oldRun.instance_id);
  assert.equal(adopted.id, id);
  assert.equal(adopted.status, 'running');
  report.version = after.version;
  report.same_session_new_backend = true;
  await page.waitForFunction(text => state.runs.get(state.chat?.id)?.draft === text, preview);
  const content = page.locator('#messageList .message-content').last();
  assert.equal(await content.textContent(), preview);
  assert.equal(await input.inputValue(), draft);
  const live = await page.evaluate(() => {
    const row = state.runs.get(state.chat.id);
    return {id:row.id, instance:row.instanceId, process:row.process.map(p => p.text), notes:row.inputs?.size};
  });
  assert.deepEqual(live, {id, instance:adopted.instance_id, process:['已核对需要接管的任务。'], notes:2});
  assert.equal(await page.locator('#messageList .process-text').filter({hasText:'已核对需要接管的任务。'}).count(), 1);
  report.process_segment_once = true;
  report.stream_exact = true;
  await page.screenshot({path:path.join(output, 'after-handover.png')});
  marker('finish');
  await page.waitForFunction(text => !state.runs.has(state.chat?.id) &&
    state.chat?.messages.at(-1)?.content === text, answer);
  assert.equal(await content.textContent(), answer);
  assert.equal(await input.inputValue(), draft);
  const saved = await api(before, '/api/chat?id=' + chat);
  assert.equal(saved.chat.messages.length, 2);
  assert.equal(saved.chat.messages.at(-1).status, 'complete');
  assert.equal(saved.chat.messages.at(-1).content, answer);
  const drafts = (await api(before, '/api/drafts')).drafts;
  assert.equal(drafts.find(d => d.chat_key === chat)?.text, draft);
  assert.deepEqual(await page.evaluate(() => window.handoverProbe), {alerts:0, notifications:['complete']});
  assert.deepEqual(errors, []);
  assert(await page.locator('#errorBanner').isHidden());
  Object.assign(report, {same_page:true, draft_preserved:true, supplements_received:2,
    error_alerts:0, completion_notifications:1, passed:true});
}

async function cleanup() {
  catalog?.close();
  await browser?.close();
  marker('continue');
  marker('finish');
  if (fs.existsSync(path.join(data, 'session.json'))) {
    const isolated = session();
    await api(isolated, '/api/shutdown', {}).catch(() => {});
    for (let i = 0; i < 100; i++) {
      try { process.kill(isolated.pid, 0); } catch { break; }
      await delay(100);
    }
    assert.throws(() => process.kill(isolated.pid, 0), 'isolated server is still running');
  } else if (server?.exitCode === null) server.kill();
  assert(path.dirname(run) === output && path.basename(run).startsWith('fixture-'));
  fs.rmSync(run, {recursive:true, force:true, maxRetries:4});
}

main().finally(cleanup).catch(err => {
  report.passed = false;
  report.error = String(err.message).replace(/#token=[^\s"']+/g, '#token=[redacted]');
  process.exitCode = 1;
}).finally(() => {
  fs.writeFileSync(path.join(output, 'report.json'), JSON.stringify(report, null, 2));
  console.log(JSON.stringify(report, null, 2));
});
