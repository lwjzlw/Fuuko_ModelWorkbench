// Real MW HTTP + Edge, isolated image fixtures only. No model or desktop app is opened.
'use strict';
const assert = require('node:assert/strict');
const cp = require('node:child_process');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const env = require('./browser_env.cjs');
const {chromium} = env.loadPlaywright();
const output = env.outputDir('work-images');
const dir = fs.mkdtempSync(path.join(output, 'test-'));
const data = path.join(dir, 'data');
const root = path.resolve(__dirname, '..');
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
let server, browser, catalog;
const report = {passed:false, thumbnails:0, originals:0, external:0, pageErrors:[]};

async function main() {
  fs.mkdirSync(data);
  const model = {id:'gpt-6.2-astra', capabilities:['text','tools'], verified:true};
  catalog = http.createServer((req,res) => {
    res.writeHead(req.method === 'GET' ? 200 : 405, {'Content-Type':'application/json'});
    res.end(JSON.stringify({data:[model]}));
  });
  await new Promise(resolve => catalog.listen(0, '127.0.0.1', resolve));
  fs.writeFileSync(path.join(data, 'providers.json'), JSON.stringify({schema_version:1, providers:[
    {id:'fixture', label:'离线样例', protocol:'chat_completions', base_url:'http://127.0.0.1:' + catalog.address().port + '/v1',
      model:model.id, auth:{mode:'none'}, models:[model]}]}));
  fs.writeFileSync(path.join(data, 'settings.json'), JSON.stringify({default_provider:'fixture',default_model:model.id}));
  server = cp.spawn(env.pythonExe(), ['-B', path.join(root,'server.py'), '--data-dir', data, '--no-background-memory'],
    {windowsHide:true, stdio:'ignore', env:{...process.env, CODEX_HOME:path.join(dir,'codex'), USERPROFILE:dir}});
  const file = path.join(data, 'session.json');
  for (let i=0; i<150 && !fs.existsSync(file); i++) await delay(100);
  const auth = JSON.parse(fs.readFileSync(file, 'utf8'));
  const base = 'http://127.0.0.1:' + auth.port;
  assert.equal((await fetch(base+'/api/resource-thumbnail?path=img.png')).status, 401);
  browser = await chromium.launch({headless:true, channel:'msedge'});
  const page = await browser.newPage({viewport:{width:1220,height:860}});
  page.setDefaultTimeout(10000);
  page.on('pageerror', err => report.pageErrors.push(err.message));
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.protocol === 'blob:' || url.protocol === 'data:') return route.continue();
    if (url.origin !== base) { report.external++; return route.abort(); }
    if (url.pathname === '/api/resource-thumbnail') report.thumbnails++;
    if (url.pathname === '/api/resource') report.originals++;
    return route.continue();
  });
  await page.goto(base + '/#token=' + auth.token);
  await page.waitForFunction(() => state.connected && state.project);
  const project = await page.evaluate(() => state.project.path);
  assert(path.resolve(project).startsWith(dir + path.sep));
  const names = ['布局.png','色板.png','曲线.png','示意.png','第五张.png','第六张.png','正文.png'];
  for (let i=0; i<names.length; i++) {
    const image = await page.evaluate(i => {
      const canvas = document.createElement('canvas');
      canvas.width=1200;canvas.height=800;
      const ctx = canvas.getContext('2d');
      ctx.fillStyle='hsl('+(160+i*37)+' 45% 92%)';ctx.fillRect(0,0,1200,800);
      for(let k=0;k<6;k++) {
        ctx.fillStyle='hsl('+(155+i*37)+' 45% '+(33+k*6)+'%)';
        ctx.fillRect(100+k*175,690,125,-100-80*((i+k*5)%7));
      }
      return canvas.toDataURL('image/png').split(',')[1];
    }, i);
    fs.writeFileSync(path.join(project, names[i]), Buffer.from(image,'base64'));
  }
  const absolute = path.join(project, names[0]);
  await page.evaluate(({names,absolute}) => {
    const node = el('article','message assistant');node.id='fixture';
    const body = el('div','message-content');
    body.id='links';node.append(body);node.hidden=true;
    const tools = [absolute,...names.slice(0,6)].map((path,i)=>({
      name:'view_image',call_id:'v'+i,status:'complete',arguments:{path},result:{ok:true}
    }));
    window.paintGallery = () => renderWorkStream(node,tools,[{seq:1,text:'已核对图表尺寸。'}]);
    paintGallery();
    node.querySelector('.work-images').id='gallery';
    renderMarkdown(body,'![正文插图](正文.png) · [外部链接](https://example.invalid/x.png) · [共享文件](file://example.invalid/folder/image.png)');
    document.getElementById('welcome').hidden=true;
    document.getElementById('messageList').append(node);
  }, {names,absolute});
  const buttons = page.locator('#gallery .resource-image');
  assert.equal(await buttons.count(), 4);
  await delay(300);
  assert.equal(report.thumbnails, 0, 'hidden activity must not load any images');
  await page.locator('#fixture').evaluate(node => node.hidden=false);
  await page.waitForFunction(() => document.querySelectorAll('#fixture .resource-thumbnail img').length===5);
  assert.equal(report.thumbnails,5);
  assert.equal(report.originals,0);
  assert.equal(report.external,0);
  await page.evaluate(() => paintGallery());
  assert(await page.locator('#fixture .compact-log').evaluate(node=>!node.open));
  assert.equal(report.thumbnails,5,'stream updates must not download the gallery again');
  await page.locator('#gallery .resource-more').click();
  await page.waitForFunction(() => document.querySelectorAll('#gallery img').length === 6);
  assert.equal(await buttons.count(),6);
  assert.equal(report.thumbnails,7);
  assert.equal(report.originals,0);
  const widths = await page.locator('#gallery img').evaluateAll(items => items.map(img=>img.naturalWidth));
  assert(widths.every(n => n > 0 && n <= 224));
  await page.screenshot({path:path.join(output, 'gallery.png')});
  const log = page.locator('#fixture .compact-log');
  await log.locator(':scope>summary').click();
  await log.locator('.resource-image img').first().waitFor();
  assert.equal(report.thumbnails,7,'a visible duplicate should reuse the in-memory thumbnail');
  await log.locator(':scope>summary').click();
  for (const target of [buttons.first(),page.locator('#links .resource-thumbnail img')]) {
    await target.click();
    await page.waitForFunction(()=>document.querySelector('.resource-preview img')?.naturalWidth===1200);
    await page.keyboard.press('Escape');
    await page.locator('.resource-preview').waitFor({state:'detached'});
  }
  assert.equal(report.originals,2);
  await page.locator('#promptInput').focus();
  await page.setViewportSize({width:390,height:800});
  await page.evaluate(()=>closeSidebar());
  await page.waitForFunction(()=>document.querySelector('#sidebar').getBoundingClientRect().right<=1);
  assert(await page.locator('#gallery').evaluate(node=>node.scrollWidth<=node.clientWidth+1));
  await page.screenshot({path:path.join(output, 'narrow.png')});
  // A sidebar may be mounted after its links are built. Render the same
  // relative name in a second project with a geometrically distinct image.
  const other = path.join(dir,'other');
  fs.mkdirSync(other);
  const tiny = await page.evaluate(()=>{
    const c=document.createElement('canvas');c.width=64;c.height=50;
    return c.toDataURL('image/png').split(',')[1];
  });
  fs.writeFileSync(path.join(other,names[0]),Buffer.from(tiny,'base64'));
  await page.evaluate(async ({other,name})=>{
    const project = (await api('/api/projects',{name:'辅助项目',path:other})).project;
    const scope = el('section'), card = el('article','message');
    card.dataset.messageId='1'.repeat(32);
    renderWorkImages(card,[{name:'view_image',arguments:{path:name},status:'complete'}]);
    scope.id='auxiliary';scope.dataset.resourceProject=project.id;scope.dataset.resourceChat='2'.repeat(32);
    scope.append(card);document.getElementById('fixture').replaceChildren(scope);
  }, {other,name:names[0]});
  await page.waitForFunction(()=>document.querySelector('#auxiliary img')?.naturalWidth===64);
  await page.locator('#auxiliary button.resource-image').click();
  await page.waitForFunction(()=>document.querySelector('.resource-preview img')?.naturalWidth===64);
  await page.keyboard.press('Escape');
  assert.equal(report.originals,3);
  assert(await page.locator('#errorBanner').isHidden());
  report.auxiliary_project_isolated=true;
  assert.deepEqual(report.pageErrors,[]);
  assert.equal(report.external,0);
  Object.assign(report,{version:auth.version, passed:true, initial_originals:0, initial_hidden_requests:0,
    largest_preview:Math.max(...widths), original_width:1200, narrow_fit:true});
}

main().catch(err => {
  report.error=String(err.message).replace(/#token=[^\s"']+/g, '#token=[redacted]');
  process.exitCode=1;
}).finally(async()=>{
  catalog?.close();
  await browser?.close();
  if(server?.exitCode===null) {
    const closed=new Promise(resolve=>server.once('exit',resolve));
    server.kill();await closed;
  }
  assert(path.dirname(dir)===output && path.basename(dir).startsWith('test-'));
  fs.rmSync(dir,{recursive:true,force:true,maxRetries:5});
  fs.writeFileSync(path.join(output,'report.json'), JSON.stringify(report,null,2));
  console.log(JSON.stringify(report,null,2));
});
