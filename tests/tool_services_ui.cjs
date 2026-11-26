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
      if (req.method !== 'GET') return reply(res, {error: 'Unexpected mutation'}, 400);
      if (route === '/api/bootstrap') return reply(res, {
        providers: [{id: 'ordinary-fixture', label: '普通聊天来源', configured: true,
          model: 'ordinary-chat-model', models: []}], projects: [],
        default_provider: 'ordinary-fixture', default_model: 'ordinary-chat-model', default_mode: 'full'});
      if (route === '/api/plugins') {
        pluginGets++;
        return reply(res, {plugins: [{id: 'deepseek_web', name: 'DeepSeek 联网工具',
          available: enabled && configured, enabled: true, modes: ['full'],
          description: '合成插件状态', status: status().services[0].status},
          {id:'composition', name:'作曲谱面', available:true, enabled:true, modes:['read','full']},
          {id:'composition_live', name:'TwelveTake', available:true, enabled:true, modes:['full']}], notes: []});
      }
      if (route === '/api/extensions') return reply(res, {plugins: []});
      if (route === '/api/theme') return reply(res, {accent: '#005fb8'});
      if (route === '/api/ping') return reply(res, {ok: true});
      return reply(res, {});
    }
    const files = {'/': 'index.html', '/app.js': 'app.js', '/attachments.js': 'attachments.js',
      '/style.css': 'style.css', '/logo.png': 'logo.png'};
    if (!files[route]) { res.writeHead(404); return res.end(); }
    const mime = route.endsWith('.js') ? 'text/javascript' : route.endsWith('.css') ? 'text/css' : route.endsWith('.png') ? 'image/png' : 'text/html';
    res.writeHead(200, {'Content-Type': mime});
    res.end(fs.readFileSync(path.join(app, 'static', files[route])));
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
  await page.waitForFunction(() => document.getElementById('toolServiceStatus').textContent.includes('请配置密钥'));
  assert(await page.locator('.tool-service-settings').isVisible());
  assert.equal(await page.locator('#toolServiceKey').getAttribute('type'), 'password');
  assert.equal(await page.locator('#toolServiceKey').inputValue(), '');
  assert.equal(await page.locator('#toolServiceEnabled').isChecked(), false);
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
  evidence.checks.push('状态读取失败时不发送无 revision 保存；恢复后仍可用；无页面异常与外网请求');
  evidence.passed = true;
})().catch(error => { evidence.errors.push(error.stack); process.exitCode = 1; })
.finally(async () => {
  if (browser) await browser.close();
  if (server) await new Promise(resolve => server.close(resolve));
  fs.writeFileSync(path.join(output, 'receipt.json'), JSON.stringify(evidence, null, 2));
  console.log(JSON.stringify(evidence));
});
