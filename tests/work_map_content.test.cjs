// Real desktop page and store with synthetic history, a large work tree and a long plan.
const assert=require('node:assert/strict');
const cp=require('node:child_process'),fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const root=path.resolve(__dirname,'..'),data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-map-content-'));
const output=env.outputDir('work-map-content'),delay=ms=>new Promise(r=>setTimeout(r,ms));
let browser,server,session,base;

async function inspect(width,seed){
  const h=seed.history,id=seed.nodes['工作台/界面/工作地图'],errors=[];
  const page=await browser.newPage({viewport:{width,height:width===390?844:900},serviceWorkers:'block'});
  page.setDefaultTimeout(10000);
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',route=>new URL(route.request().url()).origin===base?route.continue():route.abort());
  const shot=label=>page.screenshot({path:path.join(output,width+'-'+label+'.png'),animations:'disabled'});
  const card=page.locator('.map-node.selected:not(.leaving) .map-card');
  const history=page.locator('dialog.map-history');
  const entries=history.locator('.map-history-list .map-history-entry');
  const close=history.getByRole('button',{name:/关闭/}).first();
  const more=page.locator('.work-head select.work-more');
  const countVisibleNodes=async expected=>page.waitForFunction(n=>document.querySelectorAll(
    '.map-node:not(.leaving):is(.area,.goal)').length===n,expected);
  const noOverflow=async locator=>assert(await locator.evaluate(n=>{
    const b=n.getBoundingClientRect();return b.left>=-1&&b.right<=innerWidth+1&&n.scrollWidth<=n.clientWidth+1;
  }),'horizontal overflow at '+width+' in '+locator);
  async function findPlan(){
    await page.locator('#workPanel [aria-label="查找工作"]').click();
    const search=page.locator('dialog.map-picker input');
    await search.fill(h.marker);await search.press('Enter');
    await page.waitForFunction(key=>MWWorkMap.state.selected==='n:'+key,id);
    await card.waitFor();await delay(450);
  }
  async function checkHistory(project){
    await card.getByRole('button',{name:/记录/}).click();await history.waitFor();
    for(const [kind,label] of [['chats',/^对话/],['contributions',/^收尾/]]){
      const expected=project?h[kind][project]:Object.values(h[kind]).flat();
      const tab=history.locator('.map-history-tabs button').filter({hasText:label});
      await tab.click();
      // Wait for actual content rather than accepting the previous tab's row count.
      await page.waitForFunction(values=>{
        const rows=document.querySelectorAll('dialog.map-history .map-history-list .map-history-entry');
        return rows.length>0&&values.some(text=>rows[0].innerText.includes(text));
      },expected);
      const next=history.locator('.map-history-more');
      assert.equal(await entries.count(),Math.min(20,expected.length),'initial '+kind+' page');
      while(await entries.count()<expected.length){
        const before=await entries.count();
        await next.click();
        await page.waitForFunction(n=>document.querySelectorAll('dialog.map-history .map-history-entry').length>n,before);
      }
      const texts=await entries.allInnerTexts();
      assert.equal(texts.length,expected.length,'history count '+kind+' '+project);
      for(const title of expected)assert.equal(texts.filter(t=>t.includes(title)).length,1,'missing or repeated '+title);
      assert(await next.isHidden(),'last page must not offer more rows');
      await noOverflow(history);await noOverflow(history.locator('.map-history-list'));
      if(!project){
        await entries.last().scrollIntoViewIfNeeded();await shot('history-'+kind+'-last');
      }
    }
    await close.click();await history.waitFor({state:'hidden'});
  }
  try{
    await page.goto(base+'/#token='+session.token+'&chat='+seed.chats['做工作地图']);
    await page.waitForFunction(id=>typeof state!=='undefined'&&state.chat?.id===id,seed.chats['做工作地图']);
    await page.evaluate(()=>MWWorkMap.open());
    await page.waitForFunction(n=>MWWorkMap.state.data?.nodes.length===n,h.node_count);
    await countVisibleNodes(h.categories.length);await delay(460);
    const titles=await page.locator('.map-node.area:not(.leaving) .map-label-text').allTextContents();
    assert.deepEqual(titles.sort(),[...h.categories].sort(),'initial overview must retain all categories');
    const inbox=page.locator('.map-inbox-list'),filter=page.locator('select.map-inbox-filter');
    assert(await inbox.isHidden(),'large trees start with the work list closed');
    assert.equal(await page.locator('.container:is(.agg-failed,.agg-blocked)').count(),0);
    assert(await page.locator('.container.agg-pending').count()>0,'pending children keep a neutral folder');
    await noOverflow(page.locator('.work-head'));await shot('overview');
    const index=page.locator('.map-viewport.indexed .map-node.area .index-row');
    assert.equal(await index.count(),h.categories.length);
    assert(await index.evaluateAll(rows=>rows.every(row=>{
      const b=row.getBoundingClientRect(),area=row.closest('.map-viewport').getBoundingClientRect();
      return b.top>=area.top&&b.bottom<=area.bottom&&b.left>=area.left&&b.right<=area.right&&!row.classList.contains('culled');
    })),'all categories must be readable in the overview');
    await index.filter({hasText:'工作台'}).click();await card.locator('.map-child').first().waitFor();await delay(420);
    await noOverflow(card);await shot('folder');
    await more.selectOption('expand');await countVisibleNodes(h.node_count);await delay(460);await shot('expanded');
    await more.selectOption('overview');await countVisibleNodes(h.categories.length);
    await page.click('.map-inbox-toggle');
    for(const kind of ['blocked','you']){
      await filter.selectOption(kind);
      assert.equal(await inbox.locator('.map-inbox-row').count(),h.inbox[kind]);
      assert.equal(await inbox.locator('.map-inbox-row.'+kind).count(),h.inbox[kind]);
      await noOverflow(inbox);
    }
    await shot('filtered-inbox');
    await filter.selectOption('wait:legacy');
    assert.equal(await inbox.locator('.map-inbox-row.verify').count(),1,'legacy waits retain the higher priority check');
    await inbox.getByText('复核版次',{exact:false}).first().click();
    await card.getByText('未在另一工作区运行',{exact:false}).waitFor();
    await page.waitForFunction(()=>!document.querySelector('#workPanel .map-world').classList.contains('moving'));
    await noOverflow(card);
    await shot('legacy');
    await more.selectOption('overview');await countVisibleNodes(h.categories.length);
    const scope=async value=>{
      await page.selectOption('select.work-project',value);
      await page.waitForFunction(v=>MWWorkMap.state.appliedFilter===v,value);
      await delay(400);
      await noOverflow(page.locator('.work-head'));
    };
    await scope(':auxiliary');
    await countVisibleNodes(2);
    assert.deepEqual(await page.evaluate(()=>MWWorkMap.state.data.nodes.map(n=>
      [n.title,MWWorkMap.state.byId.get(n.parent_id)?.title||'']).sort()),[['复核版次','校稿'],['校稿','']]);
    const helperRows=page.locator('.map-node:not(.leaving):is(.area,.goal) .index-row');
    assert.equal(await helperRows.count(),2);
    assert(await helperRows.evaluateAll(rows=>rows.every(row=>row.offsetWidth&&!row.classList.contains('culled'))),
      'short branches must keep both path and work titles visible');
    await shot('helpers');
    await scope(':unlinked');
    assert(await page.evaluate(()=>MWWorkMap.state.data.nodes.some(n=>n.title==='仅手工登记')&&
      !MWWorkMap.state.data.nodes.some(n=>n.title==='校稿'||n.title==='工作地图')));
    await scope(':main');
    assert(await page.evaluate(()=>!MWWorkMap.state.data.nodes.some(n=>n.title==='校稿'||n.title==='仅手工登记')));
    await shot('main');
    await scope('');
    await countVisibleNodes(h.categories.length);
    assert.equal(await index.count(),12,'returning to the overview restores its folds');
    await findPlan();
    const actions=card.locator('.map-actions');
    assert.equal(await actions.count(),1,'one action strip in the work card');
    await noOverflow(card);await noOverflow(actions);
    const centers=await actions.locator('button:visible,select:visible').evaluateAll(nodes=>nodes.map(n=>{
      const r=n.getBoundingClientRect();return r.top+r.height/2;
    }));
    assert(centers.length>1&&Math.max(...centers)-Math.min(...centers)<5,'actions must remain on one line '+centers);
    await shot('work-card');
    const plan=card.locator('details.map-plan');
    if(!await plan.evaluate(el=>el.open))await plan.locator('summary').click();
    const text=await plan.innerText();
    for(const step of h.steps)assert(text.includes(step),'missing plan step '+step);
    const marker=plan.getByText(h.marker,{exact:false}).last();
    await marker.scrollIntoViewIfNeeded();
    assert(await marker.evaluate(n=>{
      const r=n.getBoundingClientRect(),box=n.closest('.map-card').getBoundingClientRect();
      return r.height>0&&r.top>=box.top-1&&r.bottom<=box.bottom+1&&r.top>=0&&r.bottom<=innerHeight+1;
    }),'deep plan match must be reachable inside the card');
    await shot('plan-tail');await plan.locator('summary').click();
    await checkHistory('');
    for(const project of ['项目甲','项目乙']){
      await page.selectOption('select.work-project',seed.projects[project]);
      await page.waitForFunction(id=>MWWorkMap.state.appliedFilter===id,seed.projects[project]);
      if(!await card.isVisible())await findPlan();
      await checkHistory(project);
    }
    // Supply a reviewed version of the same synthetic plan and its untouched historical warnings.
    await page.route('**/api/work-graph*',async route=>{
      const response=await route.fetch(),data=await response.json(),n=data.nodes.find(x=>x.id===id);
      if(n){
        n.assessment={kind:'record',note:'复测已有回执',label:'有成果',previous:'failed'};
        n.waiting_on='历史检查异常';n.attention=null;n.state='waiting';
        data.inbox=data.inbox.filter(r=>r.id!==id);
      }
      await route.fulfill({response,json:data});
    });
    await scope('');
    await page.waitForFunction(id=>MWWorkMap.state.byId.get(id)?.assessment?.kind==='record',id);
    await findPlan();
    await card.getByText('有成果',{exact:true}).waitFor();
    assert((await card.innerText()).includes('复测已有回执'));
    assert(!(await card.innerText()).includes('历史检查异常'));
    await card.locator('.map-before-review summary').click();
    assert((await card.innerText()).includes('历史检查异常'));
    await noOverflow(card);await shot('reviewed');
    assert.deepEqual(errors,[]);console.log('work map content '+width+' OK');
  }catch(error){
    await shot('failure').catch(()=>{});if(errors.length)console.error(errors);throw error;
  }finally{await page.close();}
}

async function main(){
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[
    {id:'api_fixture',label:'Synthetic API',protocol:'anthropic',base_url:'https://synthetic.invalid',model:'fixture-model',auth:{mode:'none'},models:['fixture-model']}]}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false}));
  const seeded=cp.spawnSync(env.pythonExe(),['-B',path.join(__dirname,'work_graph_seed.py'),data,'--history'],
    {encoding:'utf8',env:{...process.env,PYTHONIOENCODING:'utf-8'}});
  assert.equal(seeded.status,0,seeded.stderr);
  const seed=JSON.parse(seeded.stdout.trim().split('\n').pop());
  assert(seed.history.node_count>=240&&seed.history.categories.length===12&&seed.history.steps.length>=90);
  assert(seed.history.inbox.blocked>0&&seed.history.inbox.you>0);
  server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--idle-seconds','0'],
    {windowsHide:true,stdio:['ignore','ignore','pipe']});
  let stderr='';server.stderr.on('data',chunk=>stderr+=chunk);
  for(let i=0;i<100;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await delay(100);}
  assert(session,stderr);base='http://127.0.0.1:'+session.port;
  browser=await chromium.launch({channel:'msedge',headless:true});
  for(const width of [1280,390])await inspect(width,seed);
  console.log('work_map_content OK: '+output);
}
main().catch(e=>{console.error(e);process.exitCode=1;}).finally(async()=>{
  if(browser)await browser.close();
  if(server){
    if(session)await fetch(base+'/api/shutdown',{method:'POST',headers:{'X-Workbench-Token':session.token,
      'Content-Type':'application/json'},body:'{}'}).catch(()=>{});
    for(let i=0;i<30&&server.exitCode===null;i++)await delay(100);
    if(server.exitCode===null)server.kill();await delay(200);
  }
  const dir=path.resolve(data);
  if(path.dirname(dir)===path.resolve(os.tmpdir())&&path.basename(dir).startsWith('mw-map-content-'))
    fs.rmSync(dir,{recursive:true,force:true});
});
