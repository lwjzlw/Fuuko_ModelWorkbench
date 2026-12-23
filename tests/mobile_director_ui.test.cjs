// Touch and back-button flows against a synthetic MW gateway. No model or live credentials.
const assert = require('node:assert/strict');
const path = require('node:path'), fs = require('node:fs');
const env = require('./browser_env.cjs');
const {chromium} = env.loadPlaywright();
const web = path.resolve(__dirname,'../mobile_remote/web');
const boot = {version:'0.6.74',remote_version:'1.10.0',projects:[{id:'p',name:'工作台'}],
  default_provider:'codex_cli',default_model:'gpt-6.3-astra',providers:[
    {id:'codex_cli',kind:'cli',configured:true,label:'Codex CLI',models:['gpt-6.3-astra'],model:'gpt-6.3-astra'}]};
const original = {provider:boot.default_provider,model:boot.default_model,project_id:'p',
  id:'c1',title:'检查协作设置与长标题的显示',messages:[],team_selection:null,team_assist:false};
const chats = new Map([[original.id,original]]);
const models = ['gpt-6.3-astra','gemini-4-neon','deepseek-flash','qwen4-max','glm-5.4','mmodel_latest','kmodel_latest','new'];
const sources = ['Codex CLI','Gemini','DeepSeek','百炼','百炼','Qoder','Qoder','其他来源'];
const routes = models.map((model,i) => ({route_id:'p::'+model,provider_label:sources[i],model,available:true,efforts:['high','ultra']}));
const defaults = {template:'general',mode:'coordinate',budget:'quality',subagents:'auto',note:'',
  members:routes.slice(0,7).map(({route_id},i)=>({route_id,effort:i?'':'ultra',enabled:true}))};
let globalSettings=defaults,local=null,revision=0,fail=false,posts=[];
const snapshot=()=>({revision,scope:local?'chat':'global',global_settings:globalSettings,settings:local||globalSettings,
  defaults,agent_policy:{reason:'当前来源可按需使用自身子代理，也可调度名单成员。'},routes,
  templates:['综合交付','开发与排障','研究与汇报','内容创作'].map((name,i)=>({id:['general','development','research','creative'][i],name,description:'交付前检查可用性。',guide:'任务说明'})),
  guide:'协作建议',tools:['模拟工具入口']});
(async()=>{
  const browser=await chromium.launch({channel:'msedge',headless:true});
  const errors=[];
  try{
    const page=await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true,serviceWorkers:'block'});
    page.setDefaultTimeout(5000);
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('http://mw.test/mw/**',async route=>{
      const req=route.request(),url=new URL(req.url()),name=url.pathname.slice(4);
      if(!name.startsWith('api/'))return route.fulfill({path:path.join(web,name||'index.html')});
      const respond=(json,status=200)=>route.fulfill({status,json});
      if(req.method()==='GET'){
        if(name==='api/bootstrap')return respond(boot);
        if(name==='api/chats/recent'||name==='api/chats')return respond({chats:[...chats.values()]});
        if(name==='api/chat')return respond({chat:chats.get(url.searchParams.get('id'))});
        if(name==='api/runs/active')return respond({runs:[]});
        if(name==='api/effort')return respond({mode:'none',options:[]});
        if(name==='api/team/director'){
          assert.equal(url.searchParams.get('model'),boot.default_model);
          return respond(snapshot());
        }
        if(name==='api/team/presets')return respond({presets:[],history:[]});
        if(name==='api/model-frequencies')return respond({entries:[]});
        if(name==='api/models')return respond({models:boot.providers[0].models});
      }else{
        const body=req.postDataJSON(); posts.push({name,body});
        if(name==='api/chat/update'){
          assert.deepEqual(Object.keys(body).sort(),['id','team_assist']);
          chats.get(body.id).team_assist=body.team_assist;
          return respond({chat:{...body,team_selection:null}});
        }
        if(name==='api/team/director'){
          assert.equal(body.revision,revision);
          if(fail){fail=false;return respond({code:'upstream_error',error:'模板已被修改，请重读'},400);}
          if(body.scope==='chat')local=body.settings;else globalSettings=body.settings;
          revision++;return respond(snapshot());
        }
        if(name==='api/chats'){
          const chat={...original,...body,id:'c2',team_assist:false};chats.set('c2',chat);return respond({chat});
        }
        if(name==='api/send')return respond({run_id:'fixture'});
      }
      return respond({error:'unsupported'},404);
    });
    const el=s=>page.locator(s),tap=s=>el(s).tap();
    const screenshot=async name=>{
      if(!process.env.MW_UI_EVIDENCE_DIR)return;
      fs.mkdirSync(process.env.MW_UI_EVIDENCE_DIR,{recursive:true});
      await page.screenshot({path:path.join(process.env.MW_UI_EVIDENCE_DIR,name+'.png'),animations:'disabled'});
    };
    await page.goto('http://mw.test/mw/#token=synthetic');
    await tap('[data-chat-id="c1"]');
    await tap('#directorOpen');await el('#director-template').waitFor();
    assert.equal(await el('#director-budget').inputValue(),'quality');
    assert.equal(await el('.director-member').count(),7);
    await tap('#directorToggle'); await el('#directorOpen[data-enabled=true]').waitFor();
    assert.equal(original.team_assist,true);
    await screenshot('director');
    await el('#director-template').selectOption('research');
    await el('#director-subagents').selectOption('external');
    await el('#directorNote').fill('优先关键结果');
    await el('.director-member summary').first().tap();
    await el('.director-member[open] select').last().selectOption('high');
    await page.getByRole('button',{name:'下移'}).tap();
    await el('#directorAdd').selectOption('p::new');
    assert.equal(await el('.director-member').count(),8);
    for(const [width,height] of [[320,590],[740,340],[412,860]]){
      await page.setViewportSize({width,height});
      await page.waitForFunction(()=>document.querySelector('#directorBody').clientHeight>0);
      assert(await page.evaluate(()=>{
        const body=document.querySelector('#directorBody'),d=document.querySelector('#directorDialog');
        return body.scrollWidth<=body.clientWidth+1&&d.scrollWidth<=d.clientWidth+1&&
          ['#directorSave','#directorClose'].every(s=>{const r=document.querySelector(s).getBoundingClientRect();
            return r.top>=0&&r.bottom<=innerHeight&&r.left>=0&&r.right<=innerWidth;});
      }), 'layout '+width);
      if(width===320){await page.emulateMedia({colorScheme:'dark'});await screenshot('member-small');}
    }
    await tap('#directorSave');await el('#directorFollow').waitFor({state:'attached'});
    assert.equal(local.members[1].effort,'high');assert.equal(local.note,'优先关键结果');
    assert.equal(local.template,'research');assert.equal(local.subagents,'external');
    await el('#directorScope').selectOption('global');
    await el('#director-mode').selectOption('participate'); fail=true; await tap('#directorSave');
    await el('#directorReload').waitFor();
    assert.equal(await el('#director-mode').inputValue(),'participate');
    assert.equal(await el('#pendingPanel').isVisible(),false);
    await tap('#directorSave');await page.getByText(/已保存。此会话/).waitFor();
    assert.equal(globalSettings.mode,'participate');assert.equal(local.mode,'coordinate');
    await el('#directorScope').selectOption('chat');
    page.once('dialog',d=>d.accept());await tap('#directorFollow');
    await el('#directorFollow').waitFor({state:'detached'});assert.equal(local,null);
    await el('#directorNote').fill('草稿');
    page.once('dialog',d=>d.dismiss());await page.evaluate(()=>window.mwBack());
    assert(await el('#directorDialog').isVisible());
    page.once('dialog',d=>d.accept());await page.evaluate(()=>window.mwBack());
    await el('#directorDialog').waitFor({state:'hidden'});
    await tap('#chatOptions');assert(await el('#pickerAssist').isChecked());
    await tap('#pickerAssist');await tap('#saveChat');await el('#directorOpen[data-enabled=false]').waitFor();
    assert.equal(original.team_assist,false);
    await tap('#back');await tap('#newChat');await tap('#pickerAssist');await tap('#create');
    await el('#directorOpen[data-enabled=true]').waitFor();
    assert.equal(chats.get('c2').team_assist,true);
    await el('#prompt').fill('模拟首发');await tap('#send');await page.waitForFunction(()=>!document.querySelector('#prompt').value);
    const sent=posts.find(r=>r.name==='api/send').body;
    assert.equal(sent.mode,'full');assert.equal(sent.chat_id,'c2');assert(!sent.team_config);
    await tap('#chatMeta');await el('[data-team-mode="auto"]').waitFor();
    await tap('[data-team-mode="auto"]');assert.equal(await el('#pickerAssistRow').isVisible(),false);
    assert.deepEqual(errors,[]);
    console.log('mobile director UI OK: scope, member, sync, conflict, back, new chat, managed, 320 and landscape');
  }finally{ await browser.close(); }
})().catch(error=>{console.error(error);process.exitCode=1;});
