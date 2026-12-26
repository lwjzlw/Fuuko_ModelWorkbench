// Real HTTP, SQLite, and Edge. Only the isolated team fixture and synthetic usage are used.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const cp=require('child_process'),path=require('path'),assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..'),out=env.outputDir('economy-http');
const delay=ms=>new Promise(r=>setTimeout(r,ms));
let child,browser;
const fixture=[
  "import json,sys",
  "sys.path.insert(0,sys.argv[1])",
  "from test_team_runtime_integration import TeamRuntimeIntegrationTests",
  "t=TeamRuntimeIntegrationTests()",
  "t.setUp()",
  "try:",
  "    project=t.project['id']",
  "    e=t.app.economy",
  "    e.update(project,dict(action='wallet',provider='team_a',kind='metered',unit='CNY',face=100,gift=10,cash_unit='CNY',paid=50,list_price=90,period='trial-001',source='synthetic order'))",
  "    e.update(project,dict(action='profile',provider='team_a',model='fixture-model',effort='',kind='metered',unit='CNY',source='synthetic price'))",
  "    tiers=[dict(up_to=32000,input_per_million=2.35,output_per_million=7.65),dict(up_to=None,input_per_million=4.25,output_per_million=11)]",
  "    e.seed([], [dict(provider='team_b',model='fixture-model',kind='metered',unit='CNY',source='synthetic hourly',details='Synthetic tiered tariff',peak=dict(tiers=tiers),offpeak=dict(input_per_million=1.05,cached_input_per_million=.11,cache_write_per_million=.55,output_per_million=2.05),no_write_charge=False)])",
  "    e.reserve(project,'test-run','team_a','fixture-model',task='research')",
  "    e.observe('test-run',{'type':'usage','protocol':'responses','step':1,'usage':{'input_tokens':173,'output_tokens':32}})",
  "    e.finish('test-run','complete')",
  "    print(json.dumps(dict(port=t.httpd.server_port,token=t.app.token,project=project,chat=t.chat['id'])),flush=True)",
  "    sys.stdin.readline()",
  "finally:",
  "    t.tearDown()"
].join('\n');
async function main(){
  child=cp.spawn(env.pythonExe(),['-B','-c',fixture,path.join(root,'tests'),'--serve-ui'],{
    windowsHide:true,stdio:['pipe','pipe','pipe'],env:{...process.env,MW_TEAM_RUNTIME_FIXTURE:'',PYTHONIOENCODING:'utf-8'}});
  let stdout='',stderr='',session;
  child.stdout.on('data',b=>stdout+=b);child.stderr.on('data',b=>stderr+=b);
  for(let i=0;i<250;i++){
    const line=stdout.split(/\r?\n/).find(x=>x.startsWith('{')&&x.includes('"port"'));
    if(line){session=JSON.parse(line);break;}
    if(child.exitCode!==null)break;await delay(60);
  }
  assert(session,stderr||'fixture unavailable');
  const errors=[],base='http://127.0.0.1:'+session.port;
  browser=await chromium.launch({channel:'msedge',headless:true});
  const p=await browser.newPage({viewport:{width:1280,height:880}});p.setDefaultTimeout(12000);
  p.on('pageerror',e=>errors.push(e.message));p.on('dialog',d=>d.accept());
  await p.route('**/*',route=>new URL(route.request().url()).origin===base?route.continue():route.abort());
  await p.goto(base+'/#token='+session.token+'&chat='+session.chat);
  await p.waitForFunction(id=>state.chat?.id===id&&activeRuns.timer,session.chat);
  const snapshot=()=>p.evaluate(id=>api('/api/team/economy?'+new URLSearchParams({project_id:id})),session.project);
  const initial=await snapshot();
  assert(initial.routes.find(r=>r.provider==='team_a'&&r.model==='fixture-model'));
  assert.equal(initial.runs[0].actual,null);
  await p.evaluate(()=>MWEconomy.open('research'));
  const box=p.locator('#teamEconomyDialog');
  const click=id=>p.click('#ec-'+id),fill=(k,v)=>p.fill('#ec-'+k,v);
  const save=async()=>{
    await click('save');await p.waitForFunction(()=>!$('ec-save')||document.querySelector('#teamEconomyDialog [role="alert"]'));
    if(await p.locator('#ec-save').count())throw Error(await box.innerText());
    return snapshot();
  };
  await click('tab-profiles');await click('addProfile');
  await p.selectOption('#ec-provider','team_a');await p.selectOption('#ec-model','fixture-model');
  await p.selectOption('#ec-kind','metered');await fill('unit','CNY');await fill('input_per_million','2.75');
  await fill('cache_write_per_million','1.375');
  await fill('reserve','1');await fill('source','合成价目表');
  const profile=(await save()).profiles.find(r=>r.provider==='team_a'&&r.model==='fixture-model');
  assert.equal(profile.input_per_million,2.75);assert.equal(profile.output_per_million,null);
  assert.equal(profile.cache_write_per_million,1.375);
  await p.selectOption('#ec-filterSource','team_b');
  await box.locator('.ec-prices .ec-usage summary').first().click();
  assert.match(await box.innerText(),/高峰 · ≤ 32000 token · 输入 2.35/);
  assert.match(await box.innerText(),/高峰 · > 32000 token · 输入 4.25/);
  assert.match(await box.innerText(),/非高峰 · 全部 token · 输入 1.05/);
  await box.locator('.ec-prices button').first().click();
  assert.equal(await box.locator('.ec-special tbody tr').count(),3);
  assert(await p.isDisabled('#ec-cache_write_per_million'));
  await box.screenshot({path:path.join(out,'hourly-tiers.png')});
  await fill('reserve','2.5');
  const hourly=(await save()).profiles.find(r=>r.provider==='team_b');
  assert.equal(hourly.reserve,2.5);assert.equal(hourly.peak.tiers[1].input_per_million,4.25);
  assert.equal(hourly.offpeak.cache_write_per_million,.55);assert.equal(hourly.details,'Synthetic tiered tariff');
  await click('addBalance');await fill('unit','CNY');await fill('amount','31.8');await fill('source','合成余额');
  assert.equal((await save()).balances[0].amount,31.8);
  await click('tab-wallets');
  assert.match(await box.innerText(),/50 CNY/);
  assert.match(await box.innerText(),/31.8 CNY/);
  await box.getByText('校准本期',{exact:true}).first().click();
  await fill('paid','80');await fill('source','合成订单校准');
  const revised=await save();
  assert.equal(revised.wallet_history.length,1);
  assert.equal(revised.wallets[0].cash_rate,.8);assert.equal(revised.wallets[0].remaining,31.8);
  assert.equal(revised.cash_totals.find(r=>r.unit==='CNY').paid,80);
  await click('addWallet');await p.selectOption('#ec-provider','team_a');await p.selectOption('#ec-kind','metered');
  await fill('period','trial-002');await fill('unit','CNY');await fill('face','120');await fill('gift','20');
  await fill('paid','72');await fill('cash_unit','CNY');await fill('source','合成购入记录');
  const batches=await save();
  assert.equal(batches.wallet_history.length,2);assert.equal(batches.wallets[0].cash_rate,.6);
  assert.equal(batches.wallets[0].list_price,null);
  assert.equal(batches.cash_totals.find(r=>r.unit==='CNY').paid,152);
  await click('walletHistory>summary');await box.screenshot({path:path.join(out,'wallets.png')});
  await click('tab-project');await click('addBudget');await fill('unit','CNY');await fill('budget','12');
  assert.equal((await save()).totals.find(r=>r.unit==='CNY').budget,12);
  await box.getByText('补回执',{exact:true}).click();await fill('receipt_id','R-1001');
  assert.equal(await p.inputValue('#ec-unit'),'CNY');
  await fill('amount','1.25');await fill('source','合成账单');
  assert.equal((await save()).runs[0].actual,1.25);
  await box.getByText('评价',{exact:true}).click();await p.selectOption('#ec-success','yes');
  await fill('quality','96');await fill('rework','0.15');
  assert.equal((await save()).stats[0].expected,1.4);
  await click('tab-receipts');await click('importReceipt');
  await fill('bill',JSON.stringify([{provider:'team_a',receipt_id:'R-1001',unit:'CNY',amount:1.25,source:'合成账单',run_id:'test-run'}]));
  await click('preview');
  const after=await save();assert.equal(after.receipts.length,1);
  const total=after.totals.find(r=>r.unit==='CNY');
  assert.equal(total.available,10.75);assert.equal(total.actual,1.25);
  assert.equal(after.cash_totals.find(r=>r.unit==='CNY').paid,152);
  assert.equal(after.runs[0].cash_estimate,.625);assert.equal(after.runs[0].cash_unit,'CNY');
  await click('tab-project');await box.locator('.ec-usage summary').first().click();
  assert.match(await box.innerText(),/0.625 CNY/);
  assert.match(await box.innerText(),/输入 token 173/);assert.match(await box.innerText(),/输出 token 32/);
  await box.screenshot({path:path.join(out,'project.png')});
  await click('tab-stats');await box.screenshot({path:path.join(out,'stats.png')});
  assert.deepEqual(errors,[]);
  console.log('PASS real isolated GET/POST, route pricing, balance, budget, linked receipt, quality, review, expected cost and duplicate import. Synthetic usage and account only.');
  console.log('PASS same-batch correction, new purchase and snapshot balances. Purchases 152 CNY, project charges 1.25 CNY, remaining budget 10.75 CNY, start-time rate 0.5, estimated cash 0.625 CNY.');
  console.log('PASS cache-write price persisted and a combined time-based and tiered tariff preserved on reserve-only edit.');
}
main().catch(e=>{console.error(e);process.exitCode=1;}).finally(async()=>{
  if(browser)await browser.close();
  if(child&&child.exitCode===null){child.stdin.end('\n');for(let i=0;i<100&&child.exitCode===null;i++)await delay(100);if(child.exitCode===null)child.kill();}
});
