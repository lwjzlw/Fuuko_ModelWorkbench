// Intercept every browser request. Only local static files and synthetic team snapshots are served.
const fs = require('fs');
const path = require('path');
const assert = require('assert/strict');
const env = require('./browser_env.cjs');
const {chromium} = env.loadPlaywright();
const output = env.outputDir('project-team-collaboration');
const staticRoot = path.resolve(__dirname, '..', 'static');
const origin = 'https://team-ui.invalid';
const fixture = {id:'fixture', label:'演示来源', protocol:'responses', configured:true, model:'model-x',
  models:[{id:'model-x',capabilities:['text','tools']}]};
const project = {id:'a'.repeat(32),name:'校对报告',path:'D:/Fixture',kind:'regular'};
const attack = '<img src=x onerror="window.badProposal=true">';
const publication = {version:1,summary:'收到清单中的报告。',artifacts:[{path:'report.md',label:'报告',sha256:'a'.repeat(64)}],
  collected_by_host:true, evidence:[{text:'报告可读'}]};
const team = {
  id:'team',status:'active',goal:'合并报告，保留审核意见',coordinator:{provider:fixture.id,model:fixture.model},
  tasks:[
    {id:'work',title:'整理数据',goal:'核对两张表',role:'backend',status:'accepted',publication},
    {id:'revision',title:'修改报告',status:'returned',continue_from:'work',goal:'补充数据来源',attempts:[
      {id:'one',number:1,status:'failed',route:'演示模型',continuity:{status:'fresh',from_task_id:'work',reason:'旧会话忙'}},
      {id:'two',number:2,status:'returned',route:'演示模型',continuity:{status:'reused',from_task_id:'work',reason:'已接续核对记录'},result:{text:'已更新附表'}}]},
    {id:'proof',title:'检查图例',status:'running',continue_from:'revision',attempts:[
      {id:'three',number:1,status:'running',continuity:{status:'fresh',from_task_id:'revision',reason:'来源变化，使用新会话'}}]},
    {id:'plan',title:'整理说明',status:'planned',continue_from:'work',consult:true},
    {id:'missing',title:'整理引用',status:'returned',attempts:[
      {id:'four',number:1,status:'returned',result:{text:'引用已整理',collection_issue:'找不到必交文件 sources.csv'}}]}
  ],
  proposals:[
    {id:'p1',task_id:'work',text:'保留原列名',status:'accepted',reason:'便于交叉核对'},
    {id:'p2',task_id:'proof',text:'删除原始列',status:'declined',reason:'仍需原值复查'},
    {id:'p3',task_id:'revision',text:'附上样例 '+attack,status:'open'},
    {id:'p4',task_id:'work',text:'补充旧数据',status:'deferred',reason:'等来源核实'}
  ],
  integration:{requires_review:true,reviewed:false,pending_proposals:1,latest_update:{text:'保留图例'},
    note:'比较分项与最终交付清单。',feedback:'先核对图例，再合并。',changes:[
      {kind:'changed',path:'report.md',task_id:'revision'}, {kind:'omitted',path:'data.csv',task_id:'work'},
      {kind:'added',path:'out/'+'supplement_'.repeat(9)+'.csv'}]},
  publication:{...publication,collected_by_host:false,version:3},
};
team.messages=[{id:'intro',text:'开始核对',kind:'message'},{id:'update',text:'保留图例',kind:'user_update'},
  ...team.proposals.slice(0,3).map(p=>({id:p.id,from_task_id:p.task_id,kind:'proposal',text:p.text}))];
const chat = {id:'b'.repeat(32),title:'测试协作',project_id:project.id,provider:fixture.id,model:fixture.model,
  origin:'human',messages:[],links:[],team_selection:{mode:'auto'},team};

async function serve(route){
  const url = new URL(route.request().url());
  if(url.origin!==origin)return route.abort();
  const pathname = url.pathname;
  if(pathname.startsWith('/api/')){
    const responses = {
      '/api/bootstrap':{providers:[fixture],projects:[project],default_provider:fixture.id,default_model:fixture.model,default_mode:'full'},
      '/api/chats':{chats:[chat]},'/api/chat':{chat},'/api/team':{team},
      '/api/team/settings':{settings:{revision:1,project_id:project.id,allowed_routes:[],coordinator:{},route_profiles:{}},routes:[]},
      '/api/team/presets':{presets:[],history:[]},'/api/team/routes':{routes:[]}
    };
    return route.fulfill({json:responses[pathname]||{ok:true,items:[],chats:[],runs:[],next_offset:null}});
  }
  const file=path.resolve(staticRoot,pathname==='/'?'index.html':decodeURIComponent(pathname.slice(1)));
  if(!file.startsWith(staticRoot+path.sep)||!fs.existsSync(file))return route.fulfill({status:404});
  return route.fulfill({path:file});
}

(async()=>{
  const browser=await chromium.launch({channel:'msedge',headless:true});
  try{
    const page=await browser.newPage({viewport:{width:1230,height:860}});
    const errors=[];
    page.setDefaultTimeout(8000);
    page.on('pageerror',error=>errors.push(error.message));
    await page.route('**/*',serve);
    await page.goto(origin+'/#token=synthetic&chat='+chat.id);
    await page.waitForFunction(id=>typeof state!=='undefined'&&state.chat?.id===id,chat.id);
    await page.locator('#openProjectTeam').click();
    const panel=page.locator('#projectTeamDialog');
    const tab=name=>panel.getByRole('tab',{name,exact:true}).click();
    const task=id=>panel.locator('.team-task-button[data-task-id="'+id+'"]').click();
    const shot=name=>panel.screenshot({path:path.join(output,name+'.png')});
    const fits=async()=>assert(await panel.evaluate(p=>p.scrollWidth<=p.clientWidth+1));
    assert.match(await panel.locator('.team-collected').innerText(),/工作台自动整理/);
    await task('revision');
    await fits();
    assert.match(await panel.locator('.team-task-detail > .team-continuity').innerText(),/沿用原会话.*整理数据/s);
    assert.match(await panel.locator('.team-attempt').last().innerText(),/已更新附表/);
    await shot('continuity');
    await panel.locator('.team-attempt summary').first().click();
    assert.match(await panel.locator('.team-attempt').first().innerText(),/旧会话忙/);
    await panel.locator('.team-task-detail > .team-continuity button').click();
    assert.equal(await panel.locator('.team-task-detail h3').innerText(),'整理数据');
    await task('proof');
    assert.match(await panel.locator('.team-continuity').innerText(),/新开会话.*来源变化/s);
    await task('plan');
    assert.match(await panel.locator('.team-continuity').innerText(),/计划接续/);
    assert.match(await panel.locator('.team-task-detail').innerText(),/咨询任务/);
    await task('missing');
    assert.match(await panel.locator('.team-task-detail').innerText(),/找不到必交文件/);
    assert.equal(await panel.locator('.team-pending-count').innerText(),'1');
    await tab('合作记录');
    await panel.locator('.team-proposal-jump').click();
    assert.equal(await page.evaluate(()=>document.activeElement.dataset.proposal),'open');
    assert.equal(await panel.locator('.team-message').count(),6);
    assert.deepEqual(await panel.locator('.team-message-text').allTextContents(),
      [...team.messages.map(m=>m.text),team.proposals.at(-1).text]);
    assert.deepEqual(await panel.locator('.team-proposal-status').allTextContents(),['已采纳','不采纳','待裁决','暂缓']);
    assert.match(await panel.locator('[data-proposal=declined]').innerText(),/仍需原值复查/);
    assert.equal(await panel.locator('img').count(),0);
    assert.equal(await page.evaluate(()=>window.badProposal),undefined);
    await shot('decisions');
    await tab('成果与验收');
    assert.match(await panel.locator('.team-integration').innerText(),/待统一审核.*保留图例.*内容变更.*未列入总清单.*总清单新增.*先核对图例/s);
    assert.match(await panel.locator('.team-delivery summary').first().innerText(),/工作台自动整理/);
    assert.match(await panel.locator('.team-delivery[open]').innerText(),/交付待核对.*找不到必交文件/s);
    await shot('integration');
    const missing=team.tasks.find(task=>task.attempts?.at(-1)?.id==='four');
    missing.publication={...publication,execution_attempt_id:'prior-round'};
    await page.evaluate(()=>MWTeam.refresh());
    assert.match(await panel.locator('.team-delivery[open]').innerText(),/之前的交付.*找不到必交文件/s);
    delete missing.publication;
    await page.evaluate(()=>MWTeam.refresh());
    await panel.locator('.team-integration-head button').click();
    assert.equal(await panel.locator('[data-tab=messages]').getAttribute('aria-selected'),'true');
    team.proposals[2].status='accepted';team.proposals[2].reason='示例可复用';
    team.integration.pending_proposals=0;team.integration.reviewed=true;
    await page.evaluate(()=>MWTeam.refresh());
    assert.equal(await panel.locator('.team-pending-count').count(),0);
    assert.match(await panel.locator('.team-content').innerText(),/示例可复用/);
    await tab('成果与验收');
    assert.match(await panel.locator('.team-integration-head').innerText(),/已记录整合意见/);
    team.review={current:true,verdict:'accepted',note:team.integration.feedback};
    team.integration.latest_update='保留图例';
    await page.evaluate(()=>MWTeam.refresh());
    assert.match(await panel.locator('.team-integration-head').innerText(),/已统一审核/);
    assert.equal((await panel.locator('.team-content').innerText()).split(team.integration.feedback).length,2);
    await page.setViewportSize({width:390,height:844});await fits();await shot('integration-mobile');
    team.review.current=false;
    team.integration.reviewed=false;team.integration.feedback='';
    team.tasks[0].review={verdict:'accepted',current:false,note:'旧版意见'};
    team.tasks[0].status='needs_review';
    await page.evaluate(()=>MWTeam.refresh());
    assert.match(await panel.locator('.team-integration-head').innerText(),/待统一审核/);
    assert.match(await panel.locator('.team-review-history').innerText(),/已失效/);
    assert.match(await panel.locator('.team-task-review-history summary').textContent(),/已失效/);
    await panel.locator('[data-kind=changed] button').click();
    assert.equal(await panel.locator('.team-task-detail h3').innerText(),'修改报告');
    await fits();await tab('合作记录');await fits();
    // A pre-upgrade transcript must remain readable without inferring decisions from message text.
    delete team.proposals;delete team.integration;
    await page.evaluate(()=>MWTeam.refresh());
    assert.equal(await panel.locator('.team-message').count(),5);
    assert.equal(await panel.locator('.team-proposal-status').count(),0);
    await tab('成果与验收');
    assert.equal(await panel.locator('.team-integration').count(),0);
    assert.deepEqual(errors,[]);
    console.log('project_team_collaboration_ui OK: continuity, proposal decisions, full transcript, automatic collection, integration, mobile, legacy');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
