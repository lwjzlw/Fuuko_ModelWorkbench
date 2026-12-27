// Offline check of the taskbar badge / Windows notification hooks in static/app.js (no browser needed).
const fs = require('fs'), path = require('path'), assert = require('assert');
const text = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.js'), 'utf8');
const source = text.split(/\r?\n/);
const start = source.findIndex(l => l.startsWith('const ATTENTION_TITLE='));
const end = source.findIndex(l => l.startsWith('async function openChatFromNotice('));
assert(start >= 0 && end > start, 'attention helpers not found');

function load(webview) {
  const state = {runs: new Map([['child', {subagent:true}]]), chat: {id: 'c1', title: '当前对话'}, projectChats: new Map([['p1', [{id: 'c2', title: '另一个对话'}]]])};
  const window = {chrome: webview ? {webview} : undefined};
  const body = source.slice(start, end).join('\n');
  return new Function('state', 'window', body + '\nreturn {attentionMessage, notifyAttention};')(state, window);
}

// Message shape sent to the desktop host.
let api = load(null);
const done = api.attentionMessage('complete', 'c1');
assert.deepStrictEqual(done, {type: 'attention', kind: 'complete', title: '模型工作台 · 回复已完成', body: '「当前对话」已有结果', chat_id: 'c1'});
const failed = api.attentionMessage('error', 'c2', 'HTTP 503：来源返回 HTTP 错误\n已自动重试 3 次仍失败');
assert.strictEqual(failed.title, '模型工作台 · 调用出现问题');
assert.strictEqual(failed.body, '「另一个对话」：HTTP 503：来源返回 HTTP 错误 已自动重试 3 次仍失败');
assert.strictEqual(api.attentionMessage('waiting', 'zz', '选哪个？').body, '「新对话」：选哪个？');
assert.strictEqual(api.attentionMessage('error', 'c1', 'x'.repeat(500)).body.length, '「当前对话」：'.length + 120);
assert.strictEqual(api.attentionMessage('cancelled', 'c1'), null, 'user-stopped runs must not notify');

// Plain browser (no WebView2 host): silently does nothing.
assert.strictEqual(api.notifyAttention('complete', 'c1'), false);

// Inside the desktop host: posts exactly one message per call.
const posted = [];
api = load({postMessage: m => posted.push(m), addEventListener() {}});
assert.strictEqual(api.notifyAttention('error', 'c1', '空响应'), true);
assert.strictEqual(posted.length, 1);
assert.strictEqual(posted[0].kind, 'error');
assert.strictEqual(api.notifyAttention('unknown', 'c1'), false);
assert.strictEqual(api.notifyAttention('complete', 'child'), false);
assert.strictEqual(posted.length, 1);

// Hooks are wired where runs finish, fail, lose the backend, or wait for the user.
assert(text.includes("if(data.status==='complete')notifyAttention('complete',run.chatId);else if(data.status==='error')notifyAttention('error'"), 'finish hook missing');
assert(text.includes("notifyAttention('error',run.chatId,'与后台的连接中断')"), 'lost-backend hook missing');
assert(text.includes("if(!run.waiting.submitted&&previous?.call_id!==run.waiting.call_id)notifyAttention('waiting'"), 'notify only for new, still unanswered questions');
console.log('attention helpers: ok');
