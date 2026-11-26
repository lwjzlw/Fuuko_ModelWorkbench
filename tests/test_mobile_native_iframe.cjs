/* Production Java-generated wrapper in real Chromium; raw native calls are a synthetic port. */
const fs=require('fs'),path=require('path'),http=require('http'),assert=require('assert');
const {chromium}=require('./browser_env.cjs').loadPlaywright();
const root=path.resolve(__dirname,'..'),out=path.join(root,'work/runtime-repair-20261116/android');
const script=fs.readFileSync(path.join(out,'native-wrapper-fixture.js'),'utf8');
const report={passed:false,checks:[],limitation:'Chromium synthetic native port; actual Android instrumentation is separate.'};
let server,browser;
(async()=>{
 server=http.createServer((req,res)=>{res.setHeader('Content-Type','text/html; charset=utf-8');res.end('<!doctype html><html><body><h1>MW native bridge isolation</h1></body></html>');});
 await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
 browser=await chromium.launch({headless:true,channel:'msedge'});const context=await browser.newContext();
 const actions=[];await context.exposeFunction('nativeAccepted',(method,args)=>actions.push({method,args}));
 await context.addInitScript(({capability})=>{
  const invoke=(method,key,...args)=>{if(key!==capability)return method==='notificationStatus'?'{}':null;window.nativeAccepted(method,args);return method==='notificationStatus'?'{"granted":true,"mode":"active"}':null;};
  Object.defineProperty(window,'__MWNativePort',{value:Object.fromEntries(['setToken','setActive','setWatchMode','notificationStatus','requestNotifications','openFile','testNotification'].map(name=>[name,(...args)=>invoke(name,...args)]))});
 },{capability:'b'.repeat(64)});
 const page=await context.newPage();page.on('pageerror',error=>{report.pageErrors=report.pageErrors||[];report.pageErrors.push(error.message);});await page.goto(`http://127.0.0.1:${server.address().port}/mw/`);
 await page.evaluate(script);await page.evaluate(()=>{MWNative.setToken('synthetic-main');MWNative.setActive('[]');window.childResults=[];addEventListener('message',event=>childResults.push(event.data));});
 await page.waitForTimeout(50);assert.equal(actions.length,2);assert.equal(actions[0].method,'setToken');
 await page.evaluate(()=>{
  const iframe=document.createElement('iframe');iframe.setAttribute('sandbox','allow-scripts allow-popups allow-popups-to-escape-sandbox allow-forms allow-modals');
  iframe.srcdoc=`<script>setTimeout(()=>{const result={raw:!!window.__MWNativePort};try{parent.MWNative.setToken('evil-parent');result.parent='accessible'}catch(e){result.parent='blocked'};
  __MWNativePort.setToken('wrong','evil');__MWNativePort.setActive('wrong','[]');__MWNativePort.setWatchMode('wrong','always');
  __MWNativePort.requestNotifications('wrong');__MWNativePort.openFile('wrong','https://remote.example.invalid/mw/api/file/view/fake/a.pdf','a.pdf','application/pdf','pdf');__MWNativePort.testNotification('wrong');
  result.denied=__MWNativePort.notificationStatus('wrong')==='{}';parent.postMessage(result,'*');},100);<\/script>`;
  document.body.append(iframe);
 });
 try{await page.waitForFunction(()=>childResults.length===1,{},{timeout:8000});}
 catch(error){report.frames=await Promise.all(page.frames().map(f=>f.evaluate(()=>({url:location.href,raw:typeof __MWNativePort,body:document.body.innerHTML})).catch(e=>({error:e.message}))));throw error;}
 const child=await page.evaluate(()=>childResults[0]);assert.deepEqual(child,{raw:true,parent:'blocked',denied:true});
 assert.equal(actions.length,2,'iframe triggered native action');
 report.checks.push('Trusted main wrapper accepts expected operations and dispatches readiness');
 report.checks.push('Sandbox iframe cannot access parent wrapper; all seven raw methods reject an unknown capability');
 await page.screenshot({path:path.join(out,'native-iframe-chromium.png'),fullPage:true});
 report.passed=true;report.actions=actions.map(a=>a.method);report.frame=child;
})().catch(error=>{report.error=error.stack;process.exitCode=1;}).finally(async()=>{
 fs.writeFileSync(path.join(out,'native-iframe-chromium.json'),JSON.stringify(report,null,2));
 if(browser)await browser.close();if(server)await new Promise(resolve=>server.close(resolve));console.log(JSON.stringify(report,null,2));
});
