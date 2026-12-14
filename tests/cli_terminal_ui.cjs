// A registered synthetic CLI runs inside the real Windows PTY, HTTP server and embedded xterm.
const {loadPlaywright, pythonExe, menuClick} = require('./browser_env.cjs');
const {chromium} = loadPlaywright();
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const {spawn} = require('node:child_process');
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

async function main() {
  const root = path.resolve(__dirname, '..');
  const data = fs.mkdtempSync(path.join(os.tmpdir(), 'mw-terminal-ui-'));
  const server = spawn(pythonExe(), ['-B', path.join(__dirname, 'test_cli_terminal.py'), 'server',
    '--data-dir', data, '--worker', path.join(__dirname, 'ui_fake_worker.py'), '--idle-seconds', '0'],
    {cwd: root, windowsHide: true, stdio:'ignore'});
  let browser;
  try {
    const file = path.join(data, 'session.json');
    for (let i = 0; i < 150 && !fs.existsSync(file); ++i) await delay(100);
    const {port, token} = JSON.parse(fs.readFileSync(file, 'utf8'));
    const base = 'http://127.0.0.1:' + port;
    async function api(route, body) {
      const response = await fetch(base + route, {method:body ? 'POST' : 'GET',
        headers:{'X-Workbench-Token':token, 'Content-Type':'application/json'}, body:body && JSON.stringify(body)});
      const result = await response.json();
      assert.equal(response.status, 200, JSON.stringify(result));
      return result;
    }
    const directory = path.join(data, 'project');
    fs.mkdirSync(directory);
    const {project} = await api('/api/projects', {name:'终端合成项目', path:directory});
    const {chat} = await api('/api/chats', {project_id:project.id, provider:'agy_cli', model:'synthetic-model'});
    browser = await chromium.launch({channel:'msedge', headless:true});
    const page = await browser.newPage({viewport:{width:1200,height:840}});
    await page.route('**/*', route => new URL(route.request().url()).origin === base ? route.continue() : route.abort());
    await page.goto(base + '/#token=' + token + '&chat=' + chat.id);
    await page.waitForFunction(id => state.chat?.id === id, chat.id);
    await menuClick(page,'#cliSettingsButton');
    await page.locator('#cliTerminalOpen').click();
    await page.waitForFunction(() => document.querySelector('#cliTerminalStatus').textContent.includes('运行中'));
    const frame = page.frameLocator('#cliTerminalFrame');
    const contents = frame.locator('.xterm-rows');
    await contents.getByText('MW_TERMINAL_READY', {exact:false}).first().waitFor();
    await frame.locator('textarea').pressSequentially('TEST42');
    await frame.locator('textarea').press('Enter');
    await contents.getByText('RECEIVED_TEST42', {exact:false}).first().waitFor();
    assert.equal((await api('/api/ping')).busy, true);
    await page.locator('#cliTerminalClose').click();
    for (let i = 0; i < 30 && (await api('/api/ping')).busy; ++i) await delay(100);
    assert.equal((await api('/api/ping')).busy, false);
    console.log('PASS · embedded CLI typed input, actual PTY output, close and idle');
  } finally {
    if (browser) await browser.close();
    server.kill();
    if (server.exitCode === null) await Promise.race([new Promise(resolve => server.once('exit', resolve)), delay(3000)]);
    fs.rmSync(data, {recursive:true,force:true,maxRetries:8,retryDelay:120});
  }
}
main().catch(error => { console.error(error); process.exitCode=1; });
