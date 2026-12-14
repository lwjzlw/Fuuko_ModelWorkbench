// Real-browser regression for Windows paths emitted in final Markdown replies.
// Every HTTP response is synthetic or a repository static asset. Opening a file
// only records /api/open in this fixture and never launches a local program.
const fs = require('fs');
const path = require('path');
const http = require('http');
const assert = require('assert');
const env = require('./browser_env.cjs');
const {chromium} = env.loadPlaywright();

const root = path.resolve(__dirname, '..');
const output = env.outputDir('markdown-paths');
const project = {id: 'a'.repeat(32), name: '合成报告项目', path: 'D:/Synthetic'};
const provider = {
  id: 'fixture', label: '合成来源', configured: true,
  protocol: 'chat_completions', model: 'fixture-model',
  models: [{id: 'fixture-model', capabilities: ['text', 'tools']}],
};
const reportPath = '/D:/Synthetic/reports/meetings/Demo_Progress_20260101/main.pdf';
const sourcePath = '/D:/Synthetic/中文目录/组会资料 (核验)/main.tex:12';
const reply = [
  '已更新 **组会报告**，三方标为 A / B / C。',
  '',
  `- [报告 PDF](${reportPath})`,
  `- [可编辑源稿](<${sourcePath}>)`,
  '- [核验记录](D:/Synthetic/README.md)',
  '',
  '最后一段保留中文说明与 $N_L=10$。',
].join('\n');
let assistantStatus = 'complete';
const chat = () => ({
  id: 'b'.repeat(32), project_id: project.id, title: '末条回复路径渲染',
  provider: provider.id, model: provider.model,
  messages: [
    {id: 'user-1', role: 'user', content: '查看合成报告。', status: 'complete'},
    {
      id: 'assistant-1', role: 'assistant', provider: provider.id,
      model: provider.model, status: assistantStatus,
      content: assistantStatus === 'complete' ? reply : '',
    },
  ],
});
const evidence = {passed: false, checks: [], observations: [], failures: [], pageErrors: [], openRequests: [], externalRequests: []};
let browser;

function json(res, value) {
  res.setHeader('Content-Type', 'application/json; charset=utf-8');
  res.end(JSON.stringify(value));
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://fixture');
  res.setHeader('Cache-Control', 'no-store');
  if (url.pathname === '/api/open') {
    let body = '';
    for await (const chunk of req) body += chunk;
    evidence.openRequests.push(JSON.parse(body));
    return json(res, {ok: true, action: 'fixture-only'});
  }
  if (url.pathname === '/api/bootstrap') return json(res, {
    providers: [provider], projects: [project], default_provider: provider.id,
    default_model: provider.model, default_mode: 'full',
  });
  if (url.pathname === '/api/chat') return json(res, {chat: chat()});
  if (url.pathname === '/api/chats') return json(res, {chats: [chat()]});
  if (url.pathname === '/api/chats/recent') return json(res, {chats: [chat()], total: 1});
  if (url.pathname === '/api/runs/active') return json(res, {runs: []});
  if (url.pathname === '/api/drafts') return json(res, {drafts: []});
  if (url.pathname.startsWith('/api/')) return json(res, {});
  if (url.pathname === '/layout.css') {
    res.setHeader('Content-Type', 'text/css; charset=utf-8');
    return res.end('/* Synthetic fixture uses the default repository layout. */');
  }

  res.setHeader('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; object-src 'none'");
  if (url.pathname === '/phone/') {
    res.setHeader('Content-Type', 'text/html; charset=utf-8');
    return res.end('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="style.css"><link rel="stylesheet" href="markdown.css"><link rel="stylesheet" href="vendor/katex/katex.min.css"><script defer src="vendor/katex/katex.min.js"></script><script defer src="markdown.js"></script><main class="message-content" id="view"></main></html>');
  }
  const phone = url.pathname.startsWith('/phone/');
  const base = path.join(root, phone ? 'mobile_remote/web' : 'static');
  const relative = phone ? url.pathname.slice('/phone/'.length) : url.pathname === '/' ? 'index.html' : url.pathname.slice(1);
  const file = path.resolve(base, relative);
  if (!file.startsWith(base + path.sep) || !fs.existsSync(file) || !fs.statSync(file).isFile()) {
    res.statusCode = 404;
    return res.end();
  }
  const mime = {'.html': 'text/html', '.js': 'application/javascript', '.css': 'text/css', '.woff2': 'font/woff2', '.png': 'image/png'};
  res.setHeader('Content-Type', (mime[path.extname(file)] || 'application/octet-stream') + '; charset=utf-8');
  res.end(fs.readFileSync(file));
});

async function check(name, action) {
  try {
    await action();
    evidence.checks.push(name);
  } catch (error) {
    evidence.failures.push({name, error: String(error.stack || error)});
  }
}

async function observe(page, selector, name) {
  const result = await page.locator(selector).evaluate(node => ({
    text: node.textContent,
    references: [...node.querySelectorAll('.file-reference')].map(ref => ({label: ref.textContent, path: ref.title || ref.querySelector('[title]')?.title})),
    listItems: node.querySelectorAll('li').length,
    formulas: node.querySelectorAll('.katex').length,
  }));
  evidence.observations.push({name, ...result});
  assert.equal(result.references.length, 3, name + ' renders all three file references');
  assert.equal(result.listItems, 3, name + ' preserves the complete list');
  assert.equal(result.formulas, 1, name + ' preserves the formula');
  for (const label of ['报告 PDF', '可编辑源稿', '核验记录', '最后一段保留中文说明']) assert(result.text.includes(label), label);
  assert(!result.text.includes('[报告 PDF]('), name + ' hides raw Markdown');
  assert(!result.text.includes('[可编辑源稿]('), name + ' hides angle-bracket Markdown');
}

async function layout(page, name) {
  const result = await page.evaluate(() => ({viewport: innerWidth, scroll: document.documentElement.scrollWidth}));
  evidence.observations.push({name, ...result});
  assert(result.scroll <= result.viewport + 1, name + ' has no horizontal overflow');
}

async function main() {
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = 'http://127.0.0.1:' + server.address().port;
  browser = await chromium.launch({channel: 'msedge', headless: true});
  const context = await browser.newContext({viewport: {width: 1280, height: 920}});
  await context.route('**/*', route => {
    const requestUrl = new URL(route.request().url());
    if (requestUrl.origin === origin || requestUrl.protocol === 'data:') return route.continue();
    evidence.externalRequests.push(requestUrl.href);
    return route.abort();
  });
  context.on('page', page => page.on('pageerror', error => evidence.pageErrors.push(error.message)));
  const desktop = await context.newPage();
  desktop.setDefaultTimeout(10000);
  await desktop.goto(origin + '/#token=synthetic-fixture-token&chat=' + chat().id);
  await desktop.waitForFunction(id => typeof state !== 'undefined' && state.chat?.id === id, chat().id);
  const content = '#messageList .message.assistant .message-content';
  await check('desktop saved reply through loadChat', () => observe(desktop, content, 'desktop history'));
  await desktop.screenshot({path: path.join(output, 'desktop-history.png'), animations: 'disabled'});
  await check('desktop open and folder requests remain on fixture', async () => {
    const refs = desktop.locator(content + ' .file-reference');
    assert.equal(await refs.count(), 3);
    await refs.nth(0).hover();
    await Promise.all([
      desktop.waitForResponse(response => new URL(response.url()).pathname === '/api/open'),
      refs.nth(0).getByRole('button', {name: '打开文件（脚本/代码用编辑器打开）：报告 PDF', exact: true}).click(),
    ]);
    await refs.nth(1).hover();
    await Promise.all([
      desktop.waitForResponse(response => new URL(response.url()).pathname === '/api/open'),
      refs.nth(1).getByRole('button', {name: '打开所在文件夹：可编辑源稿', exact: true}).click(),
    ]);
    assert.deepEqual(evidence.openRequests.map(request => [request.project_id, request.path, request.action]), [
      [project.id, reportPath, 'open'], [project.id, sourcePath, 'folder'],
    ]);
  });
  assistantStatus = 'pending';
  await desktop.evaluate(id => loadChat(id), chat().id);
  assert.equal(await desktop.locator('.message-work').getAttribute('data-state'),'running');
  assistantStatus = 'complete';
  await desktop.evaluate(id => loadChat(id), chat().id);
  await check('desktop final reply after pending-to-complete refresh', () => observe(desktop, content, 'desktop completed'));
  await check('desktop 1280px layout', () => layout(desktop, 'desktop 1280'));
  await desktop.setViewportSize({width: 390, height: 844});
  await desktop.evaluate(() => closeSidebar());
  await desktop.waitForFunction(() => document.querySelector('#sidebar').getBoundingClientRect().right <= 1);
  await check('desktop 390px layout', () => layout(desktop, 'desktop 390'));
  await desktop.screenshot({path: path.join(output, 'desktop-narrow.png'), animations: 'disabled'});

  const phone = await context.newPage();
  await phone.setViewportSize({width: 390, height: 844});
  await phone.goto(origin + '/phone/');
  await phone.waitForFunction(() => Boolean(window.MWMarkdown));
  await phone.evaluate(text => MWMarkdown.render(document.querySelector('#view'), text), reply);
  await check('phone uses repository Markdown renderer', () => observe(phone, '#view', 'phone'));
  await check('phone file references have no open operations', async () => {
    assert.equal(await phone.locator('#view .file-reference button').count(), 0);
    assert.equal(await phone.locator('#view a[href^="file:"], #view a[href^="/D:"]').count(), 0);
  });
  await check('phone 390px layout', () => layout(phone, 'phone 390'));
  await phone.screenshot({path: path.join(output, 'phone-narrow.png'), fullPage: true, animations: 'disabled'});
  await phone.setViewportSize({width: 1280, height: 920});
  await check('phone 1280px layout', () => layout(phone, 'phone 1280'));
  assert.deepEqual(evidence.pageErrors, []);
  assert.deepEqual(evidence.externalRequests, []);
  evidence.passed = evidence.failures.length === 0;
}

main().catch(error => evidence.failures.push({name: 'fixture execution', error: String(error.stack || error)})).finally(async () => {
  if (browser) await browser.close();
  await new Promise(resolve => server.close(resolve));
  fs.writeFileSync(path.join(output, 'receipt.json'), JSON.stringify(evidence, null, 2));
  console.log(JSON.stringify(evidence, null, 2));
  process.exitCode = evidence.passed ? 0 : 1;
});
