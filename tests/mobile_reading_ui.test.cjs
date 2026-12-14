/* Mobile reading layer (web 1.13.0): body size/line height, heading ladder, code contrast,
   faint-text contrast and the 设置 → 阅读 page. Offline fixture only; real mobile web files. */
const fs=require('fs'),path=require('path'),http=require('http'),assert=require('assert');
const browserEnv=require('./browser_env.cjs'),{chromium}=browserEnv.loadPlaywright();
const root=path.resolve(__dirname,'..'),web=path.join(root,'mobile_remote','web');
const output=browserEnv.outputDir('mobile-reading');
const token='reading-synthetic-token',evidence={passed:false,checks:[],errors:[]};
const files=['index.html','app.js','cli-receipts.js','style.css','sw.js','icon.svg','manifest.webmanifest','markdown.js','markdown.css','vendor/katex/katex.min.js','vendor/katex/katex.min.css'];
// Markdown # / ## / ### render as h2 / h3 / h4 (same core as the desktop).
const answer='# 结论\n\n第一段正文，说明这次改动的范围和原因。\n\n## 细节\n\n- 列表项一\n- 列表项二，含 `inline_code()`\n\n### 小节\n\n| 项目 | 结果 |\n| --- | --- |\n| 阅读 | 已调整 |\n\n```js\nconsole.log("hi")\n```\n';
const chat={id:'c1',project_id:'p1',title:'阅读测试会话',provider:'fixture',model:'model-one',archived:false,messages:[
 {id:'u1',role:'user',status:'complete',content:'请总结一下'},{id:'m1',role:'assistant',status:'complete',content:answer}]};
const boot={version:'0.6.53',projects:[{id:'p1',name:'测试项目'}],providers:[{id:'fixture',label:'测试来源',configured:true,supports_input:true,models:[{id:'model-one'}]}],default_provider:'fixture',default_model:'model-one'};
const headers={'Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; worker-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'",'Cache-Control':'no-store'};
const json=(res,status,data)=>{res.writeHead(status,{...headers,'Content-Type':'application/json'});res.end(JSON.stringify(data));};
const types={'.html':'text/html; charset=utf-8','.js':'text/javascript','.css':'text/css','.svg':'image/svg+xml','.webmanifest':'application/manifest+json'};
const server=http.createServer((req,res)=>{try{
 const url=new URL(req.url,'http://fixture'),route=url.pathname.slice(4);if(!url.pathname.startsWith('/mw/'))return json(res,404,{});
 if(!route.startsWith('api/')){const name=route||'index.html';if(!files.includes(name))return json(res,404,{});res.writeHead(200,{...headers,'Content-Type':types[path.extname(name)]||'application/octet-stream'});return res.end(fs.readFileSync(path.join(web,name)));}
 if(req.headers.authorization!=='Bearer '+token)return json(res,401,{error:'invalid',code:'unauthorized'});
 if(route==='api/bootstrap')return json(res,200,boot);
 if(route==='api/models')return json(res,200,{models:boot.providers[0].models});
 if(route==='api/chats'||route==='api/chats/recent')return json(res,200,{chats:url.searchParams.get('archived')==='true'?[]:[{...chat,messages:undefined}],next_offset:null});
 if(route==='api/chat')return json(res,200,{chat,active_run_id:null});
 if(route==='api/runs/active')return json(res,200,{runs:[]});
 return json(res,404,{error:'unknown '+route});
}catch(e){evidence.errors.push(e.stack);json(res,500,{error:'fixture failure'});}});
// WCAG relative-luminance contrast of two computed colours: rgb(0-255) or color(srgb 0-1) (color-mix results).
function contrast(a,b){const lum=c=>{const unit=c.startsWith('color(srgb')?1:255;const [r,g,bl]=c.replace(/^color\(srgb/,'').match(/[\d.]+(?:e-?\d+)?/g).slice(0,3).map(Number).map(v=>{v/=unit;return v<=0.03928?v/12.92:((v+0.055)/1.055)**2.4;});return 0.2126*r+0.7152*g+0.0722*bl;};const [x,y]=[lum(a),lum(b)].sort((p,q)=>q-p);return (x+0.05)/(y+0.05);}
let browser;
(async()=>{
 await new Promise(r=>server.listen(0,'127.0.0.1',r));const base='http://127.0.0.1:'+server.address().port+'/mw/';
 browser=await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true});
 for(const scheme of ['light','dark']){
  const context=await browser.newContext({viewport:{width:390,height:844},colorScheme:scheme});const page=await context.newPage();page.on('pageerror',e=>evidence.errors.push(e.message));
  await page.goto(base+'#token='+token);await page.locator('[data-chat-id="c1"]').click();await page.locator('#messages .message.assistant h2').waitFor();
  const m=await page.evaluate(()=>{const content=document.querySelector('#messages .message.assistant>.message-content'),cs=n=>getComputedStyle(n),px=v=>parseFloat(v);
   const body=cs(content),pick=s=>content.querySelector(s),user=document.querySelector('#messages .message.user>.message-content');
   const page=cs(document.body).backgroundColor,meta=document.querySelector('#messages .message-header');
   return {size:px(body.fontSize),line:px(body.lineHeight)/px(body.fontSize),ink:body.color,bg:page,
    h2:px(cs(pick('h2')).fontSize),h3:px(cs(pick('h3')).fontSize),h4:px(cs(pick('h4')).fontSize),
    code:px(cs(pick(':not(pre)>code')).fontSize),codeInk:cs(pick(':not(pre)>code')).color,codeBg:cs(pick(':not(pre)>code')).backgroundColor,
    pre:px(cs(pick('.code-block pre')).fontSize),table:px(cs(pick('.md-table table')).fontSize),
    user:px(cs(user).fontSize),faint:meta?cs(meta).color:null};});
  assert.equal(m.size,16,'body 16px');assert(Math.abs(m.line-1.75)<0.01,'line height 1.75');
  assert.deepEqual([m.h2,m.h3,m.h4],[21,19,17],'heading ladder 21/19/17 px');
  assert.equal(m.code,14);assert.equal(m.pre,13);assert.equal(m.table,13.5);assert.equal(m.user,15);
  assert(contrast(m.ink,m.bg)>=10,'body contrast '+contrast(m.ink,m.bg).toFixed(2));
  assert(contrast(m.codeInk,m.codeBg)>=9,'inline code contrast '+contrast(m.codeInk,m.codeBg).toFixed(2));
  assert(contrast(m.faint,m.bg)>=4.5,'faint text contrast '+contrast(m.faint,m.bg).toFixed(2));
  evidence.checks.push(`${scheme}: body 16px/1.75, headings 21/19/17, code 14/13, table 13.5; contrast body ${contrast(m.ink,m.bg).toFixed(1)}, code ${contrast(m.codeInk,m.codeBg).toFixed(1)}, faint ${contrast(m.faint,m.bg).toFixed(1)}`);
  await page.screenshot({path:path.join(output,`reading-${scheme}.png`)});
  if(scheme==='light'){
   await page.locator('#settings').click();await page.locator('[data-settings-tab="reading"]').click();await page.locator('#settings-reading').waitFor();
   assert.equal(await page.locator('[data-reading-size="standard"]').getAttribute('aria-pressed'),'true');assert.equal(await page.locator('[data-reading-font="system"]').getAttribute('aria-pressed'),'true');
   await page.locator('[data-reading-size="large"]').click();await page.locator('[data-reading-font="serif"]').click();
   assert.deepEqual(await page.evaluate(()=>[document.documentElement.dataset.readSize,document.documentElement.dataset.readFont]),['large','serif']);
   assert.equal(await page.locator('#readingSample').evaluate(n=>getComputedStyle(n).fontSize),'17.5px');
   assert(/serif/i.test(await page.locator('#readingSample').evaluate(n=>getComputedStyle(n).fontFamily)));
   assert.equal(await page.locator('[data-reading-size="large"]').getAttribute('aria-pressed'),'true');
   await page.screenshot({path:path.join(output,'reading-settings.png')});
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,'settings page has no horizontal overflow');
   // Survives reload and "退出并清除缓存"-style clearing of the app's own keys.
   await page.evaluate(()=>{for(const k of Object.keys(localStorage))if(k.startsWith('mw-remote-v1:')&&k!=='mw-remote-v1:token')localStorage.removeItem(k);});
   await page.reload();await page.locator('[data-chat-id="c1"]').click();await page.locator('#messages .message.assistant h2').waitFor();
   assert.equal(await page.locator('#messages .message.assistant>.message-content').evaluate(n=>getComputedStyle(n).fontSize),'17.5px');
   await page.locator('#settings').click();await page.locator('[data-settings-tab="reading"]').click();
   assert.equal(await page.locator('[data-reading-font="serif"]').getAttribute('aria-pressed'),'true');
   await page.locator('[data-reading-size="compact"]').click();assert.equal(await page.locator('#readingSample').evaluate(n=>getComputedStyle(n).fontSize),'15px');
   await page.locator('[data-reading-size="standard"]').click();await page.locator('[data-reading-font="system"]').click();
   assert.deepEqual(await page.evaluate(()=>[document.documentElement.hasAttribute('data-read-size'),document.documentElement.hasAttribute('data-read-font')]),[false,false]);
   // A corrupted value falls back to the defaults instead of breaking the page.
   await page.evaluate(()=>localStorage.setItem('mw-remote-reading','{"size":"huge","font":7}'));await page.reload();
   assert.deepEqual(await page.evaluate(()=>[document.documentElement.hasAttribute('data-read-size'),document.documentElement.hasAttribute('data-read-font')]),[false,false]);
   evidence.checks.push('设置 → 阅读: size/font apply at once, persist across reload and app-cache clearing, return to defaults, ignore corrupt values');
  }
  await context.close();
 }
 assert.deepEqual(evidence.errors,[]);evidence.passed=true;
})().catch(e=>evidence.error=String(e.stack||e)).finally(async()=>{
 try{await browser?.close();}catch{}server.close();
 fs.writeFileSync(path.join(output,'mobile-reading-receipt.json'),JSON.stringify(evidence,null,2));
 console.log(JSON.stringify(evidence,null,2));process.exit(evidence.passed?0:1);
});
