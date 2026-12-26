/* Shared quota view model: desktop and phone carry the same code; grouping rules stay conservative. */
const fs = require('fs'), path = require('path'), assert = require('assert');
const root = path.resolve(__dirname, '..');
const extract = file => {
  const text = fs.readFileSync(path.join(root, file), 'utf8').replace(/\r\n?/g, '\n');
  const a = text.indexOf('// QUOTA_MODEL_START'), b = text.indexOf('// QUOTA_MODEL_END');
  assert(a >= 0 && b > a, file + ' must contain the quota model block');
  return text.slice(a, b);
};
const desktop = extract('static/app.js'), phone = extract('mobile_remote/web/app.js');
assert.equal(phone, desktop, 'phone and desktop quota models must be identical');
const mwQuota = new Function(desktop + '\nreturn mwQuota;')();
const checks = ['desktop and phone share the identical model block'];

const now = '2026-11-16T12:00:00+08:00';
const wallet = (id, label, host, balance, extra = {}) => ({ids: [id], probe_ids: [id], host, adapter: 'relay', members: [{id, label}],
  result: {id, status: 'ok', kind: 'balance', scope: 'account', balance: {amount: balance, unit: 'CNY'}, used: {amount: 100, unit: 'CNY'}, total: {amount: 100 + balance, unit: 'CNY'}, checked_at: now, ...extra}});

// Identical account-scope readings at one site merge into one reading; CLI aliases fold away.
let model = mwQuota.build({accounts: [
  {...wallet('a', 'Micu · Claude', 'www.micuapi.ai', 18.19), ids: ['a', 'a-cli'], members: [{id: 'a', label: 'Micu · Claude'}, {id: 'a-cli', label: 'Micu · Claude · DSH', alias: true, owner_id: 'a'}]},
  wallet('b', 'Micu · Grok', 'micuapi.ai', 18.19, {site: '米醋API'}),
  wallet('c', 'Micu · Gemini', 'www.micuapi.ai:443', 18.19, {checked_at: '2026-11-16T12:05:00+08:00'}),
]});
assert.equal(model.groups.length, 1); const micu = model.groups[0]; // site name from any reading beats the label prefix
assert.equal(micu.title, '米醋API'); assert.deepEqual(micu.names, ['Claude', 'Grok', 'Gemini']);
assert.equal(micu.readings.length, 1); assert.equal(micu.readings[0].accounts.length, 3);
assert.deepEqual(micu.probeIds, ['a', 'b', 'c']); assert.deepEqual(micu.aliases, ['Micu · Claude · DSH']);
assert.equal(micu.checkedAt, '2026-11-16T12:05:00+08:00', 'latest check time wins');
assert.equal(micu.readings[0].ratio, null, 'prepaid wallets carry no percentage'); assert.equal(micu.level, 'unknown'); assert.deepEqual(model.attention, []);
checks.push('identical account-scope balances at one site merge; aliases fold; probe ids union');

// One wallet shared by two group keys: the wallet has no account used/total, so
// identical balances still merge into one row instead of two token rows.
model = mwQuota.build({accounts: [
  wallet('s1', 'Sub2API · ChatGPT-Pro', 'mdkj.lol', 90.792, {used: null, total: null}),
  wallet('s2', 'Sub2API · Claude-Kiro', 'mdkj.lol', 90.792, {used: null, total: null}),
]});
assert.equal(model.groups.length, 1);
assert.equal(model.groups[0].title, 'Sub2API');
assert.equal(model.groups[0].readings.length, 1);
assert.equal(model.groups[0].readings[0].accounts.length, 2);
assert.deepEqual(model.groups[0].readings[0].names, ['ChatGPT-Pro', 'Claude-Kiro']);
checks.push('one wallet shared by two keys merges on the identical account balance');

// Different wallets, token-scope figures and estimates are never merged or summed.
model = mwQuota.build({accounts: [
  wallet('x', '4Router · Max', '4router.net', 12), wallet('y', '4Router · Sale', 'api.4router.net', 34),
  wallet('t1', 'T · one', 'relay.test', 5, {scope: 'token'}), wallet('t2', 'T · two', 'relay.test', 5, {scope: 'token'}),
]});
assert.deepEqual(model.groups.map(g => [g.title, g.readings.length]), [['4Router', 2], ['T', 2]]);
checks.push('different balances and token-scope readings stay separate rows (never summed)');

// Windows: per-account groups, worst window drives level; one shared group label is dropped.
model = mwQuota.build({accounts: [
  {ids: ['k'], members: [{id: 'k', label: 'Kimi Code 订阅'}], host: 'api.kimi.com', adapter: 'kimi_code', result: {status: 'ok', kind: 'windows', checked_at: now, windows: [{group: 'codex', name: '5 小时', remaining: 1}, {group: 'codex', name: '本月', remaining: 0.08, reset_at: '2026-11-20T00:00:00Z'}]}},
  {ids: ['g'], members: [{id: 'g', label: 'agy'}], host: '', adapter: 'agy', result: {status: 'unauthorized', error: '本机 agy 尚未登录', checked_at: now}},
  {ids: ['u'], members: [{id: 'u', label: 'U'}], host: 'u.test', adapter: 'relay', result: {status: 'ok', kind: 'windows', windows: [{name: '未知', remaining: null}]}},
  {ids: ['n'], members: [{id: 'n', label: 'N'}], host: 'n.test', adapter: 'relay', result: null},
]});
const kimi = model.groups[0];
assert.equal(kimi.section, 'windows'); assert.equal(kimi.level, 'low'); assert.equal(kimi.readings[0].windows[0].group, '');
assert.equal(model.groups[1].section, 'windows', 'failed subscription stays in the windows section');
assert.equal(model.groups[2].readings[0].ratio, null, 'unknown windows are not zero');
assert.equal(model.groups[3].readings[0].state, 'idle');
assert.deepEqual(model.attention.map(a => a.level), ['error', 'low']);
assert.equal(model.attention[1].text, 'Kimi Code 订阅 本月 剩 8%');
assert.deepEqual(model.counts, {groups: 4, readings: 4, ok: 2, failed: 1, unsupported: 0, idle: 1, stale: 0});
checks.push('windows grouped per account; worst window drives attention; failures/unknown/idle never shown as numbers');

// Never merge the image tool into a chat relay at the same host. Alert in images, not percent.
const image = {...wallet('img', '老张 API（生图）', 'api.laozhang.ai', 2, {remaining_images: 40, low_balance: true}),
  adapter: 'laozhang_image'};
const chat = wallet('chat', '同站聊天', 'api.laozhang.ai', 2);
model = mwQuota.build({accounts: [image, chat]});
assert.equal(model.groups.length, 2);
assert.deepEqual(model.groups.map(g => g.level), ['low', 'unknown']);
assert.equal(model.attention[0].text, '老张 API（生图） 约还能生成 40 张');
image.result.remaining_images = 0;
assert.match(mwQuota.build({accounts: [image]}).attention[0].text, /生成 0 张/);
image.result.remaining_images = null;
assert.match(mwQuota.build({accounts: [image]}).attention[0].text, /账户余额不足/);
image.result.low_balance = null;
assert.deepEqual(mwQuota.build({accounts: [image]}).attention, []);
image.result = {status: 'unauthorized', error: '请检查 profile:read 权限。'};
assert.equal(mwQuota.build({accounts: [image]}).groups[0].level, 'error');
checks.push('image wallet is separate, thresholds use estimated images, unknown numbers stay unknown');

// Stale caches collapse into one reminder.
model = mwQuota.build({accounts: [wallet('s1', 'S1', 'one.test', 50, {stale: true}), wallet('s2', 'S2', 'two.test', 60, {stale: true})]});
assert.deepEqual(model.attention.map(a => a.text), ['2 组账户的缓存已过期，建议全部刷新']);
checks.push('multiple stale caches produce one attention item');

const f = mwQuota.format, base = new Date('2026-11-16T12:00:00+08:00').getTime();
assert.equal(f.money({amount: 1022, unit: 'CNY'}), '¥1,022.00'); assert.equal(f.money({amount: 3, unit: 'XYZ'}), '3.00 XYZ');
assert.equal(f.money({amount: null, unit: 'USD'}), '—'); assert.equal(f.money(null), '—');
assert.equal(f.until('2026-11-16T12:30:00+08:00', base), '30 分钟后重置');
assert.equal(f.until('2026-11-16T15:00:00+08:00', base), '3 小时后重置');
assert.equal(f.until('2026-11-20T12:00:00+08:00', base), '4 天后重置');
assert.equal(f.until('2026-11-16T11:00:00+08:00', base), '已过重置时间');
assert.equal(f.when('2026-11-16T09:05:00+08:00', base).length, 5);
assert(f.when(new Date(base - 86400000).toISOString(), base).startsWith('昨天 '));
checks.push('money/reset/time formatting');
console.log(JSON.stringify({passed: true, checks}, null, 1));
