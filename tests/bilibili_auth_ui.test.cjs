// Actual settings UI, local synthetic API. No external login or user credentials.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const assert=require('assert'),fs=require('fs'),path=require('path'),http=require('http');
const {execFileSync}=require('child_process');
const root=path.resolve(__dirname,'..'),output=env.outputDir('bilibili-auth-ui');
const token='bilibili-ui-fixture-token',sid='a'.repeat(32);
const qr=execFileSync(env.pythonExe(),['-c',"import mw_paths,bilibili_auth; print(bilibili_auth._qr_image('https://account.bilibili.com/h5/account-h5/auth/scan-web?key=synthetic-ui-fixture-not-a-real-login'))"],{cwd:root,encoding:'utf8'}).trim();
let browser,server,origin,configured=false,pollState='waiting',startDelay=0,posts=[];
const errors=[],external=[];
function reply(res,body,code=200){res.writeHead(code,{'Content-Type':'application/json;charset=utf-8'});res.end(JSON.stringify(body));}
function status(){return {configured,verified:false,status:configured?'已保存登录，请检查是否有效':'未登录；公开信息可直接读取'};}
(async()=>{
  server=http.createServer((req,res)=>{
    const route=new URL(req.url,origin||'http://127.0.0.1').pathname;
    if(route.startsWith('/api/')){
      if(req.headers['x-workbench-token']!==token)return reply(res,{error:'unauthorized'},401);
      if(route==='/api/bilibili-auth'){
        if(req.method==='GET')return reply(res,status());
        let raw='';req.on('data',chunk=>raw+=chunk);req.on('end',()=>{
          const body=JSON.parse(raw);posts.push(body);
          if(body.action==='start')return setTimeout(()=>reply(res,{session_id:sid,qr_image:qr,state:'waiting',status:'请用 B 站客户端扫码并确认登录'}),startDelay);
          if(body.action==='poll'){if(pollState==='complete')configured=true;return reply(res,{state:pollState,verified:false,status:{waiting:'等待扫码',complete:'扫码完成，登录凭据已加密保存；可点击“检查登录”验证',expired:'二维码已过期，原登录状态保持'}[pollState]});}
          if(body.action==='logout')configured=false;
          if(body.action==='check')return reply(res,{...status(),verified:true,logged_in:configured,status:configured?'登录有效':'未登录'});
          return reply(res,status());
        });return;
      }
      if(route==='/api/bootstrap')return reply(res,{providers:[{id:'fixture',label:'Fixture',configured:true,model:'fixture-model',models:[]}],projects:[],default_provider:'fixture',default_model:'fixture-model',default_mode:'full'});
      if(route==='/api/plugins')return reply(res,{plugins:[],notes:[]});
      if(route==='/api/extensions')return reply(res,{plugins:[]});
      if(route==='/api/tool-services')return reply(res,{revision:0,services:[{id:'deepseek',enabled:false,configured:false,status:'未配置'}]});
      if(route==='/api/theme')return reply(res,{accent:'#005fb8'});
      if(route==='/api/ping')return reply(res,{ok:true});
      return reply(res,{});
    }
    const filename=route==='/'?'index.html':route.slice(1),candidate=path.resolve(root,'static',filename);
    if(!candidate.startsWith(path.join(root,'static')+path.sep)||!fs.existsSync(candidate)){res.writeHead(404);return res.end();}
    res.writeHead(200,{'Content-Type':filename.endsWith('.js')?'text/javascript':filename.endsWith('.css')?'text/css':filename.endsWith('.png')?'image/png':'text/html'});res.end(fs.readFileSync(candidate));
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));origin='http://127.0.0.1:'+server.address().port;
  browser=await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true});
  const page=await browser.newPage({viewport:{width:1280,height:1000}});page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',route=>{if(!route.request().url().startsWith(origin+'/')){external.push(route.request().url());return route.abort();}return route.continue();});
  await page.goto(origin+'/#token='+token);await page.waitForFunction(()=>document.getElementById('selectedModelName').textContent==='fixture-model');
  await env.menuClick(page,'#openPlugins');await page.locator('#connectionsTab').click();
  assert(await page.locator('#bilibiliLogin').isHidden());
  await page.locator('#bilibiliConnection > summary').click();
  await page.waitForFunction(()=>document.getElementById('bilibiliAuthStatus').textContent.includes('未登录'));
  await page.locator('#bilibiliLogin').click();await page.locator('#bilibiliQrPanel').waitFor({state:'visible'});
  assert((await page.locator('#bilibiliQrImage').getAttribute('src')).startsWith('data:image/png;base64,'));
  assert(await page.locator('#bilibiliCheck').isDisabled());
  await page.locator('.bilibili-auth-settings').scrollIntoViewIfNeeded();
  assert(await page.locator('#bilibiliCancel').isVisible());
  assert(await page.locator('#bilibiliQrImage').evaluate(img=>img.naturalWidth>200));
  await page.screenshot({path:path.join(output,'qr-card.png')});
  await page.locator('#bilibiliCancel').click();await page.locator('#bilibiliQrPanel').waitFor({state:'hidden'});
  assert(!await page.locator('#bilibiliQrImage').getAttribute('src'));assert(posts.some(p=>p.action==='cancel'));
  pollState='complete';await page.locator('#bilibiliLogin').click();await page.waitForFunction(()=>document.getElementById('bilibiliAuthStatus').textContent.includes('扫码完成'));
  assert(await page.locator('#bilibiliQrPanel').isHidden());await page.locator('#bilibiliCheck').click();await page.waitForFunction(()=>document.getElementById('bilibiliAuthStatus').textContent==='登录有效');
  pollState='expired';await page.locator('#bilibiliLogin').click();await page.waitForFunction(()=>document.getElementById('bilibiliAuthStatus').textContent.includes('已过期'));assert(configured);
  await page.locator('#bilibiliLogout').click();await page.waitForFunction(()=>document.getElementById('bilibiliAuthStatus').textContent.includes('未登录'));assert(!configured);
  startDelay=250;const cancellations=posts.filter(p=>p.action==='cancel').length;await page.locator('#bilibiliLogin').click();await page.evaluate(()=>document.getElementById('pluginsDialog').close());
  await page.waitForFunction(()=>document.getElementById('bilibiliQrPanel').hidden);await new Promise(resolve=>setTimeout(resolve,450));
  assert(posts.filter(p=>p.action==='cancel').length>cancellations);assert(!await page.locator('#bilibiliQrImage').getAttribute('src'));
  assert.deepEqual(errors,[]);assert.deepEqual(external,[]);assert(posts.every(p=>!('cookie' in p)&&!('SESSDATA' in p)));
  fs.writeFileSync(path.join(output,'result.json'),JSON.stringify({passed:true,checks:['local QR','cancel','success','check','expiry preserves login','logout','close during start'],errors,external},null,2));
  console.log('PASS bilibili auth UI (7 checks)');
})().catch(e=>{console.error(e);process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();if(server)await new Promise(resolve=>server.close(resolve));});
