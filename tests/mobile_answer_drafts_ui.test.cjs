'use strict';
// Exercise the Workstation client against an in-memory bridge.
const {chromium}=require('./browser_env.cjs').loadPlaywright();
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const root=path.resolve(__dirname,'..'),out=process.env.MW_UI_EVIDENCE_DIR;
const png='data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=';
async function snap(page,name){
  if(out){fs.mkdirSync(out,{recursive:true});await page.screenshot({path:path.join(out,name+'.png')})}
}
const pageOptions={hasTouch:true,isMobile:true,viewport:{width:360,height:740},reducedMotion:'reduce',serviceWorkers:'block'};
async function workstation(browser){
  const web=path.join(root,'mobile_remote/web'),page=await browser.newPage({...pageOptions,userAgent:'Android MWRemote/1.6.1'});
  const boot={version:'0.7.3',remote_version:'1.11.0',projects:[{id:'p',name:'图像审核'}],
    providers:[{id:'a',kind:'cli',configured:true,supports_input:true,models:['first']},{id:'b',configured:true,models:['second']}]};
  const chat={id:'c',project_id:'p',title:'选择图片',provider:'a',model:'first',effort:'high',messages:[]};
  const events=[],posts=[],files=[],errors=[];
  let active=false,remoteDraft=null,instance='first',replaying=false;
  const cursors=[];
  const ask=(id,args)=>events.push({type:'tool',call_id:id,name:'ask_user',status:'waiting',arguments:args});
  page.on('pageerror',e=>errors.push(e.message));page.setDefaultTimeout(6000);
  await page.route('**/*',async route=>{
    const req=route.request(),url=new URL(req.url()),f=url.pathname.slice(4);
    const reply=json=>route.fulfill({json});
    if(url.origin!=='https://mw.test')return route.abort();
    if(!f.startsWith('api/'))return route.fulfill({path:path.join(web,f||'index.html')});
    if(f==='api/bootstrap')return reply(boot);
    if(f.startsWith('api/chats'))return reply({chats:[chat]});
    if(f==='api/runs/active')return reply({runs:active?[{id:chat.id,run_id:'r'}]:[]});
    if(f==='api/chat')return reply({chat,active_run_id:active?'r':null});
    if(f==='api/effort')return reply({mode:'level',options:[{value:'high'},{value:'low'}]});
    if(f==='api/question/draft'){remoteDraft=req.postDataJSON();return reply({ok:true})}
    if(f==='api/run'){
      const after=Number(url.searchParams.get('after'));cursors.push(after);
      return reply({status:'running',instance_id:instance,replaying,question_draft:after?undefined:remoteDraft,
        events:replaying?[]:events.slice(after),next:replaying?after:events.length});
    }
    if(f==='api/run/input'){
      const body=req.postDataJSON();posts.push(body);
      const ack={type:'input',id:'n'+posts.length,kind:'answer',text:body.text,question_id:body.call_id};
      events.push(ack);return reply(ack);
    }
    if(f==='api/file'){
      const q=Object.fromEntries(url.searchParams);files.push(q);
      return reply({path:q.path,name:'one.png',kind:'image',data_url:png,size:80});
    }
    if(f==='api/send'){posts.push(req.postDataJSON());return reply({run_id:'end'})}
    return route.fulfill({status:400,json:{error:'unexpected '+f}});
  });
  const el=s=>page.locator(s), tap=s=>el(s).tap(),answer=(i)=>tap('.question-option[data-index="'+i+'"]');
  const checkPage=async()=>{
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth &&
      ['composer','runPanel','choices'].every(id=>{const n=document.getElementById(id);return n.scrollWidth<=n.clientWidth+1})));
  };
  try{
    await page.goto('https://mw.test/mw/#token=fixture');
    await tap('[data-chat-id="c"]');await el('#chatMeta:enabled').waitFor();
    await el('#prompt').fill('这是独立的未发草稿');
    chat.provider='b';chat.model='second';chat.effort='low';
    await page.reload();await el('#chatMeta:enabled').waitFor();await el('#effortText').getByText('高').waitFor();
    assert((await el('#chatMeta').innerText()).includes('first'));assert.equal(await el('#prompt').inputValue(),'这是独立的未发草稿');
    boot.providers[0].configured=false;
    await page.reload();await el('#composerHint').getByText(/不可用/).waitFor();assert(await el('#send').isDisabled());
    boot.providers[0].configured=true;active=true;
    chat.provider='a';chat.model='first';chat.effort='high';
    ask('q1',{question:'挑选可用于封面的版本',options:['春, 夏','秋','冬'],multi_select:true,allow_custom:true,required:true,
      question_files:[{image:true,name:'one.png',path:'art/one.png',option_index:0}],option_details:[{description:'暖色系'}]});
    await page.reload();await el('#questionCustom').waitFor();assert(await el('#send').isDisabled());
    const saved=page.waitForResponse(r=>r.url().includes('api/question/draft')&&r.request().postDataJSON().custom==='补充想法');
    await answer(0);await answer(2);await el('#questionCustom').fill('补充想法');
    await tap('.question-file');await el('#viewerBody img').waitFor();
    assert.deepEqual(files[0],{chat_id:'c',path:'art/one.png',run_id:'r',question_id:'q1'});
    await tap('#viewerBack');
    await saved;
    assert.deepEqual(remoteDraft,{run_id:'r',question_id:'q1',selections:['春, 夏','冬'],custom:'补充想法'});
    await page.evaluate(()=>localStorage.removeItem('mw-remote-v1:questionAnswers'));
    await page.reload();await el('#questionCustom').waitFor();
    assert.equal(await el('#questionCustom').inputValue(),'补充想法');
    assert.equal(await el('.question-option[aria-pressed="true"]').count(),2);
    await checkPage();await snap(page,'remote-question');
    await page.setViewportSize({width:320,height:380});await checkPage();await page.setViewportSize(pageOptions.viewport);
    assert.equal(posts.length,0);
    // An unsynced edit survives immediate reload and takes precedence over the earlier server draft.
    await el('#questionCustom').fill('刚刚修改');await page.reload();await el('#questionCustom').waitFor();
    assert.equal(await el('#questionCustom').inputValue(),'刚刚修改');
    instance='replacement';replaying=true;
    const refresh=()=>el('#sync').evaluate(n=>n.click());
    await refresh();await el('#runStatus').getByText(/恢复任务/).waitFor();assert(await el('#send').isDisabled());
    replaying=false;await refresh();await el('#send:enabled').waitFor();
    assert.equal(cursors.at(-1),0);assert.equal(await el('#questionCustom').inputValue(),'刚刚修改');
    assert.equal(await el('.question-option[aria-pressed="true"]').count(),2);
    assert.equal(posts.length,0);
    await page.evaluate(()=>{const b=document.getElementById('send');b.click();b.click()});
    await el('#send:disabled').waitFor();await page.waitForFunction(()=>document.getElementById('runStatus').innerText.includes('已提交'));
    assert.deepEqual(posts,[{run_id:'r',call_id:'q1',selections:['春, 夏','冬'],custom:'刚刚修改',text:'春, 夏, 冬, 刚刚修改'}]);
    await page.reload();await el('#questionCustom').waitFor();assert(await el('#send').isDisabled());
    events.push({...events[0],status:'complete',result:{ok:true,result:{answer:posts[0].text}}});
    ask('q2',{question:'这轮要改配色吗？',options:['要','不要'],multi_select:false,allow_custom:false,required:false});
    await page.reload();await el('.question-skip').waitFor();
    assert(await el('#questionCustom').isHidden());await answer(0);await answer(1);
    assert.equal(await el('.question-option[aria-pressed="true"]').count(),1);
    await tap('.question-skip');await page.waitForFunction(()=>document.getElementById('runStatus').innerText.includes('已提交'));
    assert.deepEqual(posts[1],{run_id:'r',call_id:'q2',selections:[],custom:'',text:'',skipped:true});
    active=false;await page.reload();await el('#chatMeta:enabled').waitFor();
    assert.equal(await el('#prompt').inputValue(),'这是独立的未发草稿');
    await tap('#sendGuard');await el('#prompt').press('Enter');
    await page.evaluate(()=>{
      const n=document.getElementById('prompt');
      n.dispatchEvent(new CompositionEvent('compositionstart'));
      n.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',ctrlKey:true,bubbles:true}));
      n.dispatchEvent(new CompositionEvent('compositionend'));
    });
    let confirms=0;page.on('dialog',d=>{confirms++;d.dismiss()});await tap('#send');
    assert.equal(confirms,1);assert.equal(posts.length,2);
    await el('#prompt').press('Control+Enter');await page.waitForFunction(()=>document.getElementById('prompt').value==='');
    assert.equal(posts.length,3);assert.equal(posts[2].model,'first');assert.equal(posts[2].effort,'high');
    assert.deepEqual(errors,[]);
    console.log('PASS Workstation choices, files, independent draft, reload, duplicate prevention, skip, unavailable route and IME');
  } finally {if(errors.length)console.error(errors);await page.close()}
}
(async()=>{
  const browser=await chromium.launch({channel:'chrome',headless:true});
  try{await workstation(browser)}finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
