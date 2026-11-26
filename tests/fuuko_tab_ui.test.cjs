// 风子工作台 tab mode: a stand-in hub page on 127.0.0.1:17800 embeds the workbench /t/<token>/ entry in an
// iframe (as Fuuko does). Checks that CSP allows the hub, the page authenticates from its path, and other
// origins may not frame it. Skips when port 17800 is taken (e.g. the real Fuuko is running).
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),os=require('os'),path=require('path'),cp=require('child_process'),http=require('http'),assert=require('assert');
const root=path.resolve(__dirname,'..'),data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-fuuko-tab-')),output=env.outputDir('fuuko-tab');
const delay=ms=>new Promise(r=>setTimeout(r,ms));let server,browser,hub,other,session;const errors=[];
function listen(srv,port){return new Promise((resolve,reject)=>{srv.once('error',reject);srv.listen(port,'127.0.0.1',()=>resolve(srv.address().port));});}
async function main(){
  hub=http.createServer((req,res)=>{res.setHeader('Content-Type','text/html; charset=utf-8');res.end(`<!doctype html><title>hub</title><iframe id="tab" style="width:1200px;height:800px;border:0" src="${hub.target}"></iframe>`);});
  try{await listen(hub,17800);}catch(e){console.log('fuuko_tab_ui SKIP: port 17800 in use ('+e.code+')');hub=null;return;}
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'api_fixture',label:'Synthetic API',protocol:'anthropic',base_url:'https://synthetic.invalid',model:'fixture-model',auth:{mode:'none'},models:['fixture-model']}]}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false}));
  const runtime=path.join(data,'fuuko','runtime.json');
  server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--idle-seconds','0','--runtime-file',runtime],{windowsHide:true,stdio:['ignore','ignore','pipe']});let stderr='';server.stderr.on('data',c=>stderr+=c);
  let record;for(let i=0;i<100&&!record;i++){try{record=JSON.parse(fs.readFileSync(runtime,'utf8'));}catch{await delay(100);}}assert(record,'runtime file: '+stderr);
  session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));
  assert.equal(record.app,'model');assert.match(record.url,/^http:\/\/127\.0\.0\.1:\d+\/t\/[A-Za-z0-9_-]{20,}\/$/);
  hub.target=record.url;
  // Another local origin (not the hub) must not be able to frame it.
  other=http.createServer((req,res)=>{res.setHeader('Content-Type','text/html; charset=utf-8');res.end(`<iframe id="tab" src="${record.url}"></iframe>`);});const otherPort=await listen(other,0);
  browser=await chromium.launch({channel:'msedge',headless:true});const page=await browser.newPage({viewport:{width:1280,height:860}});page.on('pageerror',e=>errors.push(e.message));
  await page.goto('http://127.0.0.1:17800/');
  const frame=await (await page.waitForSelector('#tab')).contentFrame();
  await frame.waitForFunction(()=>typeof state==='object'&&state.connected===true,null,{timeout:20000});
  assert.equal(await frame.evaluate(()=>typeof token==='string'&&token.length>20),true,'token read from the /t/<token>/ path');
  await delay(800);await page.screenshot({path:path.join(output,'fuuko-tab.png')});
  const blocked=await browser.newPage();const frameErrors=[];blocked.on('console',m=>frameErrors.push(m.text()));
  await blocked.goto('http://127.0.0.1:'+otherPort+'/');await delay(1500);
  const loaded=await (await blocked.$('#tab')).contentFrame();
  assert(!loaded||await loaded.evaluate(()=>typeof state==='undefined').catch(()=>true),'a non-hub origin must not get a working frame');
  assert.deepEqual(errors,[]);console.log('fuuko_tab_ui OK: '+output);
}
main().catch(e=>{console.error(e);process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();for(const s of [hub,other])if(s)s.close();
  if(server&&session){try{await fetch('http://127.0.0.1:'+session.port+'/api/shutdown',{method:'POST',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:'{}'});}catch{}for(let i=0;i<30&&server.exitCode===null;i++)await delay(100);}
  if(server&&server.exitCode===null)server.kill();await delay(200);
  const r=path.resolve(data),tmp=path.resolve(os.tmpdir())+path.sep;if(r.startsWith(tmp)&&path.basename(r).startsWith('mw-fuuko-tab-'))fs.rmSync(r,{recursive:true,force:true});});
