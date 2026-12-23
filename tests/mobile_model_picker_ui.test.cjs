// Exercise phone/WebView selection with a stubbed desktop and no upstream model calls.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('./browser_env.cjs').loadPlaywright();
const web = path.resolve(__dirname, '../mobile_remote/web');
const catalog = [{id:'old-default',selectable:false}, {id:'gpt-one'}, {id:'gpt-two',label:'第二个模型'}, {id:'wild-*'}];
const boot = {version:'0.6.52',remote_version:'1.7.0',projects:[{id:'p1',name:'项目'}],
  default_provider:'api',default_model:'old-default',providers:[
    {id:'api',kind:'api',label:'主来源',configured:true,model:'removed',models:catalog},
    {id:'bound',kind:'cli_api',label:'复用来源',configured:true,api_source_id:'api',models:[]},
    {id:'cli',kind:'cli',label:'CLI',configured:true,models_loaded:false,models:['preview']},
    {id:'other',kind:'api',label:'未配置',configured:false,models:['fixture']}]};
const chat = {id:'c1',project_id:'p1',title:'旧会话',provider:'api',model:'retired-model',messages:[],team_selection:null};
const chats = new Map([[chat.id,chat]]), posts = [], gets = [], errors = [];
const preset = {mode:'preset',id:'preset',name:'常用组'};
let failSelection = false;

(async () => {
  const browser = await chromium.launch({channel:'msedge',headless:true});
  try {
    const page = await browser.newPage({viewport:{width:390,height:844},isMobile:true,serviceWorkers:'block'});
    page.setDefaultTimeout(7000);
    page.on('pageerror', e => errors.push(e.message));
    await page.route('http://mw.test/mw/**', async route => {
      const request = route.request(), url = new URL(request.url()), name = url.pathname.slice('/mw/'.length);
      if (!name.startsWith('api/')) return route.fulfill({path:path.join(web,name || 'index.html')});
      const respond = (json,status=200) => route.fulfill({status,json});
      if (request.method() === 'GET') {
        gets.push(url);
        if (name === 'api/bootstrap') return respond(boot);
        if (name === 'api/chats/recent' || name === 'api/chats') return respond({chats:[...chats.values()]});
        if (name === 'api/runs/active') return respond({runs:[]});
        if (name === 'api/chat') return respond({chat:chats.get(url.searchParams.get('id'))});
        if (name === 'api/effort') return respond({mode:'none',options:[]});
        if (name === 'api/model-frequencies') return respond({entries:[['bound','gpt-two',19],['api','gemini-4-neon-high',7]]});
        if (name === 'api/team/presets') return respond({presets:[preset],history:[{id:'hist',name:'之前的组'}]});
        if (name === 'api/models') {
          const owner = url.searchParams.get('provider');
          if (boot.providers[0].picker_filtered) {
            const row=boot.providers.find(p=>p.id===owner);
            const related=boot.providers.filter(p=>p.id===owner||p.api_source_id===owner);
            return respond({models:row.models,source_catalogs:Object.fromEntries(related.map(p=>[p.id,p.models]))});
          }
          if (owner === 'api') return respond({models:url.searchParams.has('refresh') ? [...catalog,'newly-published'] : catalog});
          if (owner === 'cli') return respond({models:['native-one','native-two']});
          throw Error('unexpected catalog owner ' + owner);
        }
      } else {
        const body = request.postDataJSON(); posts.push({name,body});
        if (name === 'api/chats') {
          const result = {id:'c'+(chats.size+1),...body,messages:[],team_selection:null};
          chats.set(result.id,result); return respond({chat:result});
        }
        if (name === 'api/chat/update') {
          const record = chats.get(body.id); Object.assign(record,body);
          const {team_selection,...header} = record; return respond({chat:header});
        }
        if (name === 'api/team/selection') {
          if (failSelection) { failSelection = false; return respond({error:'配置已删除',code:'upstream_error'},400); }
          const record = chats.get(body.chat_id);
          record.team_selection = body.selection?.mode === 'preset' ? preset : body.selection;
          return respond({selection:record.team_selection});
        }
        if (name === 'api/send') return respond({run_id:'fixture-run'});
      }
      return respond({error:'unsupported'},404);
    });
    const open = () => page.locator('#pickerToggle').click();
    const model = (provider,id) => page.locator('#pickerList').locator('[data-provider="'+provider+'"][data-model="'+id+'"]');
    await page.goto('http://mw.test/mw/#token=picker-fixture');
    await page.locator('[data-chat-id="c1"]').click();
    await page.locator('#chatMeta').click();
    assert.match(await page.locator('#pickerToggle').textContent(), /retired-model/);
    await model('cli','native-two').waitFor();
    const frequent = model('bound','gpt-two');
    await frequent.getByText(/提交 19 次/).waitFor();
    assert.equal(await page.locator('#pickerList [data-model]').first().getAttribute('data-provider'),'bound');
    assert.ok(await model('api','old-default').isDisabled());
    assert.ok(await model('api','wild-*').isDisabled());
    assert.ok(await model('other','fixture').isDisabled());
    await page.locator('#pickerSource').selectOption('bound');
    await page.locator('#pickerRefresh').click();
    await model('bound','newly-published').waitFor();
    await page.locator('#pickerSearch').fill('newly-published');
    await model('bound','newly-published').click();
    await page.locator('#saveChat').click();
    await page.waitForFunction(() => document.querySelector('#chatMeta').textContent.includes('newly-published'));
    assert.equal(chat.provider,'bound');
    assert.ok(gets.some(url => url.searchParams.get('provider')==='api' && url.searchParams.get('refresh')==='1'));
    await page.locator('#chatMeta').click();
    await page.locator('#pickerSource').selectOption('bound');
    await page.locator('#pickerSearch').fill('exact-private-id');
    await page.getByRole('button',{name:/使用精确 ID · exact-private-id/}).click();
    await page.locator('#saveChat').click();
    await page.waitForFunction(() => document.querySelector('#chatMeta').textContent.includes('exact-private-id'));
    // The desktop can change this chat while the phone is only editing its title.
    await page.locator('#chatOptions').click();
    chat.model = 'desktop-switch'; chat.team_selection = preset;
    await page.evaluate(() => window.dispatchEvent(new Event('mw-resume')));
    await page.waitForFunction(() => document.querySelector('#chatMeta').textContent.includes('常用组'));
    await page.locator('#editTitle').fill('仅改标题'); await page.locator('#saveChat').click();
    await page.waitForFunction(() => document.querySelector('#chatTitle').textContent==='仅改标题');
    assert.deepEqual(posts.at(-1),{name:'api/chat/update',body:{id:'c1',title:'仅改标题'}});
    assert.equal(chat.model,'desktop-switch'); assert.equal(chat.team_selection.id,'preset');
    await page.locator('#prompt').fill('团队发送'); await page.locator('#send').click();
    await page.waitForFunction(() => !document.querySelector('#prompt').value);
    const send = posts.find(row => row.name==='api/send').body;
    assert.equal(send.mode,'team'); assert.deepEqual(send.team_config,{mode:'preset',id:'preset'}); assert.ok(!Object.hasOwn(send,'effort'));
    await page.locator('#chatMeta').click(); await model('api','gpt-one').click(); await page.locator('#saveChat').click();
    await page.waitForFunction(() => document.querySelector('#chatMeta').textContent.includes('gpt-one'));
    assert.equal(chat.team_selection,null);
    await page.locator('#back').click(); await page.locator('#newChat').click();
    assert.match(await page.locator('#pickerToggle').textContent(),/gpt-one/);
    await open(); await page.locator('#pickerKind').selectOption('team');
    await page.locator('[data-team-mode="history"]').waitFor();
    await page.locator('[data-team-mode="preset"]').click();
    failSelection = true; await page.locator('#create').click();
    await page.waitForFunction(() => document.querySelector('#toast').textContent.includes('会话已创建'));
    assert.equal(chats.size,2); assert.equal(chats.get('c2').team_selection,null);
    assert.equal(await page.locator('#pendingPanel').isHidden(),true);
    // A cold native CLI can list one preview model while the user's chosen default is another.
    boot.default_provider = 'cli'; boot.default_model = 'native-two';
    boot.providers[2].exclude_auto=true;
    await page.reload();await page.locator('#chatMeta:enabled').waitFor();await page.locator('#back').click();
    await page.locator('#newChat').click();
    assert.doesNotMatch(await page.locator('#pickerToggle').textContent(),/native-two|preview/);
    delete boot.providers[2].exclude_auto;
    await page.reload(); await page.locator('#chatMeta:enabled').waitFor(); await page.locator('#back').click();
    await page.locator('#newChat').click();
    assert.match(await page.locator('#pickerToggle').textContent(), /native-two/);
    await page.locator('#create').click(); await page.locator('#newDialog').waitFor({state:'hidden'});
    assert.deepEqual([chats.get('c3').provider,chats.get('c3').model],['cli','native-two']);
    boot.providers.forEach(p=>Object.assign(p,{picker_filtered:true,models_loaded:true}));
    const [apiSource, binding, native, unavailable]=boot.providers;
    apiSource.picker_label='中转 · Pro'; binding.picker_label='中转 · Pro · Codex';
    apiSource.models=[{id:'gemini-4-neon',effort_variants:{high:'gemini-4-neon-high'},picker_rank:30,picker_brand:'Gemini'},
      {id:'gpt-6-sol',picker_rank:20,picker_brand:'GPT'},{id:'gpt-6.2-astra',picker_rank:10,picker_brand:'GPT'}];
    binding.models=[];native.models=[];unavailable.picker_unavailable=true;
    chat.provider='api';chat.model='gemini-4-neon-high';
    await page.reload();await page.locator('#chatMeta:enabled').waitFor();await page.locator('#back').click();await page.locator('[data-chat-id="c1"]').click();await page.locator('#chatMeta').click();
    await page.getByText(/提交 7 次/).waitFor();
    const choices=page.locator('#pickerList [data-model]');
    assert.deepEqual(await choices.evaluateAll(rows=>rows.map(row=>row.dataset.model)),['gemini-4-neon','gpt-6.2-astra','gpt-6-sol']);
    assert.match(await page.locator('#pickerToggle').textContent(),/gemini-4-neon · 中转 · Pro/);
    assert.equal(await model('api','gemini-4-neon').getAttribute('aria-pressed'),'true');
    assert.equal(await page.locator('#pickerSource option[value="other"]').count(),0);
    await page.locator('#pickerSource').selectOption('api');await page.locator('#pickerSearch').fill('retired-model');
    assert.equal(await page.getByRole('button',{name:/使用精确 ID/}).count(),0);
    assert.deepEqual(errors,[]);
    console.log('mobile_model_picker_ui OK: full catalog, owner refresh, current/default, exact ID, concurrent title edit, team send/clear and partial create');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
