// Offline check of GFM pipe-table rendering in static/app.js renderMarkdown (no browser needed).
const fs = require('fs'), path = require('path'), assert = require('assert');
const source = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.js'), 'utf8').split(/\r?\n/);
const start = source.findIndex(l => l.startsWith('const FILE_EXTENSIONS='));
const end = source.findIndex(l => l.startsWith('function renderMarkdown('));
assert(start >= 0 && end > start, 'markdown helpers not found');
const stub = `
const state={chat:null,project:null};
function el(tag,cls,text){return {tag,cls,text,style:{},children:[],append(...c){this.children.push(...c);},replaceChildren(){this.children=[];},setAttribute(){},title:''};}
function icon(){return {tag:'icon'};}
function button(label){return {tag:'button',text:label,setAttribute(){}};}
function guarded(f){return f;}
function copyText(){}
function toast(){}
async function api(){return {};}
const document={createTextNode:t=>({tag:'#text',text:t})};
`;
const h = new Function(stub + source.slice(start, end + 1).join('\n') +
  '\nreturn {renderMarkdown,splitTableRow,tableAlign,el};')();
const textOf = n => n.tag === '#text' ? n.text : (n.text || '') + (n.children || []).map(textOf).join('');
const render = md => { const box = h.el('div'); h.renderMarkdown(box, md); return box.children; };
const tables = nodes => nodes.filter(n => n.cls === 'md-table').map(w => w.children[0]);
const grid = table => table.children.flatMap(section => section.children.map(tr => tr.children.map(textOf)));

// Basic table with surrounding prose, alignment and inline markup in cells.
const md = '对比如下：\n\n| 名称 | 大小 | 说明 |\n|:---|---:|:-:|\n| **A** | 1 GB | 见 `x.py` |\n| B | 22 GB | 普通 |\n\n结尾段落';
const nodes = render(md);
assert.deepStrictEqual(nodes.map(n => n.tag), ['p', 'div', 'p']);
const [table] = tables(nodes);
assert.deepStrictEqual(table.children.map(s => s.tag), ['thead', 'tbody']);
assert.deepStrictEqual(grid(table), [['名称', '大小', '说明'], ['A', '1 GB', '见 x.py'], ['B', '22 GB', '普通']]);
assert.strictEqual(table.children[0].children[0].children[0].tag, 'th');
assert.deepStrictEqual(table.children[1].children[0].children.map(c => c.style.textAlign), ['left', 'right', 'center']);
assert(table.children[1].children[0].children[0].children.some(c => c.tag === 'strong' || c.tag === 'b' || c.cls), 'bold cell keeps inline markup');

// Rows without outer pipes, escaped pipes, pipes inside code, missing/extra cells, <br> in cells.
const loose = 'a | b\n--- | ---\n`x|y` | c\\|d\n| only |\n1 | 2 | 3\nline1<br>line2 | z\n紧接的一行文字';
const n2 = render(loose), [t2] = tables(n2);
assert.deepStrictEqual(grid(t2), [['a', 'b'], ['x|y', 'c|d'], ['only', ''], ['1', '2'], ['line1line2', 'z']]);
assert(t2.children[1].children[3].children[0].children.some(c => c.tag === 'br'), '<br> becomes a line break');
// A following line without pipes ends the table and stays prose.
assert.deepStrictEqual(n2.map(n => n.tag), ['div', 'p']);

// Not tables: mismatched column count, no delimiter row, pipes inside fenced code, unbalanced backtick.
assert.strictEqual(tables(render('a | b | c\n|---|---|\n| 1 | 2 |')).length, 0);
assert.strictEqual(tables(render('用 a | b 表示或\n下一行')).length, 0);
const fenced = render('```\n| a | b |\n|---|---|\n```');
assert.strictEqual(tables(fenced).length, 0);
assert.strictEqual(fenced[0].cls, 'code-block');
assert.deepStrictEqual(h.splitTableRow('| it`s | ok |'), ['it`s', 'ok']);
assert.strictEqual(h.tableAlign('- item'), null);
assert.strictEqual(h.tableAlign(undefined), null);

// Header-only table and a table ended by a fenced block.
const [t3] = tables(render('| 只有表头 |\n| --- |'));
assert.deepStrictEqual(t3.children.map(s => s.tag), ['thead']);
const mixed = render('| a |\n|---|\n| 1 |\n```js\nx\n```');
assert.deepStrictEqual(mixed.map(n => n.cls), ['md-table', 'code-block']);

// Streaming: a header line before its delimiter arrives stays a paragraph.
assert.deepStrictEqual(render('| a | b |').map(n => n.tag), ['p']);
console.log('markdown tables: ok');
