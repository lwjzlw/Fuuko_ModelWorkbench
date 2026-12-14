// Real application HTML/JS with a loopback-only simulated API. Never reads user data.
const env = require('./browser_env.cjs');
const {chromium} = env.loadPlaywright();
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const http = require('http');
const app = path.resolve(__dirname, '..');
const output = env.outputDir('tool-services-ui');
const fixtureKey = 'SyntheticBrowserCredential_ForOfflineTest';
const token = 'isolated-browser-fixture-token';
const evidence = {checks: [], errors: [], externalRequests: [], passed: false};
let browser, server, origin, revision = 4, enabled = false, configured = false;
let posts = [], pluginGets = 0, failNextRead = false;
const pluginPosts = [];
const connectionReads = [];
let selectionEnabled = true, running = true, readable = true, musicEnabled = true;
let snipEnabled = true, snipReadable = true;

function plugins() {
  return {plugins: [
    {id: 'selection_ai', category: 'service', name: '划词 AI', available: readable, enabled: readable && selectionEnabled,
      running: readable ? running : null, modes: [], tools: [],
      description: '选中文字后右键翻译或提问，也可以按 Ctrl+Alt+Q 唤起。支持继续追问。',
      status: readable ? (running ? '正在运行' : '尚未运行') : '划词 AI 响应超时，请刷新后重试。'},
    {id: 'snip_ai', category: 'service', name: '截图 AI', available: snipReadable, enabled: snipReadable && snipEnabled,
      running: snipReadable ? running : null, modes: [], tools: [],
      description: '按 Win+Shift+S，在截图栏旁选择 AI 操作后框选。普通截图不弹窗。',
      status: snipReadable ? (running ? '正在运行' : '尚未运行') : '截图 AI 响应超时，请刷新后重试。'},
    {id: 'deepseek_web', name: 'DeepSeek 联网工具',
      available: enabled && configured, enabled: true, modes: ['full'],
      description: '合成插件状态', status: status().services[0].status},
    {id:'composition', name:'作曲谱面', available:true, enabled:musicEnabled, modes:['read','full']},
    {id:'composition_live', name:'TwelveTake', available:true, enabled:true, modes:['full']}], notes: []};
}

function status() {
  return {revision, services: [{id: 'deepseek', name: 'DeepSeek 搜索与抓取',
    enabled, configured, endpoint: 'https://api.deepseek.com',
    status: enabled && configured ? '可用' : !enabled ? '已关闭' : '未配置密钥'}]};
}
function reply(res, body, code = 200) {
  res.writeHead(code, {'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store'});
  res.end(JSON.stringify(body));
}

(async () => {
  server = http.createServer((req, res) => {
    const route = new URL(req.url, origin || 'http://127.0.0.1').pathname;
    if (route.startsWith('/api/')) {
      if (req.headers['x-workbench-token'] !== token) return reply(res, {error: 'fixture unauthorized'}, 401);
      if (req.method === 'GET' && ['/api/extensions','/api/tool-services','/api/bilibili-auth'].includes(route)) connectionReads.push(route);
      if (route === '/api/tool-services') {
        if (req.method === 'GET') {
          if (failNextRead) { failNextRead = false; return reply(res, {error: '合成状态读取失败'}, 500); }
          return reply(res, status());
        }
        let raw = '';
        req.on('data', data => raw += data);
        req.on('end', () => {
          const body = JSON.parse(raw); posts.push(body);
          if (body.expected_revision !== revision) return reply(res, {error: '工具服务设置已由另一个应用修改，请刷新后重试。'}, 409);
          enabled = body.enabled; configured ||= !!body.api_key; revision++;
          setTimeout(() => reply(res, status()), 120);
        });
        return;
      }
      if (route === '/api/plugins' && req.method === 'POST') {
        let raw = '';
        req.on('data', data => raw += data);
        req.on('end', () => {
          const body = JSON.parse(raw); pluginPosts.push(body);
          if (body.id === 'selection_ai' && readable) selectionEnabled = body.enabled;
          else if (body.id === 'snip_ai' && snipReadable) snipEnabled = body.enabled;
          else if (body.id === 'composition') musicEnabled = body.enabled;
          else return reply(res, {error: 'Unexpected plugin mutation'}, 400);
          reply(res, plugins());
        });
        return;
      }
      if (req.method !== 'GET') return reply(res, {error: 'Unexpected mutation'}, 400);
      if (route === '/api/bootstrap') return reply(res, {
        providers: [{id: 'ordinary-fixture', label: '普通聊天来源', configured: true,
          model: 'ordinary-chat-model', models: []}], projects: [],
        default_provider: 'ordinary-fixture', default_model: 'ordinary-chat-model', default_mode: 'full'});
      if (route === '/api/plugins') {
        pluginGets++;
        return reply(res, plugins());
      }
      if (route === '/api/extensions') return reply(res, {plugins: []});
      if (route === '/api/bilibili-auth') return reply(res, {status: '未登录'});
      if (route === '/api/theme') return reply(res, {accent: '#005fb8'});
      if (route === '/api/ping') return reply(res, {ok: true});
      return reply(res, {});
    }
    // Every real static file the page loads (index.html grew shell/receipt scripts after this test).
    const base = path.resolve(app, 'static') + path.sep;
    const file = path.resolve(base, route === '/' ? 'index.html' : decodeURIComponent(route.slice(1)));
    if (!file.startsWith(base) || !fs.existsSync(file) || !fs.statSync(file).isFile()) { res.writeHead(404); return res.end(); }
    const types = {'.js': 'text/javascript', '.css': 'text/css', '.png': 'image/png', '.svg': 'image/svg+xml',
      '.json': 'application/json', '.woff2': 'font/woff2'};
    res.writeHead(200, {'Content-Type': types[path.extname(file)] || 'text/html; charset=utf-8'});
    res.end(fs.readFileSync(file));
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  origin = 'http://127.0.0.1:' + server.address().port;
  browser = await chromium.launch({executablePath: 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', headless: true});
  const page = await browser.newPage({viewport: {width: 1440, height: 960}});
  page.on('pageerror', error => evidence.errors.push(error.message));
  await page.route('**/*', route => {
    if (!route.request().url().startsWith(origin + '/')) {
      evidence.externalRequests.push(route.request().url()); return route.abort();
    }
    return route.continue();
  });
  await page.goto(origin + '/#token=' + token);
  await page.waitForFunction(() => document.getElementById('selectedModelName').textContent === 'ordinary-chat-model');
  assert(await env.available(page,'#openPlugins'));
  await env.menuClick(page,'#openPlugins');
  const dialog = page.locator('#pluginsDialog');
  const services = page.getByRole('tab', {name:'服务开关'});
  const tools = page.getByRole('tab', {name:'AI 工具库'});
  const connections = page.getByRole('tab', {name:'连接与扩展'});
  const selection = page.locator('#desktopServices > [data-plugin-id="selection_ai"]:first-child');
  const toggle = selection.getByRole('switch', {name: '启用划词 AI'});
  const snip = page.locator('#desktopServices > [data-plugin-id="snip_ai"]:nth-child(2)');
  const snipToggle = snip.getByRole('switch', {name: '启用截图 AI'});
  const badge = (row, text) => row.locator('.plugin-status').filter({hasText: new RegExp('^' + text + '$')}).waitFor({timeout: 5000});
  const music = page.locator('[data-plugin-id="composition"]');
  await badge(selection, '运行中');
  assert.equal(await toggle.isChecked(), true);
  assert.equal(await selection.locator('.plugin-detail,.plugin-modes').count(), 0);
  await badge(snip, '运行中');
  assert.equal(await snipToggle.isChecked(), true);
  assert.equal(await snip.locator('.plugin-detail,.plugin-modes').count(), 0);
  for (const phrase of ['Win+Shift+S', 'AI → 框选']) {
    assert((await snip.innerText()).includes(phrase));
  }
  assert.equal(await services.getAttribute('aria-selected'), 'true');
  assert.equal(await dialog.getByRole('tabpanel').count(),1);
  assert.equal(await dialog.getByRole('switch').count(),2);
  assert(await music.isHidden() && await page.locator('#toolServiceKey').isHidden());
  assert(!/完全访问|密钥|MCP/.test(await dialog.innerText()));
  assert.deepStrictEqual(connectionReads, []);
  await dialog.screenshot({path: path.join(output, 'services.png')});
  await page.setViewportSize({width:360,height:720});
  await page.evaluate(()=>{themeState.invert=true;paintTheme();});
  const fits = () => dialog.evaluate(d=>[d,d.querySelector('[role=tabpanel]:not([hidden])')].every(e=>e.scrollWidth<=e.clientWidth+1));
  assert(await fits());
  await dialog.screenshot({path: path.join(output, 'services-dark-narrow.png')});
  await services.press('ArrowRight');
  assert.equal(await tools.getAttribute('aria-selected'), 'true');
  assert(await music.isVisible() && await selection.isHidden());
  assert(await fits());
  await tools.press('Home');
  assert.equal(await services.getAttribute('aria-selected'),'true');
  assert.deepStrictEqual(connectionReads, []);
  await page.setViewportSize({width:1440,height:960});
  await page.evaluate(()=>{themeState.invert=false;paintTheme();});
  evidence.checks.push('默认只显示两项服务，工具和连接单独分页。键盘切换正常，暗色窄屏没有横向溢出。');
  await toggle.click();
  await badge(selection, '已关闭'); // The user may keep the conversation window open.
  await badge(snip, '运行中');
  assert.equal(await toggle.isChecked(), false);
  assert.equal(await selection.locator('.plugin-detail').count(), 0);
  running = false;
  await toggle.click();
  await badge(selection, '未启动');
  await badge(snip, '未启动');
  assert.equal(await toggle.isChecked(), true);
  assert.deepStrictEqual(pluginPosts, [{id:'selection_ai',enabled:false},{id:'selection_ai',enabled:true}]);
  evidence.checks.push('划词 AI 首行可关闭并重新开启，区分开关状态与进程是否正在运行。');

  running = true;
  readable = false;
  await page.locator('#refreshPlugins').click();
  await badge(selection, '暂不可用');
  assert(await toggle.isDisabled());
  assert((await selection.locator('.plugin-detail').innerText()).includes('刷新后重试'));
  await snipToggle.click();
  await badge(snip, '已关闭');
  assert.equal(await snipToggle.isChecked(), false);
  assert(await toggle.isDisabled());
  await snipToggle.click();
  await badge(snip, '运行中');
  assert.equal(await snipToggle.isChecked(), true);
  assert.deepStrictEqual(pluginPosts.slice(2), [{id:'snip_ai',enabled:false},{id:'snip_ai',enabled:true}]);
  evidence.checks.push('截图说明先选操作再框选。划词状态不可读时仍可独立停启截图。');
  await tools.click();
  assert(await selection.isHidden() && await snip.isHidden());
  assert.equal(await dialog.getByRole('switch').count(), 3);
  assert(await page.locator('#toolServiceKey').isHidden());
  await dialog.screenshot({path: path.join(output, 'tools.png')});
  await music.getByRole('switch').click();
  await badge(music, '已关闭');
  assert(await selection.locator('input').isDisabled());
  await music.getByRole('switch').click();
  await badge(music, '已启用');
  assert.deepStrictEqual(pluginPosts.slice(4), [{id:'composition',enabled:false},{id:'composition',enabled:true}]);
  await services.click();
  readable = true;
  snipReadable = false;
  await page.locator('#refreshPlugins').click();
  await badge(snip, '暂不可用');
  assert(await snipToggle.isDisabled());
  assert((await snip.locator('.plugin-detail').innerText()).includes('截图 AI 响应超时'));
  assert(await toggle.isEnabled());
  snipReadable = true;
  await page.locator('#refreshPlugins').click();
  await badge(selection, '运行中');
  await badge(snip, '运行中');
  assert(await snipToggle.isEnabled());
  assert(await toggle.isEnabled());
  assert.equal(await selection.locator('.plugin-detail').count(), 0);
  assert.equal(posts.length, 0);
  evidence.checks.push('状态读取失败时仅禁用划词开关，其余插件仍可切换。刷新后恢复，未改动联网服务。');
  await tools.click();
  const musicHelp = page.locator('[data-plugin-id="composition"] details');
  await musicHelp.locator('summary').click();
  assert(await musicHelp.getByText('复制示例请求').isVisible());
  assert((await musicHelp.innerText()).includes('fuuko-compose --help'));
  assert((await musicHelp.innerText()).includes('guide --topic craft'));
  const liveHelp = page.locator('[data-plugin-id="composition_live"] details');
  await liveHelp.locator('summary').click();
  const liveText = await liveHelp.innerText();
  assert(liveText.includes('TwelveTake - MIDI Bridge.lua'));
  assert(liveText.includes('fuuko-compose live inspect') && liveText.includes('live native'));
  evidence.checks.push('作曲入口提供写法示例，实时编辑入口列出 REAPER 动作名称、片段定位和原生工具查询。');
  assert.deepStrictEqual(connectionReads, []);
  await tools.press('End');
  assert.equal(await connections.getAttribute('aria-selected'),'true');
  assert(await selection.isHidden() && await music.isHidden());
  await page.waitForFunction(() => document.getElementById('toolServiceStatus').textContent.includes('请配置密钥'));
  assert(await page.locator('.tool-service-settings').isHidden());
  assert(await page.locator('#bilibiliLogin').isHidden());
  await page.locator('#webConnection > summary').click();
  assert(await page.locator('.tool-service-settings').isVisible());
  assert.equal(await page.locator('#toolServiceKey').getAttribute('type'), 'password');
  assert.equal(await page.locator('#toolServiceKey').inputValue(), '');
  assert.equal(await page.locator('#toolServiceEnabled').isChecked(), false);
  assert.equal(new Set(connectionReads).size,3);
  await dialog.screenshot({path: path.join(output, 'connections.png')});
  await page.setViewportSize({width:360,height:720});
  assert(await fits());
  await page.setViewportSize({width:1440,height:960});
  evidence.checks.push('连接与扩展仅在进入对应页签后加载，提供联网服务、B 站登录和 MCP 管理。');
  evidence.checks.push('工作插件入口及共享联网服务字段在普通聊天来源下可见；密钥输入为空且为 password');

  await page.locator('#toolServiceKey').fill(fixtureKey);
  await page.locator('#toolServiceEnabled').check();
  await page.locator('#saveToolService').click();
  assert.equal(await page.locator('#toolServiceKey').inputValue(), '');
  assert(await page.locator('#saveToolService').isDisabled());
  await page.waitForFunction(() => document.getElementById('toolServiceStatus').textContent === '可用（密钥已保存）');
  assert.equal(posts.length, 1);
  assert.deepEqual(posts[0], {id: 'deepseek', enabled: true, api_key: fixtureKey, expected_revision: 4});
  assert(pluginGets >= 2);
  assert(!await page.locator('body').innerText().then(text => text.includes(fixtureKey)));
  evidence.checks.push('保存只发送独立工具配置和 revision；立即清空密钥，完成后刷新服务及插件状态');

  await page.locator('#toolServiceEnabled').uncheck();
  await page.locator('#saveToolService').click();
  await page.waitForFunction(() => document.getElementById('toolServiceStatus').textContent === '已关闭（密钥已保存）');
  assert.equal(posts[1].api_key, ''); assert.equal(posts[1].expected_revision, 5);
  evidence.checks.push('空密钥保存开关变更，保留已有凭据；普通聊天来源保持不变');

  revision++; // Another app saved after this page last loaded.
  await page.locator('#toolServiceEnabled').check();
  await page.locator('#toolServiceKey').fill('SyntheticRejectedCredential');
  await page.locator('#saveToolService').click();
  await page.waitForFunction(() => document.getElementById('toolServiceStatus').textContent.includes('刷新后重试'));
  assert.equal(await page.locator('#toolServiceKey').inputValue(), '');
  assert.equal(enabled, false);
  await page.locator('#refreshPlugins').click();
  await page.waitForFunction(() => document.getElementById('toolServiceStatus').textContent === '已关闭（密钥已保存）');
  await page.locator('#toolServiceEnabled').check();
  await page.locator('#saveToolService').click();
  await page.waitForFunction(() => document.getElementById('toolServiceStatus').textContent === '可用（密钥已保存）');
  assert.equal(posts.at(-1).expected_revision, 7);
  evidence.checks.push('revision 冲突显示刷新提示，清空输入；刷新后可再次保存');

  failNextRead = true;
  await page.locator('#refreshPlugins').click();
  await page.waitForFunction(() => document.getElementById('toolServiceStatus').textContent === '合成状态读取失败');
  const postCount = posts.length;
  await page.locator('#saveToolService').click();
  assert.equal(posts.length, postCount);
  await page.locator('#refreshPlugins').click();
  await page.waitForFunction(() => document.getElementById('toolServiceStatus').textContent === '可用（密钥已保存）');
  assert.equal(await page.locator('#selectedModelName').textContent(), 'ordinary-chat-model');
  assert.deepEqual(evidence.errors, []); assert.deepEqual(evidence.externalRequests, []);
  await page.locator('.tool-service-settings').scrollIntoViewIfNeeded();
  await page.screenshot({path: path.join(output, 'tool-services-settings.png'), fullPage: true});
  await page.locator('#toolServiceKey').fill('UNSAVED_SYNTHETIC_KEY');
  await page.keyboard.press('Escape');
  await dialog.waitFor({state:'hidden'});
  await env.menuClick(page,'#openPlugins');
  await badge(selection, '运行中');
  assert.equal(await services.getAttribute('aria-selected'), 'true');
  assert.equal(await page.locator('#toolServiceKey').inputValue(), '');
  assert.equal(pluginPosts.length, 6);
  evidence.checks.push('关闭后清空尚未提交的密钥，重开回到服务页，未触发额外开关写入。');
  evidence.checks.push('状态读取失败时不发送无 revision 保存；恢复后仍可用；无页面异常与外网请求');
  evidence.passed = true;
})().catch(error => { evidence.errors.push(error.stack); process.exitCode = 1; })
.finally(async () => {
  if (browser) await browser.close();
  if (server) await new Promise(resolve => server.close(resolve));
  fs.writeFileSync(path.join(output, 'receipt.json'), JSON.stringify(evidence, null, 2));
  console.log(JSON.stringify(evidence));
});
