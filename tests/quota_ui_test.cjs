// Real application HTML/JS against a loopback-only simulated quota API.
const env = require('./browser_env.cjs');
const {chromium} = env.loadPlaywright();
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const http = require('http');
const app = path.resolve(__dirname, '..');
const output = env.outputDir('quota-ui');
const token = 'isolated-browser-fixture-token';
const evidence = {checks: [], errors: [], externalRequests: [], passed: false};
let browser, server, origin, posts = [];
let imageThreshold = 50, includeImage = false;
let cached = false, busyNext = false, collapsed = [], inflight = 0, maxInflight = 0;

function member(id, label) { return {id, label}; }
function account(ids, labels, host, adapter, result) {
  if(result){result.checked_at='2026-11-03T13:36:32+08:00';result.stale=true;result.cache_age_seconds=3600;}
  return {ids, probe_ids:ids.filter(id=>id!=='r-max-api'), members: ids.map((id, i) => member(id, labels[i])), host, adapter, result};
}
function micu(status) {
  if (status === 'unauthorized') return {id: 'claude', status, kind: null, balance: null, used: null,
    total: null, windows: [], extra: [], note: '', error: '密钥被拒绝（HTTP 403）：blocked', site: '米醋API'};
  return {id: 'claude', status: 'ok', kind: 'balance', site: '米醋API', scope: 'account',
    balance: {amount: 105.7223, unit: 'CNY'}, used: {amount: 594.2777, unit: 'CNY'},
    total: {amount: 700, unit: 'CNY'}, windows: [], extra: [], note: '人民币计价。', error: ''};
}
function payload(errorRound) {
  return {updated_at: '2026-11-03T13:36:32+08:00', accounts: [
    ...(includeImage ? [account(['laozhang_image_quota'], ['老张 API（生图）'], 'api.laozhang.ai', 'laozhang_image',
      {id: 'laozhang_image_quota', status: 'ok', kind: 'balance', scope: 'account',
        balance: {amount: 2, unit: 'USD'}, used: {amount: 7.5, unit: 'USD'}, remaining_images: 40,
        threshold_images: imageThreshold, low_balance: 40 < imageThreshold,
        extra: ['约还能生成 40 张', '近期 5 张，平均 $0.0500/张']})] : []),
    account(['claude', 'grok', 'gemini'], ['Micu · Claude', 'Micu · Grok', 'Micu · Gemini'],
      'www.micuapi.ai', 'relay', micu(errorRound ? 'unauthorized' : 'ok')),
    account(['r-max','r-max-api'], ['4Router · ClaudeMax','4Router · API'], '4router.net', 'relay',
      {id:'r-max',status:'ok',kind:'balance',balance:{amount:12,unit:'USD'},used:null,total:null,windows:[],extra:[],note:'独立账户甲',error:''}),
    account(['deepseek'], ['DeepSeek 官方'], 'api.deepseek.com', 'deepseek',
      {id: 'deepseek', status: 'ok', kind: 'balance', balance: {amount: 35.85, unit: 'CNY'}, used: null,
        total: null, windows: [], extra: ['其中 充值 ¥35.85'], note: '', error: ''}),
    account(['zq'], ['智桥 ZhiBridge'], 'www.zhiqiao.ai', 'relay',
      {id: 'zq', status: 'ok', kind: 'token_only', balance: null, used: {amount: 14.2453, unit: 'USD'},
        total: null, windows: [], extra: [], note: '仅开放令牌用量，余额看站点。', error: ''}),
    account(['openai'], ['GPT 官方'], 'api.openai.com', 'openai',
      {id: 'openai', status: 'ok', kind: 'balance', scope: 'account', balance: {amount: 13.75, unit: 'USD'},
        used: {amount: 4.25, unit: 'USD'}, total: {amount: 18, unit: 'USD'}, windows: [], extra: [],
        used_label: '已用', note: '', error: ''}),
    account(['openai_admin'], ['GPT 官方 Admin'], 'api.openai.com', 'openai',
      {id: 'openai_admin', status: 'ok', kind: 'spend', scope: 'account', balance: null,
        used: {amount: 0.8, unit: 'USD'}, total: null, windows: [],
        extra: [], used_label: '近 30 天已用',
        note: 'Admin 密钥只能看花费。',
        link: 'https://platform.openai.com/settings/organization/billing/overview',
        error: ''}),
    account(['openai_project'], ['OpenAI 官方'], 'api.openai.com', 'openai',
      {id: 'openai_project', status: 'unsupported', kind: 'web_only', scope: 'account', balance: null,
        used: null, total: null, windows: [], extra: [],
        note: '普通密钥不能查余额。', error: '',
        link: 'https://platform.openai.com/settings/organization/billing/overview',
        estimate: {balance: {amount: 87.5, unit: 'USD'}, used: {amount: 12.5, unit: 'USD'},
          total: {amount: 100, unit: 'USD'}, since: '2026-10-08T00:00:00+08:00',
          reset_at: '2026-11-08T00:00:00+08:00', requests: 42,
          note: '按官方标价估算，仅含本工作台请求；以官方账单为准。',
          unpriced: ['gpt-mystery（1 次）']}}),
    account(['r-sale'], ['4Router · ccMax-sale'], 'api.4router.net:443', 'relay',
      {id:'r-sale',status:'ok',kind:'balance',balance:{amount:34,unit:'USD'},used:null,total:null,windows:[],extra:[],note:'独立账户乙',error:''}),
    account(['r-bad'], ['4Router · 错误'], '4router.net', 'relay',
      {id:'r-bad',status:'error',kind:null,balance:null,used:null,total:null,windows:[],extra:[],note:'',error:'临时不可用'}),
    account(['kimi_code'], ['Kimi Code 订阅'], 'api.kimi.com', 'kimi_code',
      {id: 'kimi_code', status: 'ok', kind: 'windows', balance: null, used: null, total: null, extra: [],
        windows: [{group: '', name: '本月总量', remaining: 0.5438, reset_at: '2026-11-20T00:00:00Z'}],
        note: '同 Kimi CLI /usage。', error: ''}),
    account(['agy_cli'], ['Antigravity CLI (agy)'], '', 'agy',
      {id: 'agy_cli', status: 'ok', kind: 'windows', balance: null, used: null, total: null, extra: [],
        windows: [{group: 'Gemini 4 Argon', name: '每周', remaining: 0, reset_at: '2026-11-06T13:40:49Z'}],
        note: '', error: ''}),
  ]};
}
function emptyPayload() {
  const data = payload(false);
  data.accounts.forEach(item => { item.result = null; });
  data.updated_at = null;
  return data;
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
      if (route === '/api/quota') {
        if (req.method === 'GET') return reply(res, {...(cached ? payload(false) : emptyPayload()), collapsed});
        let raw = '';
        req.on('data', data => raw += data);
        req.on('end', () => {
          const body = JSON.parse(raw);
          if (body.action === 'laozhang_threshold') {
            imageThreshold = body.threshold_images;
            posts.push(body);
            return reply(res, {threshold_images: imageThreshold});
          }
          if (body.action === 'collapse') {
            collapsed = collapsed.filter(key => key !== body.key).concat(body.collapsed ? [body.key] : []);
            posts.push(body);
            return reply(res, {collapsed});
          }
          posts.push(body);
          inflight++; maxInflight = Math.max(maxInflight, inflight);
          // Delay to make the loading state observable; the second refresh rejects Micu.
          const response={...payload(posts.filter(p=>p.action==='refresh').length === 2),collapsed};if(busyNext){response.busy=true;busyNext=false;}
          setTimeout(() => { inflight--; reply(res, response); }, 350);
        });
        return;
      }
      if (req.method !== 'GET') return reply(res, {error: 'Unexpected mutation'}, 400);
      if (route === '/api/bootstrap') return reply(res, {
        laozhang_threshold_images: imageThreshold,
        providers: [{id: 'ordinary-fixture', label: '普通聊天来源', configured: true,
          model: 'ordinary-chat-model', models: []}], projects: [],
        default_provider: 'ordinary-fixture', default_model: 'ordinary-chat-model', default_mode: 'full'});
      if (route === '/api/plugins') return reply(res, {plugins: [], notes: []});
      if (route === '/api/extensions') return reply(res, {plugins: []});
      if (route === '/api/theme') return reply(res, {accent: '#005fb8'});
      if (route === '/api/ping') return reply(res, {ok: true});
      return reply(res, {});
    }
    const files = {'/': 'index.html', '/app.js': 'app.js', '/attachments.js': 'attachments.js',
      '/cli-receipts.js': 'cli-receipts.js', '/organization.js': 'organization.js',
      '/work_map.js': 'work_map.js', '/shell.js': 'shell.js', '/handoff.js': 'handoff.js',
      '/memory_lifecycle.js': 'memory_lifecycle.js', '/project_team.js': 'project_team.js',
      '/style.css': 'style.css', '/logo.png': 'logo.png'};
    if (/^\/[a-z_-]+\.css$/.test(route) && fs.existsSync(path.join(app, 'static', route.slice(1)))) {
      files[route] = route.slice(1);
    }
    if (!files[route]) { res.writeHead(404); return res.end(); }
    const mime = route.endsWith('.js') ? 'text/javascript' : route.endsWith('.css') ? 'text/css'
      : route.endsWith('.png') ? 'image/png' : 'text/html';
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

  assert(await env.available(page,'#openQuota'));
  await env.menuClick(page,'#openQuota');
  // 11 accounts → 7 groups: same-host wallets share a card, subscription windows stay separate.
  await page.waitForFunction(() => document.querySelectorAll('.quota-card').length === 7 && !quotaState.pending.size && !quotaState.loading);
  assert.equal(posts.length, 0, 'first open without cache must not probe upstream');
  assert((await page.locator('#quotaUpdated').innerText()).includes('尚未查询'));
  assert.equal(await page.locator('.quota-card [data-quota-refresh]').first().innerText(), '查询');
  await page.locator('#refreshQuota').click();
  await page.waitForFunction(() => document.querySelectorAll('.quota-main-value').length >= 7 && !quotaState.pending.size);
  // Only this explicit user action may query the sources; "全部刷新" names every expanded card's sources.
  assert.equal(posts.length, 1);
  const allIds = ['claude', 'grok', 'gemini', 'r-max', 'deepseek', 'zq', 'openai', 'openai_admin', 'openai_project',
    'r-sale', 'r-bad', 'kimi_code', 'agy_cli'];
  assert.equal(posts[0].action, 'refresh');
  assert.deepEqual([...posts[0].ids].sort(), [...allIds].sort());
  assert.equal(await page.locator('.quota-card').count(), 7, 'one card per site/subscription');
  assert.deepEqual(await page.locator('.quota-section-title').allInnerTexts(), ['订阅窗口', '余额与用量']);
  const router = page.locator('.quota-card').filter({has: page.locator('.quota-card-title strong', {hasText: /^4Router$/})});
  assert.equal(await router.count(), 1); assert.equal(await router.locator('.quota-reading').count(), 3);
  const routerText = await router.innerText();
  assert(routerText.includes('$12.00') && routerText.includes('$34.00') && routerText.includes('临时不可用'), routerText);
  assert(!routerText.includes('$46.00'), 'distinct accounts must never be summed');
  assert(!routerText.includes('读数一致'), 'different wallets are not merged');
  assert.match(await page.locator('#quotaStatus').innerText(), /刷新完成：.*项失败/);
  let text = await page.locator('#quotaList').innerText();
  assert(text.includes('¥105.72'), text);
  assert(text.includes('Claude、Grok、Gemini'), text);
  assert(text.includes('累计已用 ¥594.28') && !text.includes('共 ¥700.00'), text);
  assert(text.includes('¥35.85'), text);
  assert(text.includes('该令牌已用') && text.includes('$14.25'), text);
  assert(text.includes('$13.75') && text.includes('累计已用 $4.25') && !text.includes('剩 76%'), 'prepaid wallets show no percentage: ' + text);
  assert(text.includes('近 30 天已用') && text.includes('$0.80'), text);
  assert(!text.includes('该令牌已用 $0.80'), 'spend-only OpenAI reading must not reuse the token label');
  assert(text.includes('余额仅网页可见'), text);
  assert.equal(await page.locator('.quota-card-title strong', {hasText: /^OpenAI$/}).count(), 1, 'host-only groups get a readable site name');
  const billing = page.locator('.quota-card a.web-link');
  assert.equal(await billing.count(), 2);
  for (let i = 0; i < 2; i++) {
    assert.equal(await billing.nth(i).getAttribute('href'), 'https://platform.openai.com/settings/organization/billing/overview');
    assert.equal(await billing.nth(i).getAttribute('rel'), 'noopener noreferrer');
  }
  assert(text.includes('剩 54%'), text);
  assert(text.includes('本机估算') && text.includes('≈$87.50'), text);
  assert(text.includes('本期已用 $12.50 / 每月 $100.00') && text.includes('按官方标价估算') && !text.includes('记录 42 次请求'), text);
  assert(!text.includes('普通密钥不能查余额'), 'the estimate card says web-only once via the badge');
  assert(text.includes('人民币计价'), 'relay unit note is short');
  assert(text.includes('剩 88%') && text.includes('gpt-mystery（1 次）'), text);
  assert(text.includes('剩 0%'), text);
  assert.equal(await page.locator('.quota-window[data-level="low"]').count(), 1);
  assert(!text.includes('令牌额度') && !text.includes('不限额'), 'no per-token clutter');
  assert(!text.includes('sk-'), 'no key material in the panel');
  assert((await page.locator('#quotaUpdated').innerText()).includes('最近查询'));
  assert(text.includes(' 查询') && await page.locator('.quota-card .quota-stale').count() > 0, 'stale rows keep a small tag; the advice is given once');
  assert(!text.includes('旧缓存，建议刷新'), 'no per-row repetition of the refresh advice');
  const attention = await page.locator('#quotaAttention').innerText();
  for (const expected of ['需要留意', '4Router · 错误 查询失败', 'Antigravity CLI (agy) 每周 剩 0%', '组账户的缓存已过期']) assert(attention.includes(expected), attention);
  assert(!attention.includes('余额剩'), 'prepaid balances are not flagged by percentage');
  assert(attention.indexOf('查询失败') < attention.indexOf('剩 0%') && attention.indexOf('剩 0%') < attention.indexOf('缓存已过期'), 'most severe first');
  await page.locator('.quota-chip', {hasText: 'Antigravity'}).click();
  assert.equal(await page.locator('.quota-card.quota-flash .quota-card-title strong').innerText(), 'Antigravity CLI (agy)');
  assert.equal(await page.evaluate(() => mwQuota.format.money({amount: null, unit: 'USD'})), '—');
  assert.equal(await page.evaluate(() => quotaWindowRows([{name: '未知窗口', ratio: null}]).textContent), '未知窗口未知');
  assert.equal(await page.evaluate(() => mwQuota.build({accounts: [{ids: ['w'], members: [{id: 'w', label: 'W'}], adapter: 'agy', result: {status: 'ok', kind: 'windows', windows: [{name: 'x', remaining: null}]}}]}).groups[0].readings[0].ratio), null);
  evidence.checks.push('首次打开只读缓存，显式刷新；同站点合并为一卡、不同钱包分行不相加；需要留意按严重度排序并可定位；未知数值不冒充零');

  await page.locator('#refreshQuota').click();
  assert.equal(await page.locator('#refreshQuotaLabel').innerText(), '刷新中…');
  assert(await page.locator('#refreshQuota').isDisabled());
  assert((await page.locator('#quotaStatus').innerText()).includes('正在并行刷新 7 组账户'));
  assert.equal(await router.locator('[data-quota-refresh]').innerText(), '刷新中…');
  await page.waitForFunction(() => [...document.querySelectorAll('.quota-card[data-level="error"] .quota-card-title strong')].some(n => n.textContent === '米醋API') && !quotaState.pending.size);
  assert.match(await page.locator('#quotaStatus').innerText(), /刷新完成：.*项失败/);
  assert.equal(posts.length, 2);
  text = await page.locator('#quotaList').innerText();
  assert(text.includes('验证失败') && text.includes('密钥被拒绝'), text);
  assert(!text.includes('¥105.72'), 'failed account must not show the previous figure');
  assert((await page.locator('#quotaAttention').innerText()).includes('米醋API 需要重新登录或验证'));
  evidence.checks.push('全部刷新再次请求，失败账户显示原因而不是旧数值');

  const micu = page.locator('.quota-card').filter({has: page.locator('.quota-card-title strong', {hasText: /^米醋API$/})});
  await micu.locator('[data-quota-refresh]').click();
  assert((await page.locator('#quotaStatus').innerText()).includes('正在刷新选中的来源'));
  await page.waitForFunction(() => !quotaState.pending.size);
  assert.deepEqual(posts.at(-1), {action: 'refresh', ids: ['claude', 'grok', 'gemini']});
  assert.match(await page.locator('#quotaStatus').innerText(), /1 项成功/);
  // Two cards refresh at the same time: the slow one no longer locks the other cards' buttons.
  const deepseek = page.locator('.quota-card').filter({has: page.locator('.quota-card-title strong', {hasText: /^DeepSeek 官方$/})});
  await router.locator('[data-quota-refresh]').click(); assert.equal(await router.locator('[data-quota-refresh]').innerText(), '刷新中…');
  assert.equal(await page.locator('.quota-card button:disabled').count(), 1, 'only the refreshing card is busy');
  assert.equal(await deepseek.locator('[data-quota-refresh]').isDisabled(), false);
  await deepseek.locator('[data-quota-refresh]').click();
  assert.equal(await page.locator('.quota-card button:disabled').count(), 2);
  await page.waitForFunction(() => !quotaState.pending.size);
  assert(maxInflight >= 2, 'two refreshes were in flight together: ' + maxInflight);
  assert.deepEqual(posts.slice(-2).map(p => p.ids), [['r-max', 'r-sale', 'r-bad'], ['deepseek']]);
  assert.equal(await page.locator('.quota-card button:disabled').count(), 0);
  evidence.checks.push('单卡与整组刷新显示进度、返回结果并携带该组全部来源；两张卡可同时刷新、互不锁按钮');
  busyNext = true; await deepseek.locator('[data-quota-refresh]').click(); await page.waitForFunction(() => !quotaState.pending.size);
  assert.match(await page.locator('#quotaStatus').innerText(), /另一次刷新/);
  evidence.checks.push('来源正被另一次刷新查询时如实说明');

  // Folding: the card shrinks to one row, its errors leave the attention strip, and "全部刷新" skips it.
  await micu.locator('[data-quota-fold]').click();
  await page.waitForFunction(() => !quotaState.folding && document.querySelector('.quota-card.is-collapsed'));
  assert.deepEqual(posts.at(-1), {action: 'collapse', key: 'host|micuapi.ai', collapsed: true});
  assert.equal(await micu.locator('.quota-reading').count(), 0);
  assert((await micu.innerText()).includes('已收起'));
  assert(!(await micu.innerText()).includes('密钥被拒绝'), 'a folded card shows no error');
  assert(!(await page.locator('#quotaAttention').innerText()).includes('米醋API'), 'folded cards leave the attention strip');
  assert((await page.locator('#quotaUpdated').innerText()).includes('1 组已收起'));
  const lastSection = page.locator('.quota-section').last().locator('.quota-card').last();
  assert.equal(await lastSection.getAttribute('data-key'), 'host|micuapi.ai', 'folded cards move to the end of their section');
  await micu.scrollIntoViewIfNeeded();
  await page.screenshot({path: path.join(output, 'quota-dialog-folded.png'), fullPage: true});
  await page.locator('#refreshQuota').click(); await page.waitForFunction(() => !quotaState.pending.size);
  const skipped = posts.at(-1);
  assert.equal(skipped.action, 'refresh');
  assert(!skipped.ids.includes('claude') && skipped.ids.includes('deepseek'), JSON.stringify(skipped));
  assert((await page.locator('#quotaStatus').innerText()).includes('已跳过 1 组收起的卡片'));
  await micu.locator('[data-quota-fold]').click();
  await page.waitForFunction(() => !quotaState.folding && !document.querySelector('.quota-card.is-collapsed'));
  assert.deepEqual(posts.at(-1), {action: 'collapse', key: 'host|micuapi.ai', collapsed: false});
  assert.equal(await micu.locator('.quota-reading').count(), 1);
  evidence.checks.push('收起的卡片单行显示、不报错、不进需要留意、不随全部刷新查询；展开后恢复');

  await page.locator('[data-close-dialog="quotaDialog"]').click();
  const before = posts.length;
  cached = true;
  await env.menuClick(page,'#openQuota');
  await page.waitForFunction(() => document.querySelectorAll('.quota-card').length === 7);
  await page.waitForTimeout(150);
  assert.equal(posts.length, before, 'reopening with a cache does not probe upstream');
  assert.equal(await page.locator('#quotaStatus').innerText(), '打开显示上次结果，刷新才查询。');
  evidence.checks.push('已有缓存时重开面板不联网');
  await page.locator('[data-close-dialog="quotaDialog"]').click();
  includeImage = true;
  await env.menuClick(page,'#openQuota');
  const imageCard = page.locator('.quota-card[data-key="account|laozhang_image_quota"]');
  await imageCard.waitFor();
  assert.equal(posts.length, before);
  assert.equal(await imageCard.getAttribute('data-level'), 'low');
  const imageText = await imageCard.innerText();
  for (const label of ['账户余额', '$2.00', '累计已用 $7.50', '约还能生成 40 张', '平均 $0.0500/张', '低于 50 张'])
    assert(imageText.includes(label), imageText);
  assert((await page.locator('#quotaAttention').innerText()).includes('老张 API（生图） 约还能生成 40 张'));
  await imageCard.scrollIntoViewIfNeeded();
  await imageCard.screenshot({path: path.join(output, 'image-alert.png')});
  await page.locator('[data-close-dialog="quotaDialog"]').click();
  await page.locator('#configure').evaluate(b => b.click());
  await page.locator('#laozhangAlerts > summary').click();
  const input = page.locator('#laozhangThreshold');
  const save = page.locator('#laozhangAlerts button');
  assert.equal(await input.inputValue(), '50');
  await input.fill('0'); await save.click();
  assert.equal(posts.length, before);
  await input.fill('40'); await save.click();
  await page.locator('#laozhangAlerts [role=status]', {hasText:'已保存'}).waitFor();
  assert.deepEqual(posts.at(-1), {action:'laozhang_threshold',threshold_images:40});
  await page.locator('#laozhangAlerts').screenshot({path: path.join(output, 'image-settings.png')});
  await page.keyboard.press('Escape');
  await env.menuClick(page,'#openQuota');
  await page.waitForFunction(() => !quotaState.loading && document.querySelector('.quota-card[data-key="account|laozhang_image_quota"]')?.dataset.level === 'unknown');
  assert(!(await page.locator('#quotaAttention').innerText()).includes('老张'));
  assert.equal(posts.length, before + 1, 'changing preferences does not probe');
  await imageCard.locator('[data-quota-refresh]').click(); await page.waitForFunction(() => !quotaState.pending.size);
  assert.deepEqual(posts.at(-1), {action: 'refresh', ids: ['laozhang_image_quota']});
  evidence.checks.push('老张余额、已用、张数与红色提醒，设置校验和修改阈值，单独刷新');
  await page.route('**/api/quota', route => route.fulfill({status: 503, contentType: 'application/json', body: JSON.stringify({error: '模拟网络异常'})}));
  await page.locator('#refreshQuota').click(); await page.waitForFunction(() => !quotaState.pending.size);
  assert.match(await page.locator('#quotaStatus').innerText(), /刷新未完成：模拟网络异常/);
  assert((await router.innerText()).includes('$12.00'), 'network errors preserve existing figures');
  assert.equal(await page.locator('#refreshQuota').isDisabled(), false);
  evidence.checks.push('接口失败后显示失败原因并保留旧数据');

  assert.deepEqual(evidence.errors, []);
  assert.deepEqual(evidence.externalRequests, []);
  await page.screenshot({path: path.join(output, 'quota-dialog.png'), fullPage: true});
  await page.setViewportSize({width:390,height:844});
  assert(await page.locator('#quotaDialog').evaluate(el=>el.scrollWidth<=el.clientWidth+1),'narrow dialog should not overflow horizontally');
  await page.screenshot({path: path.join(output, 'quota-dialog-mobile.png'), fullPage: true});
  evidence.checks.push('窄屏无横向溢出；无页面异常，无外网请求');
  evidence.passed = true;
})().catch(error => { evidence.errors.push(error.stack); process.exitCode = 1; })
  .finally(async () => {
    if (browser) await browser.close();
    if (server) await new Promise(resolve => server.close(resolve));
    fs.writeFileSync(path.join(output, 'receipt.json'), JSON.stringify(evidence, null, 2));
    console.log(JSON.stringify(evidence));
  });
