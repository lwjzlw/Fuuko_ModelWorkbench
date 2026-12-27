// Offline check of reply path detection in static/app.js (no browser needed).
const fs = require('fs'), path = require('path'), assert = require('assert');
const source = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.js'), 'utf8').split(/\r?\n/);
const start = source.findIndex(l => l.startsWith('const FILE_EXTENSIONS='));
const end = source.findIndex(l => l.startsWith('function inlineText('));
assert(start >= 0 && end > start, 'path helpers not found');
const nodes = [];
const stub = `
const state={chat:null,project:null};
function el(tag,cls,text){return {tag,cls,text,children:[],append(...c){this.children.push(...c);},setAttribute(){},title:''};}
function icon(){return {tag:'icon'};}
function button(label,icon,action,cls){return el('button',cls,label);}
function guarded(f){return f;}
function toast(){}
async function api(){return {};}
const document={createTextNode:t=>({tag:'#text',text:t})};
`;
const helpers = new Function(stub + source.slice(start, end + 1).join('\n') +
  '\nreturn {inlineText,isLocalPath,isRelativeFileRef,fileLabel,el,referenceHints};')();
function refs(text) {
  const box = helpers.el('p');
  helpers.inlineText(box, text);
  return box.children.filter(c => c.cls === 'file-reference').map(c => c.children.find(n => n.cls === 'file-reference-name').title);
}
assert.deepStrictEqual(refs('见 `D:\\Tools\\a.md`'), ['D:\\Tools\\a.md']);
assert.deepStrictEqual(refs('改了 `static/app.js:106` 和 `STATUS.md`'), ['static/app.js:106', 'STATUS.md']);
assert.deepStrictEqual(refs('普通代码 `os.path` 和 `a.b()` 与 `npm run build`'), []);
assert.deepStrictEqual(refs('文件在 D:\\Data\\Config\\x.json，已保存。'), ['D:\\Data\\Config\\x.json']);
assert.deepStrictEqual(refs('路径 D:/Tools/x.py:12.'), ['D:/Tools/x.py:12']);
assert.deepStrictEqual(refs('[说明](README.md) 与 [网页](https://example.com)'), ['README.md']);
assert.deepStrictEqual(refs('[链接](file:///D:/Tools/a%20b.md)'), ['file:///D:/Tools/a%20b.md']);
assert.deepStrictEqual(refs('[报告 PDF](/D:/Projects/Demo/report/main.pdf)'), ['/D:/Projects/Demo/report/main.pdf']);
assert.deepStrictEqual(refs('[源稿](</D:/Projects/组会 (12月)/main.tex:12>)'), ['/D:/Projects/组会 (12月)/main.tex:12']);
assert.deepStrictEqual(refs('[说明](/c:/Work/a%20b/README.md#L4)'), ['/c:/Work/a%20b/README.md#L4']);
assert.deepStrictEqual(refs('[项目根目录](/docs/report.pdf) 与 [网络路径](//server/share/report.pdf)'), ['/docs/report.pdf', '//server/share/report.pdf']);
assert.strictEqual(helpers.isLocalPath('/D:/Projects/report.pdf'), true);
assert.strictEqual(helpers.isLocalPath('//D:/Projects/report.pdf'), false);
assert.strictEqual(helpers.isLocalPath('/docs/report.pdf'), false);
assert.deepStrictEqual(refs('[报告](<D:\\a (1)\\b.md>)'), ['D:\\a (1)\\b.md']);
// Bare web URLs become links, never a fake "s:/" drive path.
assert.deepStrictEqual(refs('[报告](D:/files/report (1).pdf) 后续'), ['D:/files/report (1).pdf']);
assert.deepStrictEqual(refs('![图](images/chart (1).png)'), ['images/chart (1).png']);
assert.deepStrictEqual(refs('查看 `config/settings.custom`、`data/output`、`Dockerfile`'), ['config/settings.custom', 'data/output', 'Dockerfile']);
assert.deepStrictEqual(refs('文件在 \\\\server\\share\\report.txt'), ['\\\\server\\share\\report.txt']);
function links(text) {
  const box = helpers.el('p');
  helpers.inlineText(box, text);
  return box.children.filter(c => c.cls === 'web-link').map(c => c.href);
}
const bare = '官网 https://example.com/docs/a.html，另见 http://127.0.0.1:8080/x?y=1.';
assert.deepStrictEqual(refs(bare), []);
assert.deepStrictEqual(links(bare), ['https://example.com/docs/a.html', 'http://127.0.0.1:8080/x?y=1']);
assert.deepStrictEqual(links('[网页](https://example.com)'), ['https://example.com/']);
assert.deepStrictEqual(refs('混排 https://a.com/b 和 D:\\Tools\\c.md'), ['D:\\Tools\\c.md']);
assert.strictEqual(helpers.fileLabel('D:\\x\\app.js:10'), 'app.js:10');
// Hints for relative references: absolute paths rendered or written anywhere in the same message.
const scope = {
  textContent: 'cd D:\\Projects\\Demo\\App 然后改了 server.py',
  querySelectorAll: () => [{title: 'D:\\Projects\\Demo\\App\\static\\app.js'}, {title: 'STATUS.md'}],
};
assert.deepStrictEqual(helpers.referenceHints({closest: () => scope}),
  ['D:\\Projects\\Demo\\App\\static\\app.js', 'D:\\Projects\\Demo\\App']);
assert.deepStrictEqual(helpers.referenceHints(null), []);
console.log('inline path detection: ok');
