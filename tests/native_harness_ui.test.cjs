// Exercise the actual source editor against an in-memory API, with all network requests intercepted.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const env = require('./browser_env.cjs');
const {chromium} = env.loadPlaywright();
const output = env.outputDir('native-harness');
const assets = path.resolve(__dirname, '../static') + path.sep;
const origin = 'http://127.0.0.1:18088';
const source = {id: 'alpha', label: '来源甲', protocol: 'responses', configured: true, picker_filtered: true,
  base_url: 'https://example.invalid', model: 'listed', models: [{id: 'listed', capabilities: ['text', 'tools']}],
  options: {temperature: 0.4}, model_overrides: {'Manually/Typed': {max_output_tokens: 4096}}};
const sources = [source, {...source, id: 'beta', label: '来源乙'}];
sources.push({id:'local_cli',label:'本机模拟 CLI',kind:'cli',protocol:'cli_agy',model:'listed',models:['listed'],configured:true,readonly:true,builtin:true});
const project = {id: 'a'.repeat(32), name: '临时测试', path: 'D:/Synthetic/Example', kind: 'regular', archived: false};
const chat = {id: 'b'.repeat(32), title: '工作流', project_id: project.id, provider: 'alpha', model: 'listed',
  origin: 'human', messages: [], links: [], archived: false};
const builtin = {style: 'balanced', steering: 'immediate', verification: 'targeted', readback: 'adaptive'};
const classic = {style: 'classic', steering: 'next_step', verification: 'classic', readback: 'classic'};
const posts = [], errors = [];
async function serve(route){
  const req = route.request(), url = new URL(req.url());
  if(url.origin !== origin)return route.abort();
  const reply = json => route.fulfill({json});
  if(url.pathname === '/api/bootstrap')return reply({providers:sources, projects:[project], default_provider:'alpha',
    default_model:'listed', default_mode:'full'});
  if(url.pathname === '/api/chats')return reply({chats:[chat]});
  if(url.pathname === '/api/chat')return reply({chat});
  if(url.pathname === '/api/runs/active')return reply({runs:[]});
  if(url.pathname === '/api/providers'){
    const body = req.postDataJSON(), target = sources.find(row => row.id === body.id);
    posts.push(body);
    Object.assign(target, body);
    if(!Object.keys(target.harness || {}).length)delete target.harness;
    return reply({provider:target, providers:sources});
  }
  if(url.pathname.startsWith('/api/'))return reply({ok:true, items:[], chats:[], types:[], api_sources:[], runs:[]});
  const file = path.resolve(assets, url.pathname === '/'?'index.html':decodeURIComponent(url.pathname.slice(1)));
  if(!file.startsWith(assets)||!fs.existsSync(file))return route.fulfill({status:404,body:''});
  return route.fulfill({path:file});
}

(async()=>{
  const browser = await chromium.launch({channel:'msedge',headless:true});
  try{
    const page = await browser.newPage({viewport:{width:1280,height:900},serviceWorkers:'block'});
    page.setDefaultTimeout(9000);
    page.on('pageerror', e=>errors.push(e.message));
    await page.route('**/*',serve);
    await page.goto(origin+'/#token=synthetic&chat='+chat.id);
    await page.waitForFunction(id=>typeof state!=='undefined' && state.chat?.id===id,chat.id);
    await page.evaluate(()=>openProviderSettings('alpha'));
    const panel = page.locator('#providerHarness'), field = name=>page.locator('#providerHarness'+name);
    const change = (name,value)=>field(name).selectOption(value);
    const model = async id=>{await change('Scope','model');await field('Model').fill(id);};
    const save = async()=>{
      const before=posts.length;
      const done=page.waitForResponse(response=>response.url()===origin+'/api/providers');
      await page.click('#saveProvider');await done;
      await page.waitForFunction(()=>!document.querySelector('#saveProvider').disabled);
      assert.equal(posts.length,before+1);return posts.at(-1);
    };
    const reset=async name=>{
      await field('Reset').locator('summary').click();
      await field(name).click();
    };
    assert(await field('Style').isVisible());
    assert(await page.locator('#providerEndpoint').isHidden());
    assert(await page.locator('#providerDefaultModel').isVisible());
    assert(await page.locator('#providerTemplate').isHidden());
    await page.locator('#providerDialog').screenshot({path:path.join(output,'source.png')});
    assert.equal(await field('Style').inputValue(),'balanced');
    assert.equal(await field('Model').isVisible(),false);
    await change('Style','guided');
    await change('Verification','off');
    await change('Readback','advisory');
    await model('bad*');
    assert(await field('Style').isDisabled());
    await field('Model').fill('Manually/Typed');
    assert.equal(await field('Style').inputValue(),'');
    assert.match(await field('Style').locator('option:checked').innerText(),/继承.*引导/);
    await change('Style','autonomous');
    await change('Verification','classic');
    await change('Verification','');
    await field('Model').fill('manually/typed');
    assert.equal(await field('Style').inputValue(),'');
    assert.equal(await field('Builtin').textContent(),'固定为内置设置');
    await reset('Builtin');
    await field('Model').fill('listed');
    await reset('Classic');
    assert.equal(await field('Steering').inputValue(),'next_step');
    await field('Model').fill('Manually/Typed');
    assert.equal(await field('Style').inputValue(),'autonomous');
    assert.equal(posts.length,0);
    await panel.screenshot({path:path.join(output,'model.png')});
    const first = await save();
    assert.deepEqual(first.harness,{default:{style:'guided',verification:'off',readback:'advisory'},
      models:{'Manually/Typed':{style:'autonomous'},'manually/typed':builtin,listed:classic}});
    assert.deepEqual(first.options,{temperature:0.4});
    assert.deepEqual(first.model_overrides,{'Manually/Typed':{max_output_tokens:4096}});
    assert.equal(first.model,'listed');
    assert.equal(first.key,'');
    assert.equal(await field('Style').inputValue(),'guided');
    await change('Scope','model');
    assert.equal(await field('List').locator('option[value="Manually/Typed"]').count(),1);
    await page.locator('.provider-source-row').filter({hasText:'来源乙'}).click();
    await model('Manually/Typed');
    assert.equal(await field('Style').inputValue(),'');
    assert.match(await field('Style').locator('option:checked').innerText(),/继承.*均衡/);
    await page.locator('#providerConnection>summary').click();
    await page.selectOption('#providerProtocol','cli_claude');
    assert.equal(await panel.isVisible(),false);
    await page.locator('.provider-source-row').filter({hasText:'来源甲'}).click();
    await reset('Classic');
    await model('Manually/Typed');
    assert.equal(await field('Style').inputValue(),'autonomous');
    assert.match(await field('Verification').locator('option:checked').innerText(),/继承.*原有提醒/);
    await reset('Inherit');
    await field('Model').fill('manually/typed');
    assert.equal(await field('Verification').inputValue(),'targeted');
    await reset('Inherit');
    await field('Model').fill('listed');
    await reset('Inherit');
    assert.deepEqual((await save()).harness,{default:classic});
    await page.setViewportSize({width:390,height:844});
    await panel.screenshot({path:path.join(output,'narrow.png')});
    assert(await panel.evaluate(node=>node.scrollWidth<=node.clientWidth+1));
    await reset('Builtin');
    assert.deepEqual((await save()).harness,{});
    assert.equal(await field('Style').inputValue(),'balanced');

    assert(await page.locator('#providerList').isHidden());
    await page.selectOption('#providerCompact','local_cli');
    assert(await page.locator('#providerOpenCliSettings').isVisible());
    assert(await panel.isHidden());
    assert(await page.locator('#providerConnection').isHidden());
    assert(await page.locator('#providerAdvanced').isHidden());
    await page.click('#addProvider');
    assert(await page.locator('#providerTemplate').isVisible());
    assert(await page.locator('#providerEndpoint').isVisible());
    assert(await page.locator('#providerApiKey').isVisible());
    await page.locator('#providerDialog').screenshot({path:path.join(output,'new-narrow.png')});
    await page.locator('#providerName').fill('测试');
    await page.locator('#providerConnection>summary').click();
    await page.click('#saveProvider');
    assert.equal(posts.length,3);
    assert(await page.locator('#providerEndpoint').isVisible());
    assert.deepEqual(errors,[]);
    console.log('PASS: exact model, source isolation, inheritance, overrides, reset, classic, native-only, 3 saves, narrow screen');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
