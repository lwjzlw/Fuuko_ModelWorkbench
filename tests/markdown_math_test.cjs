// Offline check of LaTeX math detection in static/app.js plus the vendored KaTeX build (no browser needed).
const fs = require('fs'), path = require('path'), assert = require('assert');
const root = path.join(__dirname, '..');
const source = fs.readFileSync(path.join(root, 'static', 'app.js'), 'utf8').split(/\r?\n/);
const start = source.findIndex(l => l.startsWith('const FILE_EXTENSIONS='));
const end = source.findIndex(l => l.startsWith('function renderMarkdown('));
assert(start >= 0 && end > start, 'markdown helpers not found');
const stub = `
const state={chat:null,project:null};
function el(tag,cls,text){return {tag,className:cls||'',text,style:{},attrs:{},children:[],append(...c){this.children.push(...c);},replaceChildren(){this.children=[];},setAttribute(k,v){this.attrs[k]=v;},title:''};}
function icon(){return {tag:'icon'};}
function button(label){return {tag:'button',text:label,setAttribute(){}};}
function guarded(f){return f;}
function copyText(){}
function toast(){}
async function api(){return {};}
const document={createTextNode:t=>({tag:'#text',text:t})};
const calls=[];
const katex={render(tex,host,opts){if(/\\\\bad/.test(tex))throw new Error('parse');calls.push({tex,display:opts.displayMode,trust:opts.trust});host.children.push({tag:'#katex',text:tex});}};
`;
const h = new Function(stub + source.slice(start, end + 1).join('\n') + '\nreturn {renderMarkdown,el,calls};')();
const render = md => { h.calls.length = 0; const box = h.el('div'); h.renderMarkdown(box, md); return box.children; };
const all = (nodes, pred, out = []) => { for (const n of nodes) { if (pred(n)) out.push(n); all(n.children || [], pred, out); } return out; };
const maths = nodes => all(nodes, n => /md-math/.test(n.className || ''));
const textOf = n => n.tag === '#text' ? n.text : (n.text || '') + (n.children || []).map(textOf).join('');

// Inline $...$ and \(...\); display $$...$$ and \[...\] inline in a line.
render('截面 $\\sigma(E)$ 与 \\(\\alpha\\) 以及 $$E=mc^2$$ 和 \\[x^2\\] 完');
assert.deepStrictEqual(h.calls.map(c => [c.tex, c.display]), [['\\sigma(E)', false], ['\\alpha', false], ['E=mc^2', true], ['x^2', true]]);
assert(h.calls.every(c => c.trust === false), 'trust must stay off');

// Real sample from neutron_simulation (inside a table cell).
const table = render('| # | 内容 |\n|---|---|\n| 3 | PTFE 中 $^{16}\\mathrm{O}$ 在 6 MeV 附近 |\n| 4 | 绝对值 $|x|<1$ 不拆格 |');
assert.deepStrictEqual(h.calls.map(c => c.tex), ['^{16}\\mathrm{O}', '|x|<1']);
assert.strictEqual(all(table, n => n.tag === 'td').length, 4);

// Currency and lone dollars stay literal.
for (const md of ['价格 $5 和 $10', '花了 $ 20', '变量 \\$HOME 与 $PATH', 'a$b']) {
  const nodes = render(md);
  assert.strictEqual(h.calls.length, 0, md);
  assert.strictEqual(maths(nodes).length, 0, md);
}

// Code spans/blocks keep their dollars.
render('`$x$` 和\n```\n$$y$$\n```');
assert.strictEqual(h.calls.length, 0);

// Multi-line $$ block, \[ block, \begin{env} block and ```math fence.
const blocks = render('前文\n$$\n\\frac{dN}{dE}\n= \\Phi\n$$\n后文\n\n\\[\na+b\n\\]\n\n\\begin{aligned}\na&=1\\\\\nb&=2\n\\end{aligned}\n\n```math\n\\int_0^1 x\\,dx\n```');
assert.deepStrictEqual(h.calls.map(c => [c.tex.trim(), c.display]), [
  ['\\frac{dN}{dE}\n= \\Phi', true], ['a+b', true], ['\\begin{aligned}\na&=1\\\\\nb&=2\n\\end{aligned}', true], ['\\int_0^1 x\\,dx', true]]);
assert.deepStrictEqual(blocks.map(n => n.tag), ['p', 'div', 'p', 'div', 'div', 'div']);
assert.strictEqual(textOf(blocks[2]), '后文');

// Single-line $$...$$ block and math inside list items.
render('$$ \\sum_i w_i $$\n\n- 能量 $E_\\gamma$\n- 通量 $\\Phi$');
assert.deepStrictEqual(h.calls.map(c => [c.tex, c.display]), [['\\sum_i w_i', true], ['E_\\gamma', false], ['\\Phi', false]]);

// Parse errors and unclosed blocks fall back to source text, never throw.
const bad = render('错误 $\\bad{x}$ 尾');
assert.strictEqual(maths(bad)[0].title, '公式无法解析，显示原文');
assert.strictEqual(textOf(maths(bad)[0]), '$\\bad{x}$');
const open = render('$$\n\\frac{a}{b}');
assert.strictEqual(h.calls.length, 1, 'streaming: unclosed $$ still renders');
assert.strictEqual(open.length, 1);

// Vendored KaTeX renders the real formulas and refuses \href etc. when trust is off.
const katex = require(path.join(root, 'static', 'vendor', 'katex', 'katex.min.js'));
const opts = { throwOnError: true, strict: 'ignore', trust: false, maxSize: 40, maxExpand: 500 };
for (const tex of ['^{16}\\mathrm{O}', '\\alpha', '\\frac{d\\sigma}{d\\Omega}', '\\begin{aligned}a&=1\\\\b&=2\\end{aligned}'])
  assert(katex.renderToString(tex, opts).includes('katex'), tex);
const href = katex.renderToString('\\href{javascript:alert(1)}{x}', opts);
assert(!/href="javascript/.test(href), 'untrusted \\href must not become a link');
assert.throws(() => katex.renderToString('\\def\\a{\\a\\a}\\a', opts), 'expansion limit');
const fonts = fs.readFileSync(path.join(root, 'static', 'vendor', 'katex', 'katex.min.css'), 'utf8').match(/fonts\/[^)"]+\.woff2/g);
for (const f of new Set(fonts)) assert(fs.existsSync(path.join(root, 'static', 'vendor', 'katex', f)), f);
console.log('markdown math OK');
