// Real remote client in an isolated, offline WebView-sized browser. No native bridge or accounts.
'use strict';
const {chromium}=require('./browser_env.cjs').loadPlaywright();
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const web=path.join(__dirname,'../mobile_remote/web');
const handoff=fs.readFileSync(path.join(web,'../android/handoff/desktop.js'),'utf8');
const model='gpt-6.3-astra',provider='codex_cli';
const boot={version:'0.6.74',remote_version:'1.10.0',projects:[{id:'p',name:'模型工作台'}],
  default_provider:provider,default_model:model,
  providers:[{id:provider,kind:'cli',label:'Codex CLI',models:[model],model,configured:true,
    supports_input:true,supports_send_now:true,default_send_now:false,send_now_mode:'interrupt'}]};
const chat={id:'c',title:'对照最新需求，复核项目与交付情况',team_assist:true,model,provider,project_id:'p',
  messages:[{role:'user',id:'u1',content:'帮我核对手机端的按键和布局。'},
    {role:'assistant',id:'a1',content:'已经检查过输入框和会话菜单。\n\n- 草稿保留在原会话。\n- 普通会话可以直接切换模型。'}]};
const runFixture=`
  window.testRun=waiting=>{
    state.run={id:'run',status:'running',tools:[],process:new Map(),draft:'',output:'',
      waiting:waiting?{kind:'permission',call_id:'x',question:'检测到 320px 窄屏输入栏存在挤压，是否应用新的紧凑布局方案并重新截图？',
        options:['立即应用并重测','仅记录问题报告','跳过此项']}:null};
    renderChat();
  };
`;
(async()=>{
  const browser=await chromium.launch({channel:'chrome',headless:true});
  try{
    for(const app of ['1.3.4','1.4.0','1.4.1','1.4.2']){
      const page=await browser.newPage({viewport:{width:360,height:704},isMobile:true,hasTouch:true,
        userAgent:'Android MWRemote/'+app,serviceWorkers:'block',offline:true,reducedMotion:'reduce'});
      page.setDefaultTimeout(4000);
      const errors=[],posts=[];
      let failure=0;
      page.on('pageerror',e=>errors.push(e.message));
      await page.route('**/*',route=>{
        const req=route.request(),url=new URL(req.url()),name=url.pathname.slice(4)||'index.html';
        if(url.origin!=='https://remote.example.invalid'||!url.pathname.startsWith('/mw/'))return route.abort();
        if(name==='app.js')return route.fulfill({contentType:'application/javascript',
          body:fs.readFileSync(path.join(web,name),'utf8').replace('if (state.token) sync(true);',runFixture+'if (state.token) sync(true);')});
        if(!name.startsWith('api/'))return route.fulfill({path:path.join(web,name)});
        if(req.method()!=='GET')posts.push(name);
        if(failure)return route.fulfill({status:failure,json:{code:'offline',error:'Bearer fixture-secret https://example.invalid/private'}});
        const fixtures={'api/bootstrap':boot,'api/chats/recent':{chats:[chat]},'api/chats':{chats:[chat]},
          'api/chat':{chat},'api/runs/active':{runs:[]},'api/effort':{mode:'parameter',current:'high',options:[{value:'high',label:'高',status:'verified'}]},
          'api/team/presets':{presets:[],history:[]},'api/models':{models:[model]},'api/model-frequencies':{entries:[]}};
        return route.fulfill({json:fixtures[name]||{}});
      });
      const el=s=>page.locator(s),tap=s=>el(s).tap();
      const back=async()=>assert(await page.evaluate(()=>window.mwBack()));
      const menu=action=>page.evaluate(a=>window.mwWorkspaceMenu(a),action);
      const shared=()=>page.evaluate(()=>document.documentElement.classList.add('native-menu','shared-menu'));
      if(app==='1.4.2'){
        await page.goto('https://remote.example.invalid/mw/?unpaired');
        await shared();
        assert(await page.evaluate(()=>window.mwWorkspaceMenu.shared));
        assert(!await menu('new'));assert(!await menu('history'));assert(await menu());
        await page.locator('#computerActions').getByRole('button',{name:'连接电脑'}).tap();
        assert(await el('#token').isVisible());await el('#token').fill('not submitted');
        assert(!await menu('update'));assert.equal(await el('#token').inputValue(),'not submitted');
      }
      await page.goto('https://remote.example.invalid/mw/#token=test');
      await el('[data-chat-id="c"]').waitFor();
      assert.equal(await el('.app-header').isVisible(),app==='1.3.4');
      if(app!=='1.3.4'){
        await tap('#listMore');assert(await el('#sync').isVisible());assert(await el('#openFiles').isHidden());
        await back();await tap('#listMore');await tap('#settings');await el('#settingsPage').waitFor();await back();
      }
      await tap('[data-chat-id="c"]');await el('#directorOpen:enabled').waitFor();
      if(app==='1.3.4'){
        for(const id of ['chatOptions','settings','openFiles','sync'])assert(await el('#'+id).isVisible());
        await page.close();continue;
      }
      await el('#effortChip').waitFor();
      await el('#prompt').fill('保留草稿');
      await page.evaluate('window.handoff='+handoff);
      assert.equal((await page.evaluate(()=>handoff('read'))).draft,'保留草稿');
      await tap('#chatMore');await tap('#openFiles');await el('#filesDialog').waitFor();await back();
      await tap('#chatMore');await tap('#chatOptions');await el('#chatDialog').waitFor();await back();
      if(app==='1.4.1'){
        await page.evaluate(()=>document.documentElement.classList.add('native-menu'));
        assert(await el('#chatMore').isHidden());
        assert(await page.evaluate(()=>window.mwWorkspaceMenu()));
        assert(await el('#remoteActions #openFiles').isVisible());
        assert(await el('#remoteActions .workspace-updates').isVisible());
        await tap('.workspace-updates');await el('#settings-updates').waitFor();await back();
      }
      if(app==='1.4.2'){
        await shared();
        assert(await el('#back').isHidden());assert(await el('#chatMore').isHidden());
        assert(await menu());assert(await el('#openFiles').isVisible());
        assert(await el('#settings').isHidden());assert(await el('.workspace-updates').isHidden());
        await back();
        assert(await menu('update'));await el('#settings-updates').waitFor();await back();
        assert(await menu('settings'));await el('#settings-connection').waitFor();await back();
        assert(await menu('history'));await el('#chatList').waitFor();assert(await el('#newChat').isHidden());
        assert(await menu('history'));assert(await el('#search').evaluate(n=>n===document.activeElement));
        assert(await menu('new'));await el('#newDialog').waitFor();await el('#newTitle').fill('未保存');
        assert(!await menu('settings'));assert.equal(await el('#newTitle').inputValue(),'未保存');await back();
        await tap('[data-chat-id="c"]');await el('#chatMeta:enabled').waitFor();
        await page.evaluate(()=>window.dispatchEvent(new Event('offline')));
        await el('#connectionAlert').waitFor();
        assert(!await menu('new'));assert(await el('#send').isDisabled());
        assert(await el('#composerHint').isHidden());assert(await el('#connectionHelp').isHidden());
        failure=503;await tap('#connectionRetry');
        await page.waitForFunction(()=>document.querySelector('#connectionBrief').textContent.includes('不可用'));
        assert(await el('#connectionAlert').evaluate(n=>n.clientHeight<=48&&n.scrollWidth<=n.clientWidth));
        await tap('#connectionDetails summary');assert.match(await el('#connectionHelp').innerText(),/503/);
        assert(!/fixture-secret|example\.invalid/.test(await page.locator('body').innerText()));
        failure=401;await tap('#connectionRetry');
        await page.waitForFunction(()=>document.querySelector('#connectionRetry').textContent==='设置');
        await tap('#connectionRetry');assert(await el('#token').isVisible());await back();
        failure=0;await page.evaluate(()=>window.dispatchEvent(new Event('online')));
        await el('#connectionAlert').waitFor({state:'hidden'});await el('#chatMeta:enabled').waitFor();
      }
      await tap('#chatMeta');await el('#pickerPanel').waitFor();await back();
      await page.evaluate(()=>document.getElementById('settings').click());
      await el('#settingsPage').waitFor();await back();
      assert.equal(await el('#prompt').inputValue(),'保留草稿');
      for(const [width,height,waiting] of [[320,640,false],[360,380,true],[320,380,true],[640,320,true],[820,400,false]]){
        await page.setViewportSize({width,height});
        await page.emulateMedia({colorScheme:waiting&&app==='1.4.1'?'dark':'light'});
        await page.evaluate(w=>testRun(w),waiting);
        if(waiting){
          assert(await el('#attach').isHidden());assert(await el('#effortChip').isHidden());
          await el('#prompt').fill('保留草稿\n等待复核\n确认不会自动提交');
        }
        assert.equal(await el('#question').isVisible(),waiting);
        assert.equal(await el('#alternateDelivery').isVisible(),!waiting);
        const result=await page.evaluate(()=>{
          const bad=[];
          let previous=0;
          for(const selector of ['#attach','#effortChip','#stop','#alternateDelivery','#send']){
            const n=document.querySelector(selector);if(!n.getClientRects().length)continue;
            const r=n.getBoundingClientRect();
            if(r.left<previous||r.right>innerWidth||r.bottom>innerHeight||r.width<44||r.height<44)bad.push([selector,r.toJSON()]);
            previous=r.right+(selector==='#stop'?10:0);
          }
          for(const s of ['#messages','.conversation-heading','#composer','#runPanel','.composer-actions']){
            const n=document.querySelector(s);
            if(n.scrollWidth>n.clientWidth+1||n.clientHeight<25)bad.push([s,n.scrollWidth,n.clientWidth,n.clientHeight]);
          }
          for(const n of document.querySelectorAll('#choices button,#rebindDraft:not([hidden])')){
            const r=n.getBoundingClientRect(),box=n.closest('#runPanel,#composer').getBoundingClientRect();
            if(r.bottom>Math.min(innerHeight,box.bottom)+1||r.right>innerWidth||r.left<0)bad.push([n.textContent,r.toJSON()]);
          }
          if(document.querySelector('#runPanel.waiting')&&document.getElementById('messages').clientHeight<80)bad.push('message height');
          return bad;
        });
        assert.deepEqual(result,[],width+'x'+height+' '+JSON.stringify(result));
      }
      assert.deepEqual(errors,[]);assert.deepEqual(posts,[]);
      await page.close();
    }
    console.log('PASS legacy and unified shells, model, menu, draft, handoff, approvals, keyboard and landscape');
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
