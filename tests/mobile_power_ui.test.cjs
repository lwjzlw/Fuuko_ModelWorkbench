// Synthetic timers and browser requests against the real foreground client. No live gateway.
'use strict';
const {chromium}=require('./browser_env.cjs').loadPlaywright();
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const web=path.join(__dirname,'../mobile_remote/web');
const hook=`
  window.probe = {
    idle:()=>!state.syncing,
    interval:()=>timerMap.get(state.timer)?.ms || null,
    next:()=>{const fn=timerMap.get(state.timer).fn;clearTimeout(state.timer);return fn()},
    poll:()=>sync(),
    run:value=>{state.run=value?{status:'running'}:null;schedule()},
    quota:()=>{state.view='settings';state.settingsTab='quota';state.quotaPending.add('test');quotaPolling();},
    quotaOn:()=>!!state.quotaPoll,
    emptyQuota:()=>{state.quotaPending.clear();state.view='chat'},
    choose:()=>chooseChat('fixture'),
    reset:()=>resetConnection('different'),
    readRun:()=>api('api/run?id=test&after=0'),
    aborted:async()=>{
      const old=window.fetch;
      window.fetch=async()=>({ok:true,status:200,json:async()=>{throw new DOMException('aborted','AbortError')}});
      try{await api('api/chat?id=fixture')}catch(e){return errorText(e)}finally{window.fetch=old}
    },
    send:()=>api('api/send',{chat_id:'fixture',text:'fixture'})
  };
`;
(async()=>{
  const browser=await chromium.launch({channel:'chrome',headless:true});
  try{
    const page=await browser.newPage({userAgent:'Android MWRemote/1.4.3',serviceWorkers:'block',offline:true});
    const errors=[],calls=[],posts=[],headers=[],refs=[],revision='a'.repeat(64);
    let failure=0,active=false;
    page.on('pageerror',e=>errors.push(e.message));
    await page.addInitScript(()=>{
      const set=window.setTimeout.bind(window),clear=window.clearTimeout.bind(window);
      window.timerMap=new Map();
      window.setTimeout=(fn,ms,...args)=>{
        const id=set(fn,ms,...args);
        timerMap.set(id,{fn,ms});return id;
      };
      window.clearTimeout=id=>{timerMap.delete(id);clear(id)};
    });
    await page.route('**/*',route=>{
      const req=route.request(),url=new URL(req.url()),name=url.pathname.slice(4)||'index.html';
      if(url.origin!=='https://mw.invalid'||!url.pathname.startsWith('/mw/'))return route.abort();
      if(name==='app.js'){
        const js=fs.readFileSync(path.join(web,name),'utf8');
        return route.fulfill({contentType:'application/javascript',body:js.replace('if (state.token) sync(true);',hook+'if (state.token) sync(true);')});
      }
      if(!name.startsWith('api/'))return route.fulfill({path:path.join(web,name)});
      if(req.method()==='POST'){
        posts.push(name);return route.fulfill({json:{accepted:true}});
      }
      calls.push(name);
      if(failure)return route.fulfill({status:failure,json:{error:'fixture'}});
      if(['api/run','api/chat','api/tool'].includes(name))headers.push(req.headers());
      if(name==='api/chat'){
        if(req.headers()['x-mw-chat-revision']===revision)return route.fulfill({json:{unchanged:true,active_run_id:null}});
        const tool=id=>({name:'other',status:'complete',call_id:id,result:'preview',remote_detail:'ref-'+id});
        return route.fulfill({json:{chat:{id:'fixture',title:'Test',remote_revision:revision,
          messages:[{id:'m',role:'assistant',content:'ok',tools:[tool('one'),tool('two')]}]}}});
      }
      if(name==='api/tool'){
        refs.push(url.searchParams.get('ref'));
        if(refs.at(-1)==='ref-two')return route.fulfill({status:410,json:{error:'expired'}});
        return route.fulfill({json:{tool:{call_id:'one',result:'full <img src=x> output'}}});
      }
      const fixtures={'api/bootstrap':{version:'test',projects:[],providers:[]},'api/chats/recent':{chats:[]},
        'api/runs/active':{runs:active?[{id:'other',title:'fixture'}]:[]}};
      return route.fulfill({json:fixtures[name]||{}});
    });
    const wait=()=>page.waitForFunction(()=>window.probe?.idle(),null,{timeout:3000});
    const interval=()=>page.evaluate(()=>probe.interval());
    const event=name=>page.evaluate(n=>window.dispatchEvent(new Event(n)),name);
    const next=()=>page.evaluate(()=>probe.next());
    const reads=()=>calls.filter(v=>v==='api/runs/active').length;
    await page.goto('https://mw.invalid/mw/#token=synthetic');
    await wait();assert.equal(reads(),1);assert.equal(await interval(),30000);
    active=true;await next();assert.equal(await interval(),5000);
    await page.evaluate(()=>probe.run(true));assert.equal(await interval(),1500);
    await page.evaluate(()=>probe.run(false));
    await page.evaluate(()=>probe.quota());assert(await page.evaluate(()=>probe.quotaOn()));
    const count=reads();
    const sent=await page.evaluate(async()=>{
      const request=probe.send();window.dispatchEvent(new Event('mw-pause'));
      await probe.poll();return await request;
    });
    assert(sent.accepted);assert.deepEqual(posts,['api/send']);assert.equal(await interval(),null);
    assert(!await page.evaluate(()=>probe.quotaOn()));assert.equal(reads(),count);
    await page.evaluate(()=>probe.emptyQuota());active=false;
    await event('mw-resume');await wait();assert.equal(reads(),count+1);assert.equal(await interval(),30000);
    failure=503;
    for(const ms of [15000,30000,60000,120000,120000]){await next();assert.equal(await interval(),ms)}
    failure=401;await next();assert.equal(await interval(),null);
    failure=0;await event('online');await wait();assert.equal(await interval(),30000);
    await event('offline');assert.equal(await interval(),null);
    await event('online');await wait();assert.equal(await interval(),30000);
    await event('pagehide');assert.equal(await interval(),null);
    await event('pageshow');await wait();assert.equal(await interval(),30000);
    assert.equal(await page.evaluate(()=>probe.aborted()),'连接超时');
    await page.evaluate(()=>probe.readRun());assert.equal(headers.at(-1)['x-mw-tool-preview'],'1');
    await page.evaluate(()=>probe.choose());await wait();
    assert.equal(headers.at(-1)['x-mw-tool-preview'],'1');assert(!headers.at(-1)['x-mw-chat-revision']);
    await next();assert.equal(headers.at(-1)['x-mw-chat-revision'],revision);
    await page.evaluate(()=>document.querySelectorAll('.tool-details,.tool-entry').forEach(el=>el.open=true));
    const buttons=page.locator('.remote-tool-detail button');
    await buttons.first().waitFor({state:'attached',timeout:2000});assert.deepEqual(refs,[]);
    await buttons.first().evaluate(b=>b.click());
    const full=page.locator('.remote-tool-detail pre');
    await full.waitFor({state:'attached',timeout:2000});
    assert((await full.textContent()).includes('full <img src=x> output'));assert.deepEqual(refs,['ref-one']);
    assert.equal(await full.locator('img').count(),0);assert(!headers.at(-1)['x-mw-tool-preview']);
    await next();assert.equal(await full.count(),1);
    assert(!/ref-one|remote_revision|full <img/.test(await page.evaluate(()=>localStorage.getItem('mw-remote-v1:cache'))));
    await buttons.first().evaluate(b=>b.click());
    await page.waitForFunction(()=>document.querySelector('.remote-tool-detail button')?.textContent.includes('已过期'),null,{timeout:2000});
    await buttons.first().evaluate(b=>b.click());await wait();assert(!headers.at(-1)['x-mw-chat-revision']);
    await page.evaluate(()=>{probe.reset();probe.choose()});await wait();
    assert(!headers.at(-1)['x-mw-chat-revision']);assert.equal(await full.count(),0);
    console.log('PASS abort during JSON, previews, revision, lazy tools, expiry, no persistent references, account switch');
    assert.deepEqual(errors,[]);
    console.log('PASS startup, idle, active, running, pause, quota, send, resume, 503 backoff, auth, offline and restored page');
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
