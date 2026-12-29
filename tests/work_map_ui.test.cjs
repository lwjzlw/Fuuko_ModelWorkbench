// Real browser + server check of the content-based work map: chip, cross-project node, inbox (you / review / file),
// filing an unfiled record, adding a child (form), connecting (list and on the map), deleting with undo and restoring,
// grouped layout actions, deep zoom with screen-size names, project filter, starting a chat from a node,
// no sideways scrolling in the left inbox column, node reuse, narrow layout. Synthetic seeded data only.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),os=require('os'),path=require('path'),cp=require('child_process'),assert=require('assert');
const root=path.resolve(__dirname,'..'),data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-work-map-ui-')),output=env.outputDir('work-map');
const delay=ms=>new Promise(r=>setTimeout(r,ms));let server,browser,session,base;const errors=[];
async function api(route,body){const r=await fetch(base+route,{method:body===undefined?'GET':'POST',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});const j=await r.json();assert.equal(r.status,200,JSON.stringify(j));return j;}
async function main(){
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'api_fixture',label:'Synthetic API',protocol:'anthropic',base_url:'https://synthetic.invalid',model:'fixture-model',auth:{mode:'none'},models:['fixture-model']}]}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false}));
  const seeded=cp.spawnSync(env.pythonExe(),['-B',path.join(__dirname,'work_graph_seed.py'),data,'--versions'],{encoding:'utf8',env:{...process.env,PYTHONIOENCODING:'utf-8'}});assert.equal(seeded.status,0,seeded.stderr);
  const seed=JSON.parse(seeded.stdout.trim().split('\n').pop()),mapNode=seed.nodes['工作台/界面/工作地图'];
  server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--idle-seconds','0'],{windowsHide:true,stdio:['ignore','ignore','pipe']});let stderr='';server.stderr.on('data',c=>stderr+=c);
  for(let i=0;i<100;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await delay(100);}assert(session,stderr);base='http://127.0.0.1:'+session.port;
  browser=await chromium.launch({channel:'msedge',headless:true});const page=await browser.newPage({viewport:{width:1440,height:950}});page.setDefaultTimeout(15000);page.on('pageerror',e=>errors.push(e.message));
  const answers=[];page.on('dialog',d=>{const a=answers.shift();if(a===undefined)d.dismiss();else d.accept(a);});
  await page.goto(base+'/#token='+session.token+'&chat='+seed.chats['做工作地图']);await page.waitForFunction(id=>state.chat?.id===id,seed.chats['做工作地图']);
  // Chip: the chat's work node by content (path tail), progress and the follow-up status.
  await page.locator('#goalChip:not([hidden])').waitFor();const chip=await page.locator('#goalChip').innerText();
  assert(chip.includes('界面 / 工作地图')&&chip.includes('2/3')&&chip.includes('待跟进'),chip);
  await page.locator('#goalChip').click();await page.locator(`#workPanel .map-node.selected[data-id="n:${mapNode}"]`).waitFor();await delay(600);
  const workCard=page.locator(`#workPanel .map-node[data-id="n:${mapNode}"] .map-card`);
  const near=await workCard.innerText();
  for(const text of ['待跟进','重开工作台后验收','项目甲','项目乙','画布','补了合并功能'])assert(near.includes(text),'cross-project node card: '+near);
  assert.equal(await workCard.locator('.map-step:visible').count(),3,'short plans are visible without opening more controls');
  assert.equal(await workCard.getByRole('button',{name:'验收通过',exact:true}).count(),0,'no direct acceptance action for unfinished work');
  const more=page.locator('#workPanel select.work-more');
  for(const key of ['overview','expand','legend'])assert.equal(await more.locator('optgroup option[value="'+key+'"]').count(),1);
  assert.equal(await more.locator('option[value=tidy]').count(),0,'no reset entry without fixed positions');
  assert(await page.locator('.map-legend').isHidden());
  await page.screenshot({path:path.join(output,'map-node.png')});
  // A later contribution from another project must not retarget the tested file.
  for(const revised of [false,true]){
    if(revised)fs.writeFileSync(path.join(data,'projects','p1','artifact.txt'),'second edition');
    await workCard.getByRole('button',{name:/记录/}).click();
    const history=page.locator('dialog.map-history');
    await history.locator('.map-history-tabs button').filter({hasText:/^收尾/}).click();
    const entry=history.locator('.map-history-entry').filter({hasText:'工作地图改为按内容生长'});
    await entry.locator('summary').click();
    const detail=await entry.innerText();
    for(const text of ['等外部','只覆盖合成样本','测试目录','artifact.txt','声明/未核验','声明的覆盖范围不含此文件',revised?'版次已过期':'文件与所报哈希一致'])assert(detail.includes(text),detail);
    assert.equal(await entry.locator('.map-version-stale').count(),Number(revised));
    await history.screenshot({path:path.join(output,revised?'version-stale.png':'version-matched.png')});
    await history.getByRole('button',{name:/关闭/}).first().click();
  }
  // Inbox: open it, check kinds, and that the left column never scrolls sideways.
  const inboxList=page.locator('.map-inbox-list'),inboxToggle=page.locator('.map-inbox-toggle');
  assert(await inboxList.isHidden(),'the inbox starts folded');
  assert.equal(await inboxToggle.getAttribute('aria-expanded'),'false');
  await inboxToggle.click();await inboxList.waitFor();
  const kinds=await page.locator('.map-inbox-row .work-badge').allInnerTexts();assert.deepEqual(kinds.sort(),['待归入','待验收','待跟进'].sort(),kinds.join(','));
  assert.equal(await inboxList.getByRole('button',{name:'验收通过'}).count(),0,'acceptance belongs on the opened card');
  assert(await page.evaluate(()=>{const l=document.querySelector('.map-inbox-list');return l.scrollWidth<=l.clientWidth+1&&getComputedStyle(l).overflowX==='hidden';}),'inbox column must not scroll sideways');
  // Fractal growth: areas are packed around the root in different directions, no two dots overlap,
  // names that would collide are culled; dots carry state colours.
  const geometry=await page.evaluate(()=>{const t=MWWorkMap.state.layout.targets,root=t.get('root'),all=[...t.values()];
    const areas=[...t].filter(([id])=>document.querySelector(`#workPanel .map-node.area[data-id="${id}"]`)).map(([,p])=>Math.atan2(p.y-root.y,p.x-root.x));
    let overlap=0;for(let i=0;i<all.length;i++)for(let j=i+1;j<all.length;j++)if(Math.hypot(all[i].x-all[j].x,all[i].y-all[j].y)<all[i].r+all[j].r)overlap++;
    const you=document.querySelector('#workPanel .map-node.at-you:not(.container) .map-dot');
    return {areas,overlap,labels:document.querySelectorAll('#workPanel .map-label').length,you:you&&getComputedStyle(you).backgroundColor};});
  assert(geometry.areas.length>=2,'areas: '+JSON.stringify(geometry.areas));
  assert.equal(new Set(geometry.areas.map(a=>Math.round(a*10))).size,geometry.areas.length,'areas grow in different directions');
  assert.equal(geometry.overlap,0,'no two dots overlap');
  assert(geometry.labels>3,'every dot carries a name element');
  assert.equal(geometry.you,'rgb(212, 144, 42)','a follow-up node is an amber dot');
  // File the unfiled record under an existing node.
  await page.locator('.map-inbox-row.file select.work-move').selectOption(seed.nodes['桌宠/人格设定']);
  await page.waitForFunction(()=>!document.querySelector('.map-inbox-row.file'));
  let graph=await api('/api/work-graph');assert.equal(graph.unfiled_total,0);
  // View controls change only the presentation. A short tree starts expanded.
  assert(await page.evaluate(id=>MWWorkMap.state.layout.targets.has('n:'+id),mapNode));
  await more.selectOption('overview');await delay(380);
  assert(await inboxList.isHidden());
  assert(await page.evaluate(()=>[...MWWorkMap.state.layout.targets.values()].every(n=>n.depth<=1)));
  assert(await page.locator('.map-node.area.folded').count()>0,'overview folds branches');
  await more.selectOption('expand');await delay(380);
  assert(await page.evaluate(id=>MWWorkMap.state.layout.targets.has('n:'+id)&&!MWWorkMap.state.collapsed.size,mapNode));
  await more.selectOption('legend');await page.locator('.map-legend').waitFor();
  assert((await page.locator('.map-legend').innerText()).includes('阻塞'));
  await more.selectOption('legend');await page.locator('.map-legend').waitFor({state:'hidden'});
  // Add a child under 工作台 from the card's own button: a form (name, place, note), not a browser prompt.
  await page.evaluate(id=>MWWorkMap.focus(id),seed.nodes['工作台']);await page.locator(`#workPanel .map-node.selected[data-id="n:${seed.nodes['工作台']}"]`).waitFor();await delay(500);
  await page.locator(`#workPanel .map-node[data-id="n:${seed.nodes['工作台']}"] .map-card`).getByRole('button',{name:'＋ 子项'}).click();
  await page.locator('dialog.map-form').waitFor();
  assert.equal((await page.locator('dialog.map-form .map-form-where').innerText()).trim(),'工作台','the form starts under the selected node');
  // A failed save keeps even long input. The old name/whole-path ceilings were 100/600.
  await page.route('**/api/work-node',route=>route.fulfill({status:409,json:{error:'同名冲突'}}),{times:1});
  await page.locator('#mapFormName').fill('名'.repeat(720));await page.locator('dialog.map-form').getByRole('button',{name:'添加'}).click();
  await page.locator('dialog.map-form .map-form-error:not([hidden])').waitFor();// rejected name: the form stays open with the reason
  assert.equal(await page.locator('#mapFormName').inputValue(),'名'.repeat(720));
  await page.locator('#mapFormName').fill('拖拽排序');await page.locator('#mapFormNote').fill('试一下拖拽');
  await page.locator('dialog.map-form').getByRole('button',{name:'添加'}).click();
  await page.waitForFunction(()=>!document.querySelector('dialog.map-form')&&[...(MWWorkMap.state.byId?.values()||[])].some(n=>n.title==='拖拽排序'));
  const added={node:{id:await page.evaluate(()=>[...MWWorkMap.state.byId.values()].find(n=>n.title==='拖拽排序').id)}};
  const created=(await api('/api/work-node?id='+added.node.id)).node;
  assert.equal(created.path.join('/'),'工作台/拖拽排序');assert.equal(created.note,'试一下拖拽');
  // Connect it to the top level: 连接到… → 从列表选择… (searchable picker).
  await page.locator(`#workPanel .map-node.selected[data-id="n:${added.node.id}"]`).waitFor();await delay(500);
  await page.locator(`#workPanel .map-node[data-id="n:${added.node.id}"] .map-card select.work-move`).selectOption('connect');
  await page.locator('.map-mode-bar:not([hidden])').waitFor();assert(await page.locator('.map-viewport.connecting').count(),'connect mode marks the map');
  await page.locator('.map-mode-bar').getByRole('button',{name:'从列表选择…'}).click();
  await page.locator('.map-picker').waitFor();await page.locator('.map-picker-item',{hasText:'全部工作（最上层）'}).click();
  await page.waitForFunction(async id=>{const r=await fetch('/api/work-node?id='+id,{headers:{'X-Workbench-Token':sessionStorage.getItem('workbench-token')}});const j=await r.json();return j.node&&j.node.parent_id===null;},added.node.id);
  // The inbox now navigates to the actionable card; it cannot accept in place.
  await page.waitForFunction(id=>MWWorkMap.state.byId.get(id)?.parent_id===null,added.node.id);
  if(await inboxList.isHidden())await inboxToggle.click();
  await inboxList.locator('.map-inbox-row.review .map-inbox-title',{hasText:'按钮整理'}).click();
  await inboxList.waitFor({state:'hidden'});
  const reviewCard=page.locator('.map-node.selected:not(.leaving) .map-card').filter({hasText:'按钮整理'});
  await reviewCard.waitFor();await delay(380);
  await reviewCard.getByRole('button',{name:'验收通过',exact:true}).click();
  await reviewCard.getByRole('button',{name:'重新打开',exact:true}).waitFor();
  await inboxToggle.click();await inboxList.waitFor();
  await page.waitForFunction(()=>!document.querySelector('.map-inbox-row.review'));
  assert.equal(await page.locator('.map-inbox-filter option[value=review]').count(),0);
  await inboxToggle.click();await inboxList.waitFor({state:'hidden'});
  graph=await api('/api/work-graph');assert.equal(graph.nodes.find(n=>n.id===seed.nodes['工作台/界面/按钮整理']).state,'done');
  // Project filter: only work done in 项目乙 (plus ancestors).
  await page.locator('#workPanel select.work-project').selectOption(seed.projects['项目乙']);await delay(600);
  const shown=await page.evaluate(()=>[...document.querySelectorAll('#workPanel .map-node.goal,#workPanel .map-node.area')].map(n=>MWWorkMap.state.byId.get(n.dataset.id.slice(2))?.title));
  assert(shown.includes('桌宠')&&shown.includes('工作地图')&&!shown.includes('按钮整理'),'filter: '+shown.join(','));
  await page.locator('#workPanel select.work-project').selectOption('');await delay(400);
  // Node reuse across a refresh.
  const before=await page.evaluate(()=>{window.__mapNodes=[...document.querySelectorAll('#workPanel .map-node')];return __mapNodes.length;});
  const refresh=async()=>{
    const response=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/work-graph'&&r.ok());
    await more.selectOption('refresh');await response;assert.equal(await more.inputValue(),'');await delay(700);
  };
  await refresh();
  const gone=await page.evaluate(()=>__mapNodes.filter(n=>!n.isConnected).map(n=>n.dataset.id));assert(before>3&&!gone.length,'refresh rebuilt map nodes: '+gone.join(','));
  // Drag: dropped on empty space a node stays there (pinned, survives reload); dropped on another node it moves under it.
  await page.evaluate(()=>{MWWorkMap.deselect();MWWorkMap.fit();});await delay(600);
  const dragId='n:'+added.node.id,pet='n:'+await page.evaluate(()=>[...MWWorkMap.state.byId.values()].find(n=>n.title==='桌宠'&&!n.parent_id).id);
  const centerOf=async id=>{const b=await page.locator(`#workPanel .map-node[data-id="${id}"]`).boundingBox();return {x:b.x+b.width/2,y:b.y+b.height/2};};
  const freeSpot=await page.evaluate(id=>{const M=MWWorkMap.state,r=document.querySelector('#workPanel .map-viewport').getBoundingClientRect(),me=M.pos.get(id);
    const scr=p=>({x:p.x*M.cam.k+M.cam.x+r.left,y:p.y*M.cam.k+M.cam.y+r.top}),from=scr(me),dots=[...M.pos].filter(([k])=>k!==id).map(([,p])=>scr(p));
    for(const radius of [90,130,170])for(let i=0;i<16;i++){const a=i*Math.PI/8,x=from.x+radius*Math.cos(a),y=from.y+radius*Math.sin(a);
      if(x<r.left+40||x>r.right-40||y<r.top+40||y>r.bottom-40)continue;if(dots.every(d=>Math.hypot(d.x-x,d.y-y)>60))return {x,y};}return null;},dragId);
  assert(freeSpot,'a free spot to drop on');
  const dragTo=async(id,to)=>{const s=await centerOf(id);await page.mouse.move(s.x,s.y);await page.mouse.down();await page.mouse.move(s.x+12,s.y+8,{steps:3});await page.mouse.move(to.x,to.y,{steps:10});await page.mouse.up();};
  const pinOf=id=>page.evaluate(async id=>{const r=await fetch('/api/work-graph',{headers:{'X-Workbench-Token':sessionStorage.getItem('workbench-token')}});return (await r.json()).nodes.find(n=>n.id===id)?.pin||null;},id);
  await dragTo(dragId,freeSpot);
  await page.waitForFunction(async id=>{const r=await fetch('/api/work-graph',{headers:{'X-Workbench-Token':sessionStorage.getItem('workbench-token')}});return Boolean((await r.json()).nodes.find(n=>n.id===id)?.pin);},added.node.id);
  await delay(400);let landed=await centerOf(dragId);
  assert(Math.hypot(landed.x-freeSpot.x,landed.y-freeSpot.y)<12,'node stays where dropped: '+JSON.stringify([landed,freeSpot]));
  assert.equal(await page.locator(`#workPanel .map-node.pinned[data-id="${dragId}"]`).count(),1,'pinned mark');
  await more.locator('optgroup option[value=tidy]').waitFor({state:'attached'});
  await refresh();landed=await centerOf(dragId);
  assert(Math.hypot(landed.x-freeSpot.x,landed.y-freeSpot.y)<12,'pinned position survives a reload');
  await page.screenshot({path:path.join(output,'map-dragged.png')});
  await dragTo(dragId,await centerOf(pet));
  await page.waitForFunction(async([id,parent])=>{const r=await fetch('/api/work-node?id='+id,{headers:{'X-Workbench-Token':sessionStorage.getItem('workbench-token')}});const j=await r.json();return j.node&&j.node.parent_id===parent;},[added.node.id,pet.slice(2)]);
  assert.equal(await pinOf(added.node.id),null,'moving under another node clears the pinned position');
  await more.locator('option[value=tidy]').waitFor({state:'detached'});
  // Connect by clicking on the map: the line follows the pointer, a click on the centre makes it top level again.
  await page.evaluate(()=>{MWWorkMap.deselect();MWWorkMap.fit();});await delay(600);
  await page.evaluate(id=>MWWorkMap.focus(id),added.node.id);await page.locator(`#workPanel .map-node.selected[data-id="${dragId}"]`).waitFor();await delay(500);
  await page.locator(`#workPanel .map-node[data-id="${dragId}"] .map-card select.work-move`).selectOption('connect');
  await page.evaluate(()=>MWWorkMap.fit());await delay(500);// connect mode survives moving the camera
  const rootAt=await centerOf('root');await page.mouse.move(rootAt.x+30,rootAt.y+30);await page.mouse.move(rootAt.x,rootAt.y,{steps:4});
  assert((await page.locator('#workPanel .map-band').getAttribute('d')||'').startsWith('M'),'a line follows the pointer');
  await page.mouse.click(rootAt.x,rootAt.y);
  await page.waitForFunction(async id=>{const r=await fetch('/api/work-node?id='+id,{headers:{'X-Workbench-Token':sessionStorage.getItem('workbench-token')}});const j=await r.json();return j.node&&j.node.parent_id===null;},added.node.id);
  assert(await page.locator('.map-mode-bar[hidden]').count(),'connect mode ends after connecting');
  // Delete without a confirmation dialog, then undo; delete again and bring it back from 最近删除的工作….
  await delay(500);await page.evaluate(id=>MWWorkMap.focus(id),added.node.id);await page.locator(`#workPanel .map-node.selected[data-id="${dragId}"]`).waitFor();await delay(500);
  await page.locator(`#workPanel .map-node[data-id="${dragId}"] .map-card select.work-move`).selectOption('remove');
  await page.locator('.map-undo:not([hidden])').waitFor();await page.waitForFunction(id=>!MWWorkMap.state.byId.has(id),added.node.id);
  await page.locator('.map-undo').getByRole('button',{name:'撤销'}).click();
  await page.waitForFunction(id=>MWWorkMap.state.byId.has(id),added.node.id);
  await page.locator(`#workPanel .map-node.selected:not(.leaving)[data-id="${dragId}"]`).waitFor();await delay(400);
  await page.keyboard.press('Delete');await page.waitForFunction(id=>!MWWorkMap.state.byId.has(id),added.node.id);
  await page.locator('#workPanel select.work-more').selectOption('removed');await page.locator('.map-removed-row',{hasText:'拖拽排序'}).waitFor();
  await page.locator('.map-removed-row',{hasText:'拖拽排序'}).getByRole('button',{name:'恢复'}).click();
  await page.waitForFunction(id=>MWWorkMap.state.byId.has(id),added.node.id);
  // Tidy: hand-placed positions are cleared and the whole tree is laid out again.
  await page.evaluate(()=>{MWWorkMap.deselect();MWWorkMap.fit();});await delay(600);
  const spot=await page.evaluate(id=>{const M=MWWorkMap.state,r=document.querySelector('#workPanel .map-viewport').getBoundingClientRect(),me=M.pos.get(id);
    const scr=p=>({x:p.x*M.cam.k+M.cam.x+r.left,y:p.y*M.cam.k+M.cam.y+r.top}),from=scr(me),dots=[...M.pos].filter(([k])=>k!==id).map(([,p])=>scr(p));
    for(const radius of [90,130,170])for(let i=0;i<16;i++){const a=i*Math.PI/8,x=from.x+radius*Math.cos(a),y=from.y+radius*Math.sin(a);
      if(x<r.left+40||x>r.right-40||y<r.top+40||y>r.bottom-40)continue;if(dots.every(d=>Math.hypot(d.x-x,d.y-y)>60))return {x,y};}return null;},dragId);
  await dragTo(dragId,spot);await page.waitForFunction(async id=>{const r=await fetch('/api/work-graph',{headers:{'X-Workbench-Token':sessionStorage.getItem('workbench-token')}});return Boolean((await r.json()).nodes.find(n=>n.id===id)?.pin);},added.node.id);
  await more.locator('optgroup option[value=tidy]').waitFor({state:'attached'});
  await more.selectOption('tidy');
  await page.waitForFunction(async()=>{const r=await fetch('/api/work-graph',{headers:{'X-Workbench-Token':sessionStorage.getItem('workbench-token')}});return (await r.json()).nodes.every(n=>!n.pin);});
  await more.locator('option[value=tidy]').waitFor({state:'detached'});
  assert.equal(await page.locator('.map-node.pinned:not(.leaving)').count(),0,'layout reset clears the pins');
  // Keyboard: N opens the add form (Esc closes it).
  await page.locator('#workPanel .map-viewport').focus();await page.keyboard.press('n');await page.locator('dialog.map-form').waitFor();
  await page.keyboard.press('Escape');await page.waitForFunction(()=>!document.querySelector('dialog.map-form'));
  // Deep zoom: up to 800%; names keep their on-screen size (only the spacing grows) and, once the camera rests,
  // the world is no longer a composited bitmap layer (text is repainted sharp at the current scale).
  const fontAt=async k=>{await page.evaluate(k=>{
    // A pending animated fit must not overwrite an explicit zoom on its next frame.
    if(k===2)document.querySelector('#workPanel .map-zoom-label').click();
    MWWorkMap.zoom(k);
  },k);await page.waitForFunction(()=>!document.querySelector('#workPanel .map-world').classList.contains('moving'));
  return page.evaluate(()=>{
    const label=document.querySelector('#workPanel .map-node.root .map-label');// a pill: not rotated, so its box height is its line height
    const world=document.querySelector('#workPanel .map-world');
    return {k:MWWorkMap.state.cam.k,h:label?label.getBoundingClientRect().height:0,willChange:getComputedStyle(world).willChange,moving:world.classList.contains('moving')};});};
  const z2=await fontAt(2),z6=await fontAt(6),z9=await fontAt(9);
  assert.equal(z2.k,2,'explicit zoom supersedes animated fit');
  assert.equal(z6.k,6);
  assert.equal(z9.k,8,'zoom stops at 800%');
  assert(z2.h>0&&Math.abs(z6.h-z2.h)<2,'names keep their screen size when zooming in: '+JSON.stringify([z2,z6]));
  assert(!z6.moving&&z6.willChange==='auto','at rest the world is repainted, not a stretched layer: '+JSON.stringify(z6));
  await page.screenshot({path:path.join(output,'map-zoomed.png')});
  await page.evaluate(()=>MWWorkMap.fit());await delay(400);
  // Starting a new chat from a filtered map must pick that project over the active chat's project.
  assert.equal(await page.evaluate(()=>state.project.id),seed.projects['项目甲']);
  await page.selectOption('.work-project',seed.projects['项目乙']);
  await page.waitForFunction(id=>!MWWorkMap.state.byId.has(id),added.node.id);await delay(450);
  await page.locator(`#workPanel .map-node[data-id="n:${seed.nodes['桌宠/人格设定']}"]`).click();await delay(700);
  await page.locator(`#workPanel .map-node[data-id="n:${seed.nodes['桌宠/人格设定']}"] .map-card select.work-move`).selectOption('chat');
  await page.waitForFunction(()=>document.querySelector('#promptInput').value.startsWith('继续推进「桌宠 / 人格设定」'));
  const linked=await page.evaluate(()=>state.chat.id);const forChat=await api('/api/work-node/for-chat?chat_id='+linked);assert.equal(forChat.node.id,seed.nodes['桌宠/人格设定']);
  assert.deepEqual(await page.evaluate(()=>[state.project.id,state.chat.project_id]),[seed.projects['项目乙'],seed.projects['项目乙']]);
  await page.selectOption('.work-project','');
  await page.waitForFunction(id=>MWWorkMap.state.byId.has(id),added.node.id);await delay(450);
  // Own tab: the menu opens the map alone; it fills the window, the token leaves the address bar,
  // and chats opened from it (continue / new chat with prefilled prompt) get their own window while the map stays.
  await page.evaluate(()=>MWWorkMap.open());await delay(300);
  const dockWidth=(await page.locator('#workPanel').boundingBox()).width;
  const checkSelected=async()=>{
    await delay(420);
    assert(await page.locator('.map-node.selected .map-card').evaluate(node=>{
      const r=node.getBoundingClientRect(),area=document.querySelector('.map-viewport').getBoundingClientRect();
      return r.left>=area.left&&r.top>=area.top&&r.right<=area.right&&r.bottom<=area.bottom;
    }),'resizing keeps the selected card in view');
    assert(await more.evaluate(node=>node===document.activeElement),'resizing keeps keyboard focus on the menu');
  };
  await more.focus();
  await more.selectOption('maximize');
  assert.equal(await more.locator('[value=maximize]').textContent(),'恢复停靠');
  assert((await page.locator('#workPanel').boundingBox()).width>dockWidth);
  await checkSelected();
  await page.screenshot({path:path.join(output,'map-maximized.png'),animations:'disabled'});
  await more.selectOption('maximize');
  assert.equal((await page.locator('#workPanel').boundingBox()).width,dockWidth);
  assert.equal(await more.locator('[value=maximize]').textContent(),'放大地图');
  await checkSelected();
  const [mapPage]=await Promise.all([page.context().waitForEvent('page'),more.selectOption('window')]);
  mapPage.on('pageerror',e=>errors.push('map tab: '+e.message));
  await mapPage.waitForFunction(()=>document.body.classList.contains('map-window')&&MWWorkMap.state.loaded&&!document.querySelector('#workPanel').hidden);
  assert(!mapPage.url().includes('token='),'token removed from the address bar');
  assert((await mapPage.title()).endsWith('工作地图'),await mapPage.title());
  const tabBox=await mapPage.locator('#workPanel').boundingBox(),tabWidth=await mapPage.evaluate(()=>innerWidth);
  assert(tabBox.x<=1&&tabBox.width>=tabWidth-2,'map fills its window: '+JSON.stringify(tabBox));
  assert.equal(await mapPage.locator('.work-more option:is([value=window],[value=maximize])').count(),0);
  assert.equal(await mapPage.locator('.work-more option[value=refresh]').count(),1);
  await mapPage.evaluate(id=>MWWorkMap.focus(id),mapNode);await mapPage.locator(`#workPanel .map-node.selected[data-id="n:${mapNode}"]`).waitFor();await delay(500);
  const [chatPage]=await Promise.all([page.context().waitForEvent('page'),
    mapPage.locator(`#workPanel .map-node[data-id="n:${mapNode}"] .map-card`).getByRole('button',{name:'继续',exact:true}).click()]);
  await chatPage.waitForFunction(()=>typeof state!=='undefined'&&Boolean(state.chat?.id));
  assert(await mapPage.locator('#workPanel').isVisible(),'map stays open');await chatPage.close();
  const [newChatPage]=await Promise.all([page.context().waitForEvent('page'),
    mapPage.locator(`#workPanel .map-node[data-id="n:${mapNode}"] .map-card select.work-move`).selectOption('chat')]);
  await newChatPage.waitForFunction(()=>document.querySelector('#promptInput')?.value.startsWith('继续推进「工作台 / 界面 / 工作地图」'));
  const newChatId=await newChatPage.evaluate(()=>state.chat.id);assert.equal((await api('/api/work-node/for-chat?chat_id='+newChatId)).node.id,mapNode);
  await newChatPage.close();await mapPage.screenshot({path:path.join(output,'map-tab.png')});await mapPage.close();
  // Deleting a node with children asks once: everything below it goes too, or only this one (children move up a level).
  const petId=pet.slice(2),persona=seed.nodes['桌宠/人格设定'];
  const parentOf=id=>page.evaluate(id=>MWWorkMap.state.byId.get(id)?.parent_id,id);
  await page.evaluate(()=>MWWorkMap.open());await page.evaluate(id=>MWWorkMap.focus(id),petId);
  await page.locator(`#workPanel .map-node.selected:not(.leaving)[data-id="${pet}"]`).waitFor();await delay(500);
  await page.locator(`#workPanel .map-node[data-id="${pet}"] .map-card select.work-move`).selectOption('remove');
  await page.locator('dialog.map-remove').waitFor();await page.locator('dialog.map-remove').getByRole('button',{name:'只删这一项，下级上移一层'}).click();
  await page.waitForFunction(([pet,persona])=>!MWWorkMap.state.byId.has(pet)&&MWWorkMap.state.byId.get(persona)?.parent_id===null,[petId,persona]);
  await page.locator('.map-undo').getByRole('button',{name:'撤销'}).click();
  await page.waitForFunction(([pet,persona])=>MWWorkMap.state.byId.get(persona)?.parent_id===pet,[petId,persona]);
  await page.evaluate(id=>MWWorkMap.focus(id),petId);await page.locator(`#workPanel .map-node.selected:not(.leaving)[data-id="${pet}"]`).waitFor();await delay(500);
  await page.keyboard.press('Delete');await page.locator('dialog.map-remove').waitFor();
  await page.locator('dialog.map-remove').getByRole('button',{name:/连同下级一起删除/}).click();
  await page.waitForFunction(([pet,persona])=>!MWWorkMap.state.byId.has(pet)&&!MWWorkMap.state.byId.has(persona),[petId,persona]);
  assert.equal(await page.evaluate(()=>[...MWWorkMap.state.byId.values()].filter(n=>n.title==='人格设定').length),0,'no loose fragments after deleting with the subtree');
  await page.locator('.map-undo').getByRole('button',{name:'撤销'}).click();
  await page.waitForFunction(([pet,persona])=>MWWorkMap.state.byId.get(persona)?.parent_id===pet,[petId,persona]);
  assert.equal(await parentOf(persona),petId);
  // Short viewport: selecting from the inbox leaves the card between the inbox and the floating toolbar.
  await page.evaluate(id=>MWWorkMap.focus(id),mapNode);await delay(500);
  await page.setViewportSize({width:390,height:620});await delay(500);
  const checkCard=async()=>assert(await page.evaluate(()=>{
    const box=sel=>document.querySelector(sel).getBoundingClientRect();
    const r=box('.map-node.selected:not(.leaving) .map-card');
    const footer=[...document.querySelectorAll('.map-legend,.map-zoom,.map-undo')].filter(el=>el.offsetHeight).map(el=>el.getBoundingClientRect().top);
    return r.left>=0&&r.right<=innerWidth&&r.top>=box('.map-inbox').bottom&&r.bottom<=Math.min(innerHeight,...footer);
  }),'selected card is clear of the inbox and footer');
  await checkCard();
  if(await page.locator('.map-inbox-list').isHidden())await page.click('.map-inbox-toggle');
  await page.locator('.map-inbox-row.you .map-inbox-title',{hasText:'工作地图'}).click();
  await inboxList.waitFor({state:'hidden'});assert.equal(await inboxToggle.getAttribute('aria-expanded'),'false');
  await delay(520);await checkCard();
  const cardBox=await page.locator('.map-node.selected:not(.leaving) .map-card').boundingBox();
  const camera=()=>page.evaluate(()=>({...MWWorkMap.state.cam}));
  const initialView=await camera();
  await page.mouse.move(cardBox.x+30,cardBox.y+16);await page.mouse.down();await page.mouse.move(cardBox.x+95,cardBox.y+16,{steps:5});await page.mouse.up();
  assert.deepEqual(await camera(),initialView,'selecting card text must not pan the map');
  await page.evaluate(()=>getSelection()?.removeAllRanges());
  await page.screenshot({path:path.join(output,'map-short.png')});
  // Narrow window: full-width panel, no horizontal overflow.
  await page.evaluate(()=>MWWorkMap.open());await page.setViewportSize({width:390,height:820});await delay(400);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  assert.equal(await more.locator('[value=maximize]').count(),0);
  assert(await page.locator('.work-head').evaluate(el=>el.scrollWidth<=el.clientWidth+1&&el.querySelector('.work-project').clientWidth>=100));
  assert.equal(await page.locator('.work-head button').count(),3);
  assert(await page.locator('.work-head').getByRole('button',{name:'查找工作'}).isVisible());
  await page.locator('.work-head').getByRole('button',{name:'新建工作'}).click();
  await page.locator('dialog.map-form').waitFor();await page.keyboard.press('Escape');
  await page.screenshot({path:path.join(output,'map-narrow.png')});
  // A genuinely empty map should not draw the root label behind the new-work button.
  await page.route('**/api/work-graph',route=>route.fulfill({json:{nodes:[],inbox:[],unfiled:[],unfiled_total:0}}),{times:1});
  await more.selectOption('refresh');
  await page.locator('.map-empty').waitFor();
  assert(await page.locator('.map-node.root').isHidden());
  assert(await page.locator('.map-empty').getByRole('button',{name:'新建工作'}).isVisible());
  await more.selectOption('refresh');
  await page.locator('.map-node.root').waitFor();
  assert(await page.locator('.map-empty').isHidden());
  await page.locator('.work-head').getByRole('button',{name:'关闭'}).click();
  assert(await page.locator('#workPanel').isHidden());
  assert.deepEqual(errors,[]);console.log('work_map_ui OK: '+output);
}
main().catch(e=>{console.error(e);if(errors.length)console.error('page errors:',errors.join(' | '));process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();if(server){try{await api('/api/shutdown',{});}catch{}for(let i=0;i<30&&server.exitCode===null;i++)await delay(100);if(server.exitCode===null)server.kill();await delay(200);}const r=path.resolve(data),tmp=path.resolve(os.tmpdir())+path.sep;if(r.startsWith(tmp)&&path.basename(r).startsWith('mw-work-map-ui-'))fs.rmSync(r,{recursive:true,force:true});});
