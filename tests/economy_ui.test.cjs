// Production desktop controls and styles. Synthetic local API, no external connections.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const assert=require('node:assert/strict'),path=require('node:path'),fs=require('node:fs');
const root=path.resolve(__dirname,'../static'),out=env.outputDir('economy'),base='http://127.0.0.1:8025';
const project={id:'a'.repeat(32),name:'合成项目 · 图像校对',path:'D:/Synthetic',kind:'regular'};
const provider={id:'studio',label:'图像实验室',model:'studio-standard',models:['studio-standard'],configured:true,protocol:'responses'};
const route={provider:provider.id,provider_label:provider.label,model:provider.model,label:provider.model,efforts:['high','low']};
const defaults={mode:'coordinate',budget:'quality',subagents:'auto',template:'research',note:'',members:[]};
const data={routes:[route,{...route,provider:'credits',provider_label:'订阅账户',model:'creative-v1'}],
 profiles:[{provider:'studio',model:provider.model,kind:'metered',effort:'',unit:'CNY',sample_price:0.155,input_per_million:1.25,cached_input_per_million:null,output_per_million:3,per_request:0,reserve:3,source:'官方价目表'}],
 balances:[{provider:'credits',unit:'%',amount:87,at:1798274000,source:'用量快照',stale:true},
           {provider:'credits',unit:'%',amount:92,at:1798270000,source:'用量快照',stale:true}],
 totals:[{unit:'CNY',budget:50,actual:7.5,reserved:3,estimated:1.03,available:39.5,committed:10.5,unknown:1},
   {unit:'点数',budget:null,actual:null,reserved:0,estimated:null,available:null,unknown:2}],
 stats:[{provider:'studio',model:provider.model,task:'research',effort:'high',unit:'CNY',samples:6,reviewed:4,rework_samples:0,success_rate:.75,quality:90,seconds:34.5,rework:null,expected:2.4},
        {provider:'credits',model:'creative-v1',task:'creative',effort:'',unit:'点数',samples:1,reviewed:1,rework_samples:1,success_rate:0,quality:null,seconds:12,rework:1,expected:null}],
 runs:[{run_id:'c'.repeat(32),provider:'studio',model:provider.model,effort:'high',task:'research',status:'completed',unit:'CNY',actual:null,estimated:1.03,reserved:3,seconds:34.5},
       {run_id:'d'.repeat(32),provider:'credits',model:'creative-v1',effort:'',task:'creative',status:'running',unit:'点数',actual:null,estimated:null,reserved:0,seconds:null}],
 receipts:[{receipt_id:'2026-001',provider:'studio',unit:'CNY',amount:7.5,at:1798274000,source:'本月已出账单'}]};
Object.assign(data.stats[0],{reviewed_tasks:3,review_coverage:4/6,unreviewed:2,unreviewed_cost:1.5,
  known_cost:8.7,unpriced:1,unreviewed_failures:2,unreviewed_failure_cost:1.5,unpriced_failures:1,expected_with_failures:null});
data.runs[0].handoff={preflight_attempts:4,preflight_segments:3,runtime_attempts:1,elapsed_ms:5300,checkpoints:2,
  usage:{requests:5,usage_reported_requests:4,input_tokens:null,known_totals:{input_tokens:140}}};
data.runs[0].cash_estimate=.824;data.runs[0].cash_unit='CNY';
data.wallets=[
 {provider:'studio',aliases:['studio','studio-alias'],kind:'metered',unit:'额度',face:100,gift:20,remaining:59.4,
  used:40.6,balance_at:1798278000,stale:true,cash_unit:'CNY',paid:80,list_price:100,period:'第 2 批',source:'合成购入回执',at:1798274000,cash_rate:.8,details:'活动赠送 20 额度'},
 {provider:'credits',aliases:['credits'],kind:'subscription',unit:'%',face:null,gift:null,remaining:null,used:null,
  cash_unit:'USD',paid:null,list_price:20,period:'2026-12',source:'合成订阅记录',at:1798270000,cash_rate:null}];
data.wallets.push({provider:'test_coupon',aliases:['test_coupon'],kind:'metered',unit:'CNY',face:300,gift:300,remaining:281.5,
   used:18.5,balance_at:1798278000,stale:false,cash_unit:'CNY',paid:0,period:'示例',source:'合成赠额',at:1798274000,
   conditional_credit:true,credit_first:true,credit_available:280.5,cash_overage:0,credit_unknown:1});
data.wallet_history=[...data.wallets,{...data.wallets[0],paid:60,period:'第 1 批',at:1798000000,cash_rate:.6}];
data.cash_totals=[{unit:'CNY',paid:140,unknown:0},{unit:'USD',paid:null,unknown:1}];
data.routes.push({...route,provider:'studio-alias',provider_label:'工作区二',model:'shared-small'});
data.profiles.push({...data.profiles[0],provider:'credits',model:'creative-v1',sample_price:0.12,synthetic:{date:'2026-12-26',completed:4,attempts:5,correct:26,questions:26,repairs_passed:1,repairs:2,sql_passed:20,sql_cases:20,review_max:24,review_points:null},details:'首档后按量加价',tiers:[{limit:32000}],source:'分档依据'},
 ...Array.from({length:127},(_,i)=>({...data.profiles[0],model:'auto-'+i,source:'合成价格库'})));
const errors=[],writes=[];let conflict=false,accept=true;const confirmations=[];
async function respond(route){
  const req=route.request(),url=new URL(req.url()),p=url.pathname,body=req.postDataJSON();
  const reply=(json,status=200)=>route.fulfill({json,status});
  if(url.origin!==base){errors.push('external request');return route.abort();}
  if(p==='/api/bootstrap')return reply({providers:[provider],projects:[project],default_provider:provider.id,default_model:provider.model});
  if(p==='/api/team/director')return reply({templates:[{id:'research',name:'研究与汇报',description:'按阶段核对材料',guide:''}],settings:defaults,defaults,scope:'global',tools:[],routes:[route]});
  if(p==='/api/team/presets')return reply({presets:[],history:[]});
  if(p==='/api/team/settings')return reply({settings:{allowed_routes:[],coordinator:{},strategy:'balanced',workspace_policy:'shared'},routes:[]});
  if(p==='/api/team/economy'){
    if(!body){assert.equal(url.searchParams.get('project_id'),project.id);return reply(data);}
    assert.equal(body.project_id,project.id);writes.push(body);
    if(conflict){conflict=false;return reply({error:'同号回执冲突，未写入。'},409);}
    return reply(data);
  }
  if(p==='/api/send'||p==='/api/cli/command')errors.push('normal provider was used');
  if(p.startsWith('/api/'))return reply({ok:true,runs:[],chats:[],items:[],drafts:[]});
  const file=path.resolve(root,p==='/'?'index.html':p.slice(1));
  if(!file.startsWith(root+path.sep)||!fs.existsSync(file))return route.fulfill({status:404});
  return route.fulfill({path:file});
}
async function main(){
  const browser=await chromium.launch({channel:'msedge',headless:true});
  const page=await browser.newPage({viewport:{width:1250,height:860}});page.setDefaultTimeout(6000);
  const click=s=>page.locator(s).click(),fill=(s,t)=>page.locator('#ec-'+s).fill(t);
  const box=page.locator('#teamEconomyDialog');
  const snap=async name=>box.screenshot({path:path.join(out,name+'.png'),animations:'disabled'});
  const save=async type=>{
    await click('#ec-save');await page.locator('#ec-save').waitFor({state:'detached'});
    assert.equal(writes.at(-1).action,type);return writes.at(-1);
  };
  try{
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',respond);await page.goto(base+'/#token=fixture');
    await page.waitForFunction(()=>state.project&&activeRuns.timer);
    await click('#teamModeButton');await click('#teamDirectorPreview');await page.locator('#directorNote').fill('应保留尚未提交的模板修改');
    await click('#directorEconomy');await page.locator('#ec-addBudget').waitFor();
    assert.equal(await box.locator('.ec-summary').count(),2);
    assert.equal(await box.locator('.ec-summary').last().locator('dd').nth(1).innerText(),'未知');
    assert.equal(await box.locator('.ec-summary').last().locator('dd').nth(2).innerText(),'0');
    assert.match(await box.innerText(),/0.824 CNY/);
    assert.match(await box.innerText(),/账单消耗/);
    const runUsage=box.locator('.ec-usage').first();
    await runUsage.locator('summary').click();
    assert.match(await runUsage.innerText(),/已安装 3 段/);
    assert.match(await runUsage.innerText(),/5.3 秒/);
    assert.match(await runUsage.innerText(),/已报 140/);
    await runUsage.locator('summary').click();
    await snap('overview');
    page.on('dialog',d=>{confirmations.push(d.message());return accept?d.accept():d.dismiss();});
    await click('#ec-addBudget');await fill('unit','点数');await fill('budget','100');assert.equal((await save('budget')).budget,100);
    await box.getByText('调整预算',{exact:true}).first().click();
    await click('#ec-clearBudget');await page.locator('#ec-save').waitFor({state:'detached'});assert.equal(writes.at(-1).budget,null);
    await box.getByText('评价',{exact:true}).click();await page.selectOption('#ec-success','no');await fill('quality','0');
    const review=await save('review');assert.equal(review.quality,0);assert.equal(review.success,false);assert.equal(review.rework,null);
    const release=box.getByText('释放预留',{exact:true});assert.equal(await release.count(),1);
    await release.click();await page.waitForFunction(()=>!document.querySelector('.ec-body').inert);
    assert.equal(writes.at(-1).action,'release');
    await box.getByText('补回执',{exact:true}).click();
    assert.equal(await page.inputValue('#ec-amount'),'');
    await fill('receipt_id','007');await fill('amount','0.25');await fill('source','账单');
    const linked=(await save('receipts')).rows[0];assert.equal(linked.receipt_id,'007');assert.equal(linked.run_id,data.runs[0].run_id);
    await click('#ec-tab-wallets');
    assert.match(await box.innerText(),/140 CNY/);assert.match(await box.innerText(),/1 笔实付未知/);
    assert.doesNotMatch(await box.innerText(),/\b0 USD/);
    assert.match(await box.innerText(),/每 1 额度 面额约合 0.8 CNY/);assert.match(await box.innerText(),/订阅不折算/);
    assert.match(await box.innerText(),/已过期 · 快照/);assert.match(await box.innerText(),/暂无余额快照/);
    assert.match(await box.innerText(),/共用账户 · studio-alias/);assert.match(await box.innerText(),/活动赠送 20 额度/);
    assert.match(await box.innerText(),/券估余 281.5 CNY/);assert.match(await box.innerText(),/扣预留后 280.5 CNY/);
    await snap('wallets');
    await click('#ec-walletHistory>summary');assert.equal(await box.locator('#ec-walletHistory tbody tr').count(),4);
    await box.locator('#ec-walletHistory button').last().click();assert.equal(await page.inputValue('#ec-period'),'第 1 批');
    assert.equal(await page.inputValue('#ec-paid'),'60');assert(await page.isDisabled('#ec-provider'));
    await fill('paid','63.1');const historyWrite=await save('wallet');
    assert.match(confirmations.at(-1),/60 CNY.*63.1 CNY/);
    assert.deepEqual(historyWrite,{action:'wallet',project_id:project.id,task:historyWrite.task,provider:'studio',kind:'metered',period:'第 1 批',
      unit:'额度',cash_unit:'CNY',face:100,gift:20,paid:63.1,list_price:100,source:'合成购入回执'});
    await click('#ec-addWallet');await page.selectOption('#ec-provider','studio-alias');await page.selectOption('#ec-kind','points');
    await fill('period','第 2 批');await fill('unit','点数');await fill('source','合成订单');
    await fill('face','12');await fill('gift','13');await click('#ec-save');
    assert.match(await box.innerText(),/赠送面额不能超过/);await fill('gift','');await fill('paid','0');
    assert.equal(await page.locator('#ec-cash_unit').evaluate(f=>f.required),true);
    await fill('cash_unit','USD');await snap('wallet-edit');
    const before=writes.length;accept=false;await click('#ec-save');accept=true;
    assert.match(confirmations.at(-1),/80 CNY.*0 USD/);assert.equal(writes.length,before);
    await fill('period','第 3 批');await fill('paid','');await fill('cash_unit','');
    const uncertain=await save('wallet');
    assert.equal(uncertain.cash_unit,null);assert.equal(uncertain.paid,null);assert.equal(uncertain.gift,null);
    assert.equal(uncertain.list_price,null);assert.equal(uncertain.face,12);
    await click('#ec-tab-profiles');assert.match(await box.innerText(),/已过期/);
    assert.match(await box.innerText(),/-5 个百分点/);await snap('prices');
    const profiles=box.locator('.ec-prices tbody tr');
    assert.equal(await profiles.count(),129);assert.match(await profiles.first().innerText(),/0\.12 CNY/);assert.match(await profiles.first().innerText(),/整题满分 1\/2[\s\S]*SQL 用例 20\/20 · 复核 未交卷/);await snap('quality');await fill('filterModel','AUTO-126');assert.equal(await profiles.count(),1);
    await page.selectOption('#ec-filterSource','credits');assert.equal(await profiles.count(),0);
    await fill('filterModel','');assert.equal(await profiles.count(),1);assert.match(await profiles.innerText(),/分档依据/);
    await snap('price-filter');await profiles.locator('button').click();
    assert(await page.isDisabled('#ec-input_per_million'));assert(await page.isDisabled('#ec-source'));
    assert(await page.isEnabled('#ec-reserve'));assert.match(await box.innerText(),/首档后按量加价/);
    await fill('reserve','0.125');await snap('adjust-reserve');
    const reserve=await save('reserve_price');
    assert.deepEqual(reserve,{action:'reserve_price',project_id:project.id,task:reserve.task,provider:'credits',model:'creative-v1',effort:'',reserve:.125});
    assert.equal(await profiles.count(),1);await profiles.locator('button').click();
    await click('#ec-replacePrice');assert(await page.isEnabled('#ec-input_per_million'));
    await fill('input_per_million','12');await click('#ec-replacePrice');
    assert.equal(await page.inputValue('#ec-input_per_million'),'1.25');assert(await page.isDisabled('#ec-input_per_million'));
    await click('#ec-replacePrice');
    await fill('input_per_million','7.25');accept=false;await click('#ec-save');accept=true;
    assert.match(confirmations.at(-1),/计费规则会被移除/);assert.equal(writes.at(-1).action,'reserve_price');
    assert.equal((await save('profile')).input_per_million,7.25);
    await click('#ec-clearFilters');assert.equal(await profiles.count(),129);
    await click('#ec-openQuota');await page.locator('#quotaDialog').waitFor();
    await page.keyboard.press('Escape');await page.locator('#quotaDialog').waitFor({state:'hidden'});
    await click('#ec-addProfile');assert.equal(await page.inputValue('#ec-cached_input_per_million'),'');
    await page.selectOption('#ec-effort','high');assert.equal(await page.inputValue('#ec-input_per_million'),'');
    await page.selectOption('#ec-kind','subscription');await fill('unit','%');await fill('reserve','0.05');await fill('source','会员权益');
    const profile=await save('profile');assert.equal(profile.input_per_million,null);assert.equal(profile.reserve,.05);assert.equal(profile.effort,'high');
    await click('#ec-addBalance');await fill('unit','%');await fill('amount','88.7500000001');await fill('source','后台快照');
    assert.equal((await save('balance')).amount,88.7500000001);
    await click('#ec-tab-receipts');await click('#ec-importReceipt');
    const header='provider,receipt_id,unit,amount,source,run_id\n',bill='studio,008,CNY,2.5,"账单, 12 月",';
    await fill('bill',header+bill+'\nstudio,008,CNY,1,不同金额,');await click('#ec-preview');
    assert.match(await box.locator('[role=alert]').innerText(),/冲突/);assert(await page.isDisabled('#ec-save'));
    await page.setInputFiles('#ec-file',{name:'bill.csv',mimeType:'text/csv',buffer:Buffer.from(header+bill+'\n'+bill)});
    await page.waitForFunction(()=>$('ec-bill').value.endsWith('月",'));
    await click('#ec-preview');await snap('receipt-import');
    assert.equal(await box.locator('.ec-preview tbody tr').count(),1);
    conflict=true;await click('#ec-save');await box.locator('[role=alert]').waitFor();
    assert.match(await page.inputValue('#ec-bill'),/008/);assert(await page.isEnabled('#ec-save'));
    const charged=await save('receipts');assert.deepEqual(charged.rows,[{provider:'studio',receipt_id:'008',unit:'CNY',amount:2.5,source:'账单, 12 月'}]);
    await click('#ec-tab-stats');assert.match(await box.innerText(),/75%/);
    assert.match(await box.innerText(),/覆盖 67%/);
    assert.match(await box.innerText(),/2 次，其中费用不全 1 次/);
    assert.match(await box.innerText(),/6 \/ 4/);assert.match(await box.innerText(),/未记录返工/);
    await page.selectOption('#ec-task','creative');assert.match(await box.innerText(),/点数/);assert.doesNotMatch(await box.innerText(),/75%/);
    await page.selectOption('#ec-task','');await snap('history');
    await page.setViewportSize({width:375,height:740});await click('#ec-tab-wallets');
    assert(await box.evaluate(d=>d.scrollWidth<=d.clientWidth+1));await snap('narrow-wallets');
    await click('#ec-tab-project');
    assert(await box.evaluate(d=>d.scrollWidth<=d.clientWidth+1));await snap('narrow');
    await page.keyboard.press('Escape');await box.waitFor({state:'hidden'});
    assert.equal(await page.inputValue('#directorNote'),'应保留尚未提交的模板修改');
    await page.setViewportSize({width:1250,height:860});await page.keyboard.press('Escape');
    await page.evaluate(()=>MWTeam.openSettings('team'));await click('#teamBudgetGroup>summary');await click('#teamEconomy');
    await page.locator('#ec-addBudget').waitFor();assert.deepEqual(errors,[]);
    console.log('PASS director + project settings, retained template, budgets, unpriced data, review, release, profile, balance, linked receipt, CSV parsing, duplicate and conflict, task filter, desktop/narrow');
    console.log('PASS purchase batches and wallet aliases, cash units, unknown and zero, subscription, cash estimates, 129 price rows, source/model search, tiered pricing protection and explicit replacement');
  }catch(e){console.error(errors);await page.screenshot({path:path.join(out,'diagnostic.png')});throw e;}
  finally{await browser.close();}
}
main().catch(e=>{console.error(e);process.exitCode=1;});
