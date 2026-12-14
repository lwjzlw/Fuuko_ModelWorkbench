// Reading layer and reading preferences (字号 / 字体): sizes, measure, contrast floors and the theme save body.
// Synthetic API only; serves the real static files.
const fs = require('fs');
const path = require('path');
const http = require('http');
const assert = require('assert');
const env = require('./browser_env.cjs');
const {chromium} = env.loadPlaywright();
const root = path.resolve(__dirname, '..');
const output = env.outputDir('reading-prefs');

const provider = {id: 'fx', label: '合成模型', configured: true, protocol: 'chat_completions', model: 'm', models: [{id: 'm', capabilities: ['text']}]};
const reply = '## 结论\n\n' + '这是一段用于检查阅读排版的正文，包含中文和 English words，用来确认字号、行宽与对比度。'.repeat(4) +
  '\n\n### 细节\n\n- 列表项一\n- 列表项二\n\n运行 `node --check` 检查语法。\n\n```js\nconsole.log("ok");\n```\n\n| 列 | 值 |\n|---|---|\n| a | 1 |\n\n> 引用文字';
const chat = {id: 'c1', project_id: 'p1', title: '阅读', provider: 'fx', model: 'm', messages: [
  {id: 'u1', role: 'user', status: 'complete', content: '测试'},
  {id: 'a1', role: 'assistant', provider: 'fx', model: 'm', status: 'complete', content: reply}]};
let preference = {mode: 'mono', accent: '#1f1f1f', background: '#ffffff', invert: false, read_size: 'standard', read_font: 'system'};
const posts = [];
const evidence = {passed: false, output, checks: [], failures: [], pageErrors: []};
const send = (res, v) => {res.setHeader('Content-Type', 'application/json; charset=utf-8'); res.end(JSON.stringify(v));};
const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://x');
  if (url.pathname === '/api/theme' && req.method === 'POST') {
    let body = ''; req.on('data', c => body += c); req.on('end', () => {const value = JSON.parse(body || '{}'); posts.push(value); preference = {...preference, ...value}; send(res, {preference});});
    return;
  }
  if (url.pathname === '/api/theme') return send(res, {accent: '#365d99', light: true, preference});
  if (url.pathname === '/api/bootstrap') return send(res, {providers: [provider], projects: [{id: 'p1', name: 'P', path: 'D:/S'}], default_provider: 'fx', default_model: 'm', default_mode: 'full'});
  if (url.pathname === '/api/chat') return send(res, {chat});
  if (url.pathname.startsWith('/api/')) return send(res, url.pathname === '/api/chats' ? {chats: [chat], total: 1} : url.pathname === '/api/runs/active' ? {runs: []} : url.pathname === '/api/drafts' ? {drafts: []} : {});
  if (url.pathname === '/layout.css') {res.setHeader('Content-Type', 'text/css'); return res.end('');}
  const dir = path.join(root, 'static'), file = path.resolve(dir, url.pathname === '/' ? 'index.html' : url.pathname.slice(1));
  if (!file.startsWith(dir + path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {res.statusCode = 404; return res.end();}
  res.setHeader('Content-Type', ({'.html': 'text/html', '.js': 'application/javascript', '.css': 'text/css'})[path.extname(file)] || 'application/octet-stream');
  res.end(fs.readFileSync(file));
});
async function check(name, fn) {try {await fn(); evidence.checks.push(name);} catch (error) {evidence.failures.push({name, error: String(error.stack || error)});}}
const luminance = rgb => {const [r, g, b] = rgb.map(v => {v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;}); return 0.2126 * r + 0.7152 * g + 0.0722 * b;};
const channels = c => {const n = (c.match(/[\d.]+/g) || []).map(Number); return /^color\(srgb/.test(c) ? n.slice(0, 3).map(v => v * 255) : n.slice(0, 3);};
const ratio = (a, b) => {const [x, y] = [luminance(channels(a)), luminance(channels(b))].sort((m, n) => n - m); return (x + 0.05) / (y + 0.05);};

(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const browser = await chromium.launch({channel: 'msedge', headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
    page.on('pageerror', e => evidence.pageErrors.push(e.message));
    await page.goto('http://127.0.0.1:' + server.address().port + '/#token=x&chat=c1');
    await page.waitForFunction(() => typeof state !== 'undefined' && state.connected);
    await page.evaluate(() => loadChat('c1'));
    await page.waitForFunction(() => document.querySelector('.message.assistant .message-content h3'));
    const style = selector => page.locator(selector).first().evaluate(node => {const s = getComputedStyle(node); let bg = 'rgb(255, 255, 255)'; for (let n = node; n; n = n.parentElement) {const c = getComputedStyle(n).backgroundColor; if (!/rgba\(0, 0, 0, 0\)|transparent/.test(c)) {bg = c; break;}} return {size: parseFloat(s.fontSize), line: parseFloat(s.lineHeight), width: node.getBoundingClientRect().width, color: s.color, bg, family: s.fontFamily, opacity: s.opacity};});
    const P = '.message.assistant .message-content';
    await check('body and list items use the reading size, not the old 14px rule', async () => {
      const p = await style(P + ' > p'), li = await style(P + ' li');
      assert.equal(p.size, 16); assert.equal(li.size, 16); assert(Math.abs(p.line - 28.8) < 0.6, JSON.stringify(p));
    });
    await check('text flow keeps a ≈44-character measure while code may use the full column', async () => {
      const p = await style(P + ' > p'), code = await style(P + ' .code-block');
      assert(p.width <= 16 * 44 + 1, JSON.stringify(p)); assert(code.width >= p.width - 1);
    });
    await check('heading ladder is clearly above body text', async () => {
      const h3 = await style(P + ' h3'), h4 = await style(P + ' h4');
      assert(h3.size / 16 >= 1.18, String(h3.size)); assert(h4.size > 16, String(h4.size));
    });
    await check('code, inline code and reply actions meet contrast floors', async () => {
      const inline = await style(P + ' p code'), block = await style(P + ' .code-block code'), act = await style('.message-actions button');
      assert(ratio(inline.color, inline.bg) >= 7, 'inline ' + ratio(inline.color, inline.bg));
      assert(ratio(block.color, block.bg) >= 7, 'block ' + ratio(block.color, block.bg));
      assert(ratio(act.color, act.bg) >= 4.5, 'actions ' + ratio(act.color, act.bg));
      assert.equal(await page.locator('.message-actions').first().evaluate(n => getComputedStyle(n).opacity), '1');
    });
    await page.screenshot({path: path.join(output, 'reading-standard.png')});
    await check('palette dialog offers size and font choices reflecting the saved preference', async () => {
      await page.evaluate(() => openPalette());
      await page.locator('#paletteDialog').waitFor();
      assert.equal(await page.locator('[data-reading-size="standard"]').getAttribute('aria-checked'), 'true');
      assert.equal(await page.locator('[data-reading-font="system"]').getAttribute('aria-checked'), 'true');
    });
    await check('choosing 较大 + 思源黑体 applies live and saves read_size/read_font', async () => {
      await page.locator('[data-reading-size="large"]').click();
      await page.locator('[data-reading-font="noto"]').click();
      await page.waitForFunction(() => document.documentElement.dataset.readSize === 'large' && document.documentElement.dataset.readFont === 'noto');
      const p = await style(P + ' > p');
      assert.equal(p.size, 17); assert(/Noto Sans SC/.test(p.family), p.family);
      const last = posts.at(-1); assert.equal(last.read_size, 'large'); assert.equal(last.read_font, 'noto'); assert.equal(last.mode, 'mono');
    });
    await page.screenshot({path: path.join(output, 'reading-large-noto.png')});
    await check('a reload restores the saved reading preference', async () => {
      await page.reload();
      await page.waitForFunction(() => document.documentElement.dataset.readSize === 'large');
      assert.equal(await page.evaluate(() => document.documentElement.dataset.readFont), 'noto');
    });
    await check('narrow window steps the body size down', async () => {
      await page.setViewportSize({width: 390, height: 800});
      await page.evaluate(() => {themeState.readSize = 'standard'; paintTheme();});
      await page.evaluate(() => loadChat('c1'));
      await page.waitForFunction(() => document.querySelector('.message.assistant .message-content > p'));
      assert.equal((await style(P + ' > p')).size, 15.5);
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
    });
    await check('no runtime errors', async () => assert.deepEqual(evidence.pageErrors, []));
  } finally {
    await browser.close();
  }
  evidence.passed = evidence.failures.length === 0;
})().catch(e => evidence.failures.push({name: 'fixture', error: String(e.stack || e)})).finally(() => {
  server.close();
  fs.writeFileSync(path.join(output, 'receipt.json'), JSON.stringify(evidence, null, 2));
  console.log(JSON.stringify({passed: evidence.passed, checks: evidence.checks.length, failures: evidence.failures}, null, 2));
  process.exitCode = evidence.passed ? 0 : 1;
});
