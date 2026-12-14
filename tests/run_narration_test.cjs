// Offline check of live status wording and progress notes in static/app.js (no browser needed).
const fs = require('fs'), path = require('path'), assert = require('assert');
const source = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.js'), 'utf8').split(/\r?\n/);
require('../static/cli-receipts.js');
const {toolStatusText,runNotes} = globalThis.MWReceipts;
const start=source.findIndex(l => l.startsWith('function interactionNote('));
const end=source.findIndex(l => l.startsWith('// Public process text'));
assert(start>=0 && end>start);
const stub = `
function el(tag,cls,text){const n={tag,cls,text,children:[],attrs:{},append(...c){this.children.push(...c);},setAttribute(k,v){this.attrs[k]=v;},
  get childElementCount(){return this.children.length;},replaceChildren(...c){this.children=c;},querySelector(){return null;}};return n;}
`;
const h = new Function('toolStatusText','runNotes',stub + source.slice(start, end).join('\n') + '\nreturn {toolStatusText,renderProgress,el};')(toolStatusText,runNotes);

const run = {statusText: '进度：已读完代码'};
assert.strictEqual(h.toolStatusText({name: 'read_file', status: 'running', arguments: {path: 'D:\\a\\b.py'}}, run), '正在读取文件：D:\\a\\b.py…');
assert.strictEqual(h.toolStatusText({name: 'run_command', status: 'running', arguments: {script: 'powercfg /requests', elevated: true}}, run),
  '正在申请管理员权限：请在弹出的「用户帐户控制」窗口中点「是」');
assert.strictEqual(h.toolStatusText({name: 'run_command', status: 'error', arguments: {script: 'x', elevated: true},
  result: {ok: false, error: {code: 'uac_declined'}}}, run), 'UAC 未同意，管理员命令没有执行');
assert.strictEqual(h.toolStatusText({name: 'edit_file', status: 'complete', arguments: '{"path":"a"}'}, run), '修改文件完成，继续处理…');
// A progress note stays on the status line after its own tool event completes.
assert.strictEqual(h.toolStatusText({name: 'report_progress', status: 'complete', arguments: {summary: 's'}}, run), run.statusText);
assert.strictEqual(h.toolStatusText({name: 'ask_user', status: 'waiting'}, run), '模型在等你回答，可在下方输入后点「回答」');
assert.strictEqual(h.toolStatusText({name: 'some_plugin_tool', status: 'running', arguments: {}}, run), '正在some_plugin_tool…');

// Progress notes: rendered in order, the last one marked latest, failed calls skipped.
const inserted = [];
const node = {querySelector: () => null, insertBefore(child) { inserted.push(child); }};
h.renderProgress(node, [
  {name: 'report_progress', status: 'complete', arguments: {summary: '读完代码', percent: 30, next: '改前端'}},
  {name: 'read_file', status: 'complete', arguments: {path: 'x'}},
  {name: 'report_progress', status: 'error', arguments: {summary: '无效'}},
  {name: 'report_progress', status: 'complete', arguments: '{"summary":"前端改完"}'},
]);
assert.strictEqual(inserted.length, 1);
const notes = inserted[0].children;
assert.strictEqual(notes.length, 2);
assert.strictEqual(notes[0].children[0].text, '读完代码');
assert.strictEqual(notes[0].children[0].children[0].text, ' · 30%');
assert.strictEqual(notes[0].children[1].text, '下一步：改前端');
assert.strictEqual(notes[1].cls, 'progress-note latest');
assert.strictEqual(inserted[0].attrs['aria-live'], 'polite');

// Questions, answers and follow-ups appear inline in call order; waiting questions stay in the ask card.
const shown = [];
const node2 = {querySelector: () => null, insertBefore(child) { shown.push(child); }};
h.renderProgress(node2, [
  {name: 'report_progress', status: 'complete', arguments: {summary: '装好了'}},
  {name: 'ask_user', status: 'complete', arguments: {question: '选哪个？', options: ['A']}, result: {ok: true, result: {answer: '选 A', from: 'user'}}},
  {name: 'user_followup', status: 'complete', arguments: {text: '顺便改个 UI'}},
  {name: 'ask_user', status: 'error', arguments: '{"question":"再问一次"}', result: {ok: false}},
  {name: 'ask_user', status: 'waiting', arguments: {question: '正在等'}},
  {name: 'report_progress', status: 'complete', arguments: {summary: '改完了'}},
]);
const items = shown[0].children;
assert.deepStrictEqual(items.map(n => n.cls), ['progress-note', 'interaction-note ask', 'interaction-note followup', 'interaction-note ask', 'progress-note latest']);
assert.deepStrictEqual(items[1].children.map(n => n.text), ['模型提问', '选哪个？', '你的回答', '选 A']);
assert.deepStrictEqual(items[2].children.map(n => n.text), ['你的补充 · 已送达', '顺便改个 UI']);
assert.strictEqual(items[3].children[3].text, '提问失败，没有收到回答');
// Same receipts re-rendered (polling) keep the existing nodes.
const before = shown[0].children;
const boxed = {querySelector: () => shown[0], insertBefore() { throw Error('no re-insert'); }};
h.renderProgress(boxed, [
  {name: 'report_progress', status: 'complete', arguments: {summary: '装好了'}},
  {name: 'ask_user', status: 'complete', arguments: {question: '选哪个？', options: ['A']}, result: {ok: true, result: {answer: '选 A', from: 'user'}}},
  {name: 'user_followup', status: 'complete', arguments: {text: '顺便改个 UI'}},
  {name: 'ask_user', status: 'error', arguments: '{"question":"再问一次"}', result: {ok: false}},
  {name: 'ask_user', status: 'waiting', arguments: {question: '正在等'}},
  {name: 'report_progress', status: 'complete', arguments: {summary: '改完了'}},
]);
assert.strictEqual(shown[0].children, before);
console.log('run narration helpers: ok');
