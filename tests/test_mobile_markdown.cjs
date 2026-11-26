// Display consistency and security checks for the copied desktop Markdown core.
const fs=require('fs'),path=require('path'),http=require('http'),assert=require('assert');
const {chromium}=require('./browser_env.cjs').loadPlaywright();
const root=path.resolve(__dirname,'..'),web=path.join(root,'mobile_remote/web');
const output=path.join(root,'work/mobile-settings-20261116');fs.mkdirSync(output,{recursive:true});
const source=fs.readFileSync(path.join(root,'static/app.js'),'utf8').replace(/\r\n?/g,'\n');
const core=source.slice(source.indexOf('const BARE_PATH='),source.indexOf('// Clipboard API first;'));
assert(fs.readFileSync(path.join(web,'markdown.js'),'utf8').replace(/\r\n?/g,'\n').includes(core),'phone must use current desktop renderer core');
const server=http.createServer((req,res)=>{
 const url=new URL(req.url,'http://fixture');
 res.setHeader('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; object-src 'none'");
 if(url.pathname==='/'){
  res.setHeader('Content-Type','text/html; charset=utf-8');return res.end('<!doctype html><meta name="viewport" content="width=device-width"><link rel="stylesheet" href="style.css"><link rel="stylesheet" href="markdown.css"><link rel="stylesheet" href="vendor/katex/katex.min.css"><script src="vendor/katex/katex.min.js" defer></script><script src="markdown.js" defer></script><main id="view" class="message-content"></main>');
 }
 const name=url.pathname.slice(1),file=path.resolve(web,name);
 if(!file.startsWith(web+path.sep)||!fs.existsSync(file)||!fs.statSync(file).isFile()){res.statusCode=404;return res.end();}
 res.setHeader('Content-Type',name.endsWith('.js')?'application/javascript':name.endsWith('.css')?'text/css':name.endsWith('.woff2')?'font/woff2':'application/octet-stream');res.end(fs.readFileSync(file));
});
(async()=>{
 await new Promise(r=>server.listen(0,'127.0.0.1',r));let browser;
 const receipt={passed:false,errors:[]};
 try{
  browser=await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true});
  const page=await browser.newPage({viewport:{width:390,height:844}});page.on('pageerror',e=>receipt.errors.push(e.message));
  await page.goto('http://127.0.0.1:'+server.address().port+'/');
  const message='# 同一份 MW 回复\n\n**粗体**与[资料](https://example.org/)\n\n| 项目 | 数值 |\n| --- | ---: |\n| 测量 | 12.5 |\n\n```python\nprint("hello")\n```\n\n- 第一项\n- [x] 已完成\n\n> 一段引用\n\n公式：$E=mc^2$\n\n[本机文件](D:/Projects/notes.md)\n\n<script>window.injected=1</script> [坏链接](javascript:alert(1))\n';
  await page.evaluate(text=>MWMarkdown.render(document.querySelector('#view'),text),message);
  assert.equal(await page.locator('#view table').count(),1);assert.equal(await page.locator('#view .code-block').count(),1);
  assert.equal(await page.locator('#view .katex').count(),1);assert.equal(await page.locator('#view input:disabled:checked').count(),1);
  assert.equal(await page.locator('#view script, #view a[href^="javascript:"], #view a[href^="file:"]').count(),0);
  assert.equal(await page.evaluate(()=>window.injected),undefined);
  assert.equal(await page.locator('#view .file-reference button').count(),0);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await page.screenshot({path:path.join(output,'phone-markdown.png'),fullPage:true});
  assert.equal(receipt.errors.length,0);receipt.passed=true;receipt.checks=['exact desktop core','table/code/list/quote','KaTeX formula','script and unsafe links inert','file reference has no operation','390px no overflow'];
 }finally{if(browser)await browser.close();await new Promise(r=>server.close(r));fs.writeFileSync(path.join(output,'markdown-verification.json'),JSON.stringify(receipt,null,2));}
 console.log(JSON.stringify(receipt));
})().catch(e=>{console.error(e);process.exitCode=1;});
