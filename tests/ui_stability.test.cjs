// UI stability audit/regression: real server + Edge, synthetic long history and a streaming run.
// Measures layout shift, destruction of pre-existing DOM during a run, visibility flicker, scroll jumps,
// preserved <details> state, animation replays and panel overlap; saves screenshots + metrics.json.
// UI_STABILITY_BASELINE=1 → report only (no assertions).
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),os=require('os'),path=require('path'),cp=require('child_process'),assert=require('assert');
const root=path.resolve(__dirname,'..'),data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-ui-stability-')),output=env.outputDir('ui-stability');
const baselineOnly=process.env.UI_STABILITY_BASELINE==='1';
const delay=ms=>new Promise(r=>setTimeout(r,ms));let server,browser,session,base;const errors=[];
async function api(route,body){const r=await fetch(base+route,{method:body===undefined?'GET':'POST',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});const j=await r.json();assert.equal(r.status,200,JSON.stringify(j));return j;}
const INIT=()=>{
  const describe=n=>{if(!n||n.nodeType!==1)return String(n&&n.nodeName);const own=(n.id?'#'+n.id:'')+([...n.classList].slice(0,2).map(c=>'.'+c).join(''));const anchor=n.closest('[id]');return n.tagName.toLowerCase()+own+(anchor&&anchor!==n?' in #'+anchor.id:'');};
  const A=window.__audit={phase:'load',shifts:[],flips:{},churn:{},marks:new WeakSet(),describe};
  new PerformanceObserver(list=>{for(const e of list.getEntries())A.shifts.push({phase:A.phase,value:e.value,input:e.hadRecentInput,sources:(e.sources||[]).map(s=>describe(s.node))});}).observe({type:'layout-shift',buffered:true});
  A.markRegion=sel=>{const r=document.querySelector(sel);if(!r)return 0;let n=0;for(const e of [r,...r.querySelectorAll('*')]){A.marks.add(e);n++;}return n;};
  A.watch=(name,sel,skip)=>{const r=document.querySelector(sel);if(!r)return;A.churn[name]={removed:0,samples:[],nodes:new Set()};new MutationObserver(ms=>{if(A.phase!=='run')return;for(const m of ms)for(const n of m.removedNodes){if(n.nodeType!==1||!A.marks.has(n))continue;if(skip&&skip(m.target))continue;if(m.target.nodeType===1&&getComputedStyle(m.target).display==='none')continue;A.churn[name].nodes.add(n);if(A.churn[name].samples.length<8)A.churn[name].samples.push(describe(n)+' ← '+describe(m.target));}}).observe(r,{childList:true,subtree:true});};
  A.flip=(id)=>{const e=document.getElementById(id);if(!e)return;A.flips[id]={changes:0,last:e.hidden};new MutationObserver(()=>{if(e.hidden!==A.flips[id].last){A.flips[id].changes++;A.flips[id].last=e.hidden;}}).observe(e,{attributes:true,attributeFilter:['hidden']});};
};
async function main(){
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'api_fixture',label:'Synthetic API',protocol:'anthropic',base_url:'https://synthetic.invalid',model:'fixture-model',auth:{mode:'none'},models:['fixture-model']},{id:'claude_fixture',label:'Synthetic CLI',protocol:'cli_claude',api_source_id:'api_fixture',cli_api_protocol:'anthropic',base_url:'https://synthetic.invalid',auth:{mode:'bearer'},model:'fixture-model'}]}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false}));
  fs.writeFileSync(path.join(data,'settings.json'),JSON.stringify({default_provider:'claude_fixture',default_model:'fixture-model'}));
  const seeded=cp.spawnSync(env.pythonExe(),['-B',path.join(__dirname,'ui_stability_seed.py'),data],{encoding:'utf8',env:{...process.env,PYTHONIOENCODING:'utf-8'}});assert.equal(seeded.status,0,seeded.stderr);
  const seed=JSON.parse(seeded.stdout.trim().split('\n').pop());
  server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--worker',path.join(__dirname,'ui_stability_fake_worker.py'),'--idle-seconds','0'],{windowsHide:true,stdio:['ignore','ignore','pipe']});let stderr='';server.stderr.on('data',c=>stderr+=c);
  for(let i=0;i<100;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await delay(100);}assert(session,stderr);base='http://127.0.0.1:'+session.port;
  browser=await chromium.launch({channel:'msedge',headless:true});
  const context=await browser.newContext({viewport:{width:1440,height:900}});await context.addInitScript(INIT);
  const page=await context.newPage();page.setDefaultTimeout(20000);page.on('pageerror',e=>errors.push(e.message));
  const metrics={};
  await page.goto(base+'/#token='+session.token+'&chat='+seed.long_chat);await page.waitForFunction(id=>state.chat?.id===id&&document.querySelectorAll('#messageList .message').length>10,seed.long_chat);
  await delay(2500);await page.screenshot({path:path.join(output,'1440-load.png')});
  metrics.load_cls=await page.evaluate(()=>__audit.shifts.filter(s=>!s.input).reduce((a,s)=>a+s.value,0));
  metrics.load_shift_sources=await page.evaluate(()=>__audit.shifts.filter(s=>!s.input).sort((a,b)=>b.value-a.value).slice(0,5).map(x=>x.value.toFixed(4)+' '+x.sources.join(' | ')));
  // State the user set up before the run: open tool log + one card in an earlier answer, open process notes, scroll to the middle.
  const prepared=await page.evaluate(()=>{
    const msgs=[...document.querySelectorAll('#messageList .message.assistant')],target=msgs[Math.floor(msgs.length/2)];
    const tools=target?.querySelector('.tool-details');if(tools)tools.open=true;const entry=target?.querySelector('.tool-entry');if(entry)entry.open=true;
    const proc=target?.querySelector('.process-details');if(proc)proc.open=true;
    window.__kept={tools,entry,proc};
    const area=document.getElementById('messagesScroll');target?.scrollIntoView({block:'center'});
    return {tools:!!tools,entry:!!entry,proc:!!proc,scrollTop:area.scrollTop,scrollHeight:area.scrollHeight};});
  metrics.prepared=prepared;
  await page.evaluate(()=>{const A=__audit;for(const s of ['#sidebar','.topbar','.conversation-bar','.composer-area','#messageList'])A.markRegion(s);
    A.watch('sidebar','#sidebar');A.watch('topbar','.topbar');A.watch('conversation_bar','.conversation-bar');A.watch('composer','.composer-area');A.watch('history','#messageList');
    for(const id of ['goalStrip','currentWorkItem','draftStatus','runStatus','attachmentHint','chatLinks','errorBanner','chatRunChip'])A.flip(id);});
  // Start the run from the composer (as a user would), then scroll back up to the earlier answer.
  await page.locator('#promptInput').fill('开始合成运行，检查界面稳定性');await page.locator('#sendMessage').click();
  await page.evaluate(()=>{__audit.phase='run';});
  await page.waitForFunction(()=>state.runs.get(state.chat?.id)?.status==='running');
  // Scroll back up to the earlier answer with the mouse wheel, as a user would.
  const areaBox=await page.locator('#messagesScroll').boundingBox();await page.mouse.move(areaBox.x+areaBox.width/2,areaBox.y+areaBox.height/2);
  for(let i=0;i<40;i++){const top=await page.evaluate(()=>window.__kept.entry?.getBoundingClientRect().top??-1);if(top>areaBox.y+80&&top<areaBox.y+areaBox.height-120)break;await page.mouse.wheel(0,top<areaBox.y+80?-500:300);await delay(60);}
  await delay(400);await page.evaluate(()=>{window.__scrollSamples=[];window.__scrollTimer=setInterval(()=>__scrollSamples.push(document.getElementById('messagesScroll').scrollTop),150);});
  await delay(3500);await page.screenshot({path:path.join(output,'1440-running.png')});
  await page.waitForFunction(()=>!state.runs.has(state.chat?.id),null,{timeout:30000});await delay(800);
  metrics.run=await page.evaluate(()=>{clearInterval(window.__scrollTimer);const A=__audit;A.phase='after';const s=window.__scrollSamples,first=s[2]??s[0];
    let jumps=0;for(let i=3;i<s.length;i++)if(Math.abs(s[i]-s[i-1])>4)jumps++;
    return {cls:A.shifts.filter(x=>x.phase==='run'&&!x.input).reduce((a,x)=>a+x.value,0),
      top_shift_sources:A.shifts.filter(x=>x.phase==='run'&&!x.input).sort((a,b)=>b.value-a.value).slice(0,6).map(x=>x.value.toFixed(4)+' '+x.sources.join(' | ')),
      churn:Object.fromEntries(Object.entries(A.churn).map(([k,v])=>{const gone=[...v.nodes].filter(n=>!n.isConnected);return [k,{removed:gone.length,moved:v.nodes.size-gone.length,samples:gone.slice(0,6).map(n=>A.describe(n))}];})),flips:A.flips,scroll_jumps:jumps,scroll_drift:s.length?s[s.length-1]-first:0,
      kept:Object.fromEntries(Object.entries(window.__kept).map(([k,n])=>[k,n?{connected:n.isConnected,open:n.open}:null]))};});
  await page.screenshot({path:path.join(output,'1440-done.png')});
  // Work panel: toggling one node must not replay animations on nodes that were already visible.
  const trigger=page.locator('#openOrganization');
  if(await trigger.count()){await env.menuClick(page,'#openOrganization');await delay(2200);await page.screenshot({path:path.join(output,'1440-work-panel.png')});
    // Refreshing the map must reuse its nodes (no rebuild, no replayed animation).
    metrics.work_panel=await page.evaluate(async()=>{const before=[...document.querySelectorAll('#workPanel .map-node')];const menu=document.querySelector('#workPanel .work-more');menu.value='refresh';menu.dispatchEvent(new Event('change'));await new Promise(r=>setTimeout(r,900));
      return {nodes_before:before.length,surviving:before.filter(n=>n.isConnected).length};});
    // Drag the dock edge wider; the conversation is pushed, not covered.
    const dockHandle=page.locator('.resize-handle.resize-dock');
    if(await dockHandle.count()&&await dockHandle.isVisible()){const b=await dockHandle.boundingBox();await page.mouse.move(b.x+4,b.y+300);await page.mouse.down();await page.mouse.move(b.x-136,b.y+300,{steps:8});await page.mouse.up();await delay(600);
      metrics.dock_resize=await page.evaluate(()=>({dock:getComputedStyle(document.documentElement).getPropertyValue('--dock-width').trim(),panel:Math.round(document.getElementById('workPanel').getBoundingClientRect().width),
        mainRight:Math.round(document.querySelector('.main-shell').getBoundingClientRect().right),panelLeft:Math.round(document.getElementById('workPanel').getBoundingClientRect().left)}));
      metrics.dock_saved=(await api('/api/ui-layout')).layout;}
    // Opening a second right panel replaces the first instead of overlapping it.
    const memory=page.locator('#openMemories');if(await memory.count()&&!(await memory.isDisabled())){await env.menuClick(page,'#openMemories');await delay(600);
      metrics.panels=await page.evaluate(()=>{const r=id=>{const e=document.getElementById(id);if(!e||e.hidden)return null;const b=e.getBoundingClientRect();return {left:Math.round(b.left),right:Math.round(b.right),z:getComputedStyle(e).zIndex};};return {work:r('workPanel'),memory:r('memoryPanel'),delegation:r('delegationPanel')};});
      await page.screenshot({path:path.join(output,'1440-two-panels.png')});await page.locator('#closeMemories').click().catch(()=>{});await delay(300);}
    else await trigger.click().catch(()=>{});}
  // Drag the sidebar edge; the width survives a full page reload (saved server-side, applied before first paint).
  const sideHandle=page.locator('.resize-handle.resize-sidebar');
  if(await sideHandle.count()&&await sideHandle.isVisible()){const b=await sideHandle.boundingBox();await page.mouse.move(b.x+4,b.y+400);await page.mouse.down();await page.mouse.move(b.x+84,b.y+400,{steps:8});await page.mouse.up();await delay(600);
    metrics.sidebar_resize=await page.evaluate(()=>Math.round(document.getElementById('sidebar').getBoundingClientRect().width));
    await page.reload();await page.waitForFunction(()=>state.connected);
    metrics.sidebar_after_reload=await page.evaluate(()=>Math.round(document.getElementById('sidebar').getBoundingClientRect().width));
    await delay(1500);metrics.layout_cls_after_reload=await page.evaluate(()=>__audit.shifts.filter(s=>!s.input).reduce((a,s)=>a+s.value,0));
    metrics.reload_shift_sources=await page.evaluate(()=>__audit.shifts.filter(s=>!s.input).sort((a,b)=>b.value-a.value).slice(0,5).map(x=>x.value.toFixed(4)+' '+x.sources.join(' | ')));}
  for(const [w,h,name] of [[1920,1080,'1920'],[1280,800,'1280'],[1024,768,'1024'],[390,844,'390'],[364,700,'364']]){await page.setViewportSize({width:w,height:h});await delay(500);
    metrics['overflow_'+name]=await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth);await page.screenshot({path:path.join(output,name+'.png')});}
  metrics.errors=errors;fs.writeFileSync(path.join(output,'metrics.json'),JSON.stringify(metrics,null,2));
  console.log(JSON.stringify(metrics,null,1));
  if(!baselineOnly){
    assert(metrics.run.cls<0.05,'layout shift during a run: '+metrics.run.cls);
    for(const [k,v] of Object.entries(metrics.run.kept))if(v)assert(v.connected&&v.open,'state lost during run: '+k);
    assert.equal(metrics.run.scroll_jumps,0,'view jumped while the user was reading earlier messages');
    for(const id of ['goalStrip','currentWorkItem','draftStatus'])assert((metrics.run.flips[id]?.changes||0)<=1,id+' flickered '+metrics.run.flips[id]?.changes+' times');
    for(const k of ['sidebar','topbar','conversation_bar','composer'])assert((metrics.run.churn[k]?.removed||0)<=2,k+' rebuilt during run: '+JSON.stringify(metrics.run.churn[k]));
    assert((metrics.run.churn.history?.removed||0)<=2,'earlier messages were rebuilt during the run: '+JSON.stringify(metrics.run.churn.history));
    if(metrics.dock_resize){assert(parseInt(metrics.dock_resize.dock,10)>=550,'dock drag: '+JSON.stringify(metrics.dock_resize));assert(metrics.dock_resize.mainRight<=metrics.dock_resize.panelLeft+1,'dock covers the conversation');assert.equal(metrics.dock_saved.dock_width,parseInt(metrics.dock_resize.dock,10));}
    if(metrics.work_panel?.nodes_before)assert.equal(metrics.work_panel.surviving,metrics.work_panel.nodes_before,'work map rebuilt on refresh');
    if(metrics.panels){assert(!(metrics.panels.work&&metrics.panels.memory),'two right panels open at once');}
    if(metrics.sidebar_resize){assert(metrics.sidebar_resize>=330,'sidebar drag: '+metrics.sidebar_resize);assert.equal(metrics.sidebar_after_reload,metrics.sidebar_resize,'sidebar width restored after reload');}
    for(const w of ['1920','1280','1024','390','364'])assert(metrics['overflow_'+w]<=1,'horizontal overflow at '+w);
    assert.deepEqual(errors,[]);
  }
  console.log('ui_stability '+(baselineOnly?'BASELINE':'OK')+': '+output);
}
main().catch(e=>{console.error(e);process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();if(server){try{await api('/api/shutdown',{});}catch{}for(let i=0;i<30&&server.exitCode===null;i++)await delay(100);if(server.exitCode===null)server.kill();await delay(200);}const r=path.resolve(data),tmp=path.resolve(os.tmpdir())+path.sep;if(r.startsWith(tmp)&&path.basename(r).startsWith('mw-ui-stability-'))fs.rmSync(r,{recursive:true,force:true});});
