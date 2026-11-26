// Offline check of block/inline Markdown rendering in static/app.js (no browser needed).
const fs = require('fs'), path = require('path'), assert = require('assert');
const source = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.js'), 'utf8').split(/\r?\n/);
const start = source.findIndex(l => l.startsWith('const FILE_EXTENSIONS='));
const end = source.findIndex(l => l.startsWith('function renderMarkdown('));
assert(start >= 0 && end > start, 'markdown helpers not found');
const stub = `
const state={chat:null,project:null};
function el(tag,cls,text){return {tag,cls,text,style:{},attrs:{},children:[],append(...c){this.children.push(...c);},replaceChildren(){this.children=[];},setAttribute(k,v){this.attrs[k]=v;},title:''};}
function icon(){return {tag:'icon'};}
function button(label){return {tag:'button',text:label,setAttribute(){}};}
function guarded(f){return f;}
function copyText(){}
function toast(){}
async function api(){return {};}
const document={createTextNode:t=>({tag:'#text',text:t})};
`;
const h = new Function(stub + source.slice(start, end + 1).join('\n') + '\nreturn {renderMarkdown,el};')();
const textOf = n => n.tag === '#text' ? n.text : n.cls === 'code-block' ? n.children[1].children[0].text : (n.text || '') + (n.children || []).map(textOf).join('');
const render = md => { const box = h.el('div'); h.renderMarkdown(box, md); return box.children; };
const tags = nodes => nodes.filter(n => n.tag !== '#text' || n.text).map(n => n.tag === '#text' ? '#' : n.tag);
const find = (nodes, tag) => { for (const n of nodes) { if (n.tag === tag) return n; const hit = find(n.children || [], tag); if (hit) return hit; } return null; };

// Headings 1–6, closing hashes, setext, rules.
assert.deepStrictEqual(tags(render('# A\n## B ##\n###### F\n\n---\n\n标题\n===\n小节\n---')), ['h2', 'h3', 'h5', 'hr', 'h2', 'h3']);
assert.strictEqual(textOf(render('## B ##')[0]), 'B');
assert.deepStrictEqual(tags(render('***\n___\n- - -')), ['hr', 'hr', 'hr']);
assert.deepStrictEqual(tags(render('#不是标题')), ['p']);

// Paragraph soft breaks are kept (Chinese replies rely on single newlines).
const p = render('第一行\n第二行')[0];
assert.deepStrictEqual(tags(p.children), ['#', 'br', '#']);

// Inline: italics, bold-italic, strike, underscores inside words, escapes, nested code in bold, autolinks, <br>.
const inline = render('*斜体* 与 ***粗斜*** 与 ~~删除~~ 与 snake_case_name 与 \\*字面\\* 与 **见 `x()`** <https://a.com/x>行<br>尾')[0];
assert(find([inline], 'em') && find([inline], 'del'));
assert.strictEqual(textOf(find([inline], 'strong')), '粗斜');
assert(textOf(inline).includes('snake_case_name') && textOf(inline).includes('*字面*'));
const bold = inline.children.filter(n => n.tag === 'strong')[1];
assert.deepStrictEqual(bold.children.filter(n => n.tag === 'code').map(textOf), ['x()']);
assert(inline.children.some(n => n.cls === 'web-link' && n.text === 'https://a.com/x'));
assert(inline.children.some(n => n.tag === 'br'));
assert.deepStrictEqual(tags(render('2 * 3 * 4')[0].children), ['#'], 'spaced asterisks stay literal');
assert.strictEqual(find(render('__强调__ 和 _轻_'), 'strong').children.map(textOf).join(''), '强调');

// Nested lists, ordered start, task lists, continuation lines, loose items.
const nested = render('- 一\n  - 一.1\n    1. 深\n- 二\n继续\n\n3. 三\n4. 四');
assert.deepStrictEqual(tags(nested), ['ul', 'ol']);
const [ul, ol] = nested;
assert.strictEqual(ul.children.length, 2);
assert.strictEqual(ul.children[0].children.find(n => n.tag === 'ul').children[0].children.find(n => n.tag === 'ol').tag, 'ol');
assert.strictEqual(textOf(ul.children[1]), '二继续');
assert.strictEqual(ol.attrs.start, '3');
const tasks = render('- [x] 完成\n- [ ] 待办')[0];
assert.deepStrictEqual(tasks.children.map(li => li.children[0].checked), [true, false]);
assert.strictEqual(textOf(tasks.children[1]), '待办');
const loose = render('1. 甲\n\n   说明段\n2. 乙')[0];
assert.strictEqual(loose.children.length, 2);
assert.deepStrictEqual(tags(loose.children[0].children), ['p', 'p']);
assert.deepStrictEqual(tags(render('* a\n+ b')), ['ul'], 'mixed bullet markers stay one list');
// A number inside a sentence wrap does not start a list.
assert.deepStrictEqual(tags(render('共有\n2026. 年')), ['p']);

// Block quotes, nesting, lazy continuation, GitHub alerts.
const q = render('> 引用 **粗**\n继续\n> > 内层\n\n正文');
assert.deepStrictEqual(tags(q), ['blockquote', 'p']);
assert(find(q[0].children, 'blockquote'));
assert(textOf(q[0]).startsWith('引用 粗'));
const alert = render('> [!WARNING]\n> 小心数据')[0];
assert.strictEqual(alert.cls, 'md-alert md-alert-warning');
assert.strictEqual(alert.children[0].text, '警告');

// Fences: ~~~, longer fences containing ```, indented fences inside lists, unclosed fence while streaming, indented code.
const fences = render('~~~python\nprint(1)\n~~~\n````md\n```\ninner\n```\n````');
assert.deepStrictEqual(fences.map(n => n.cls), ['code-block', 'code-block']);
assert.strictEqual(fences[0].children[0].children[0].text, 'python');
assert.strictEqual(textOf(fences[1]), '```\ninner\n```');
const listed = render('1. 运行：\n   ```bash\n   python run.py\n   ```\n2. 看结果')[0];
assert.strictEqual(listed.children.length, 2);
assert.strictEqual(textOf(listed.children[0].children.find(n => n.cls === 'code-block')), 'python run.py');
assert.strictEqual(textOf(render('```js\nlet a=1;')[0]), 'let a=1;');
assert.strictEqual(textOf(render('    x = 1\n    y = 2')[0]), 'x = 1\ny = 2');

// Tables still work inside quotes and after headings; images degrade to a link.
assert(find(render('## 表\n| a | b |\n|---|---|\n| 1 | 2 |'), 'table'));
assert(find(render('> | a |\n> |---|\n> | 1 |'), 'table'));
const img = render('![中子谱](https://example.com/n.png)')[0];
assert(img.children.some(n => n.cls === 'web-link' && n.text === '中子谱'));

// Hostile input stays text and deep nesting is bounded.
assert.strictEqual(textOf(render('<script>alert(1)</script>')[0]), '<script>alert(1)</script>');
render('>'.repeat(200) + ' x');
render(Array.from({ length: 60 }, (_, i) => ' '.repeat(i * 2) + '- x').join('\n'));
const long = '*'.repeat(5000) + 'a';
const t0 = Date.now(); render(long + '\n' + '_'.repeat(5000) + '\n' + '~'.repeat(4000)); assert(Date.now() - t0 < 1500, 'no catastrophic backtracking');
console.log('markdown render: ok');
