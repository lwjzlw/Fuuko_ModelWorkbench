// Exercise the actual shell with a private, empty server. Never send to a model.
const env = require('./browser_env.cjs'), {chromium} = env.loadPlaywright();
const fs = require('fs'), os = require('os'), path = require('path');
const assert = require('node:assert/strict'), {spawn} = require('node:child_process');
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
const root = path.resolve(__dirname, '..'), output = env.outputDir('interactions');
const data = fs.mkdtempSync(path.join(os.tmpdir(), 'mw-interactions-'));
let browser, server, session, base;

async function main() {
  const model = {id:'gpt-6.2-astra',capabilities:['text','tools'],verified:true};
  const fixture = {id:'fixture', label:'本机测试', vendor:'Synthetic', protocol:'chat_completions', base_url:'http://127.0.0.1:1/v1',
                   model:model.id, auth:{mode:'none'}, models:[model]};
  fs.writeFileSync(path.join(data, 'providers.json'), JSON.stringify({schema_version:1, providers:[fixture]}));
  fs.writeFileSync(path.join(data, 'settings.json'), JSON.stringify({default_provider:fixture.id, default_model:fixture.model}));
  fs.writeFileSync(path.join(data, 'memory_settings.json'), JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false}));
  server = spawn(env.pythonExe(), ['-B', path.join(root,'server.py'), '--data-dir', data, '--idle-seconds','0'],
    {cwd:root, windowsHide:true, env:{...process.env, MODELWORKBENCH_AGY_CLI:'0'}, stdio:['ignore','ignore','pipe']});
  let stderr = '';
  server.stderr.on('data', b => stderr += b);
  for (let i=0; i<125 && server.exitCode===null; i++) {
    try { session = JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8')); break; } catch {}
    await delay(100);
  }
  assert(session, stderr);
  base = 'http://127.0.0.1:' + session.port;
  browser = await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', headless:true});
  const page = await browser.newPage({viewport:{width:1280,height:800}, reducedMotion:'no-preference'});
  page.setDefaultTimeout(6500);
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/api/send', route => { errors.push('unexpected send'); return route.abort(); });
  await page.goto(base + '/#token=' + session.token);
  await page.waitForFunction(() => state.project && state.projectChats.has(state.project.id) &&
                                   state.connected && document.documentElement.dataset.palette);
  assert(await page.evaluate(() => [...document.styleSheets].some(sheet=>sheet.href?.endsWith('/interactions.css'))));
  const style = (selector, prop, pseudo=null) => page.locator(selector).evaluate(
    (node,[key,after]) => getComputedStyle(node,after)[key], [prop,pseudo]);
  const trigger = '.project-tree-toolbar .mw-menu-trigger', menu = '#actions-openOrganization';
  const send = page.locator('#sendMessage'), prompt = page.locator('#promptInput');
  const snapshot = name => page.screenshot({path:path.join(output, name+'.png')});
  assert(await send.isDisabled());
  await prompt.fill('一份尚未发送的草稿');
  await page.waitForFunction(() => !document.querySelector('#sendMessage').disabled);
  await delay(230);
  assert.notEqual(await style('#composer','boxShadow'),'none');
  const rect = await send.boundingBox();
  await send.hover();
  await delay(210);
  assert.notEqual(await style('#sendMessage','boxShadow'),'none');
  await page.mouse.down();
  await delay(110);
  assert.match(await style('#sendMessage','boxShadow'), /inset/);
  assert(Number(await style('#sendMessage svg','scale')) < 1);
  assert.deepEqual(await send.boundingBox(), rect, 'pointer target must not move');
  // Release outside the button to cancel the click.
  await page.mouse.move(5,5);
  await page.mouse.up();
  await page.locator('#draftStatus').waitFor();
  await delay(230);
  assert.deepEqual(await send.boundingBox(),rect,'autosave must not move the composer');
  assert.equal(await prompt.inputValue(),'一份尚未发送的草稿');
  await page.locator('#newProject').click();
  await page.locator('#projectDialog[open]').waitFor();
  assert.equal(await style('#projectDialog','animationName'),'mw-surface-in');
  await page.keyboard.press('Escape');
  await page.locator('#projectDialog').waitFor({state:'hidden'});
  const opener = page.locator(trigger);
  await opener.press('ArrowDown');
  assert.equal(await opener.getAttribute('aria-expanded'),'true');
  assert.equal(await style(menu,'animationName'),'mw-surface-in');
  assert.equal(await style(menu+' button:focus-visible','outlineStyle'),'solid');
  await delay(210);
  await snapshot('menu-keyboard');
  await page.keyboard.press('Escape');
  assert.equal(await opener.getAttribute('aria-expanded'),'false');
  assert.equal(await style(trigger,'outlineStyle'),'solid');
  await page.locator('#sidebarViewRecent').click();
  assert.equal(await page.locator('#sidebarViewRecent').getAttribute('aria-selected'),'true');
  await page.locator('#sidebarViewProjects').click();
  await page.locator('#teamModeButton').click();
  await page.locator('#teamModeMenu:popover-open').waitFor();
  assert.equal(await style('#teamModeMenu','animationName'),'mw-surface-in');
  await page.keyboard.press('Escape');
  await page.locator('#teamModeMenu').waitFor({state:'hidden'});
  await page.evaluate(() => {
    themeState.mode='mono'; themeState.invert=true; paintTheme();
    document.getElementById('chatRunChip').hidden=false;
    document.getElementById('runStatus').hidden=false;
    document.getElementById('refreshQuota').setAttribute('aria-busy','true');
  });
  await delay(250);
  assert.equal(await page.locator('html').getAttribute('data-dark'),'true');
  assert.equal(await style('.run-status .running-dot','animationName'),'mw-breathe');
  assert.equal(await style('#chatRunChip','animationName','::before'),'mw-breathe');
  assert.equal(await style('#refreshQuota svg','animationName'),'mw-refresh');
  const normal = await style('.run-status .running-dot','backgroundColor');
  await snapshot('running-dark');
  await page.evaluate(() => {
    document.getElementById('runStatus').classList.add('waiting');
    document.getElementById('runStatusText').textContent='等待你的回答';
    document.getElementById('chatRunChip').classList.add('waiting');
    document.getElementById('chatRunChip').textContent='等你回答';
  });
  assert.notEqual(await style('.run-status .running-dot','backgroundColor'),normal);
  await page.emulateMedia({reducedMotion:'reduce'});
  await opener.click();
  for(const selector of [menu,'.run-status .running-dot','#refreshQuota svg'])
    assert.equal(await style(selector,'animationName'),'none',selector);
  assert.equal(await style('#chatRunChip','animationName','::before'),'none');
  assert.equal(await style('#sendMessage','transitionDuration'),'0s');
  assert.equal(await style('#sendMessage svg','transitionDuration'),'0s');
  await page.keyboard.press('Escape');
  await page.setViewportSize({width:390,height:730});
  await page.locator('.composer-add').click();
  const floating = page.locator('#actions-addFile');
  const bounds = await floating.boundingBox();
  assert(bounds && bounds.x >= 0 && bounds.x + bounds.width <= 390);
  assert.equal(await style('#actions-addFile','animationName'),'none');
  await snapshot('narrow-reduced');
  assert.equal(await page.locator('#errorBanner').isVisible(),false,await page.locator('#errorText').textContent());
  assert.deepEqual(errors,[]);
  console.log('interaction_details_ui OK');
}

main().catch(error => { console.error(error); process.exitCode=1; }).finally(async () => {
  if (browser) await browser.close();
  if (server && base) {
    try {
      await fetch(base+'/api/shutdown', {method:'POST', headers:{'Content-Type':'application/json',
                   'X-Workbench-Token':session.token}, body:'{}'});
    } catch {}
  }
  if (server) {
    for(let i=0;i<40 && server.exitCode===null;i++) await delay(100);
    if(server.exitCode===null) server.kill();
  }
  if(path.dirname(data)===path.resolve(os.tmpdir()) && path.basename(data).startsWith('mw-interactions-'))
    fs.rmSync(data,{recursive:true,force:true,maxRetries:5,retryDelay:150});
});
