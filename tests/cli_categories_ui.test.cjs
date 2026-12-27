// Model picker categories (workbench API / external CLI / CLI + API) and the schema-driven CLI settings panel.
const fs=require('fs'),path=require('path'),assert=require('assert');
const source=fs.readFileSync(path.join(__dirname,'..','static','app.js'),'utf8');
const block=(a,b)=>{const s=source.indexOf(a),e=source.indexOf(b,s);assert(s>0&&e>s,a+' block not found');return source.slice(s,e);};
const kinds=block('// MODEL_KIND_START','// MODEL_KIND_END'),settings=block('// CLI_SETTINGS_START','// CLI_SETTINGS_END');
const html=fs.readFileSync(path.join(__dirname,'..','static','index.html'),'utf8');
for(const id of ['modelKindTabs','modelKindNote','cliDialog','cliSettingsBody','cliSaveOptions','cliResetSession','cliInfoButtons','cliInfoOutput'])assert(html.includes('id="'+id+'"'),'missing #'+id);

function node(tag){return {tag,className:'',textContent:'',value:'',checked:false,hidden:false,disabled:false,type:'',rows:0,placeholder:'',dataset:{},children:[],listeners:{},
  append(...n){this.children.push(...n);},replaceChildren(...n){this.children=[...n];},setAttribute(k,v){this[k]=v;},addEventListener(k,f){this.listeners[k]=f;},
  querySelectorAll(sel){const out=[];const walk=n=>{for(const c of n.children||[]){if(c&&c.dataset&&c.dataset.cliKey)out.push(c);if(c&&c.children)walk(c);}};walk(this);return out;}};}
const fields={};const $=id=>fields[id]??=node('div');
const footer=node('footer');
$('cliSaveOptions').closest=selector=>{assert.equal(selector,'.cli-dialog-footer');return footer;};
const el=(tag,cls,text)=>{const n=node(tag);n.className=cls||'';if(text!==undefined)n.textContent=String(text);return n;};
const button=(label,ic,action,cls)=>{const n=node('button');n.className=cls||'';n.textContent=label;n.listeners.click=action;return n;};
const calls=[];let modelsReply={models:[{id:'gemini-x',label:'Gemini X'}]};
const api=async(url,body)=>{calls.push({url,body});if(url.startsWith('/api/models')){if(modelsReply instanceof Error)throw modelsReply;return modelsReply;}if(url.startsWith('/api/cli/options')&&!body)return describe;if(url==='/api/cli/options')return {values:{...describe.values,...body.values}};return {ok:true,text:'x'};};
const describe={label:'Antigravity CLI (agy)',available:true,executable:'agy.exe',mode_map:{chat:'plan',read:'plan',full:'按设置'},conversation_id:'conv1',info:[['version','版本']],managed_by_cli:['登录'],
  values:{full_mode:'accept-edits',sandbox:false,print_timeout:0,add_dirs:[],settings:''},
  schema:[{key:'full_mode',type:'select',label:'模式',flag:'--mode',choices:[['accept-edits','a'],['auto','b']]},{key:'sandbox',type:'bool',label:'沙箱',flag:'--sandbox'},
    {key:'print_timeout',type:'int',label:'超时',min:0,max:100},{key:'add_dirs',type:'lines',label:'目录'},{key:'settings',type:'json',label:'settings'},
    {key:'skip_permissions',type:'bool',label:'危险',danger:true}]};
const state={providers:[{id:'api1',protocol:'anthropic',kind:'api',label:'API'},{id:'agy_cli',protocol:'cli_agy',kind:'cli',label:'agy',models:[],models_loaded:false},{id:'old',protocol:'cli_agy',label:'legacy'}],
  catalogs:new Map(),runs:new Map(),chat:{id:'chat_1'},provider:'agy_cli',modelKind:'cli'};
let toasts=[];const toast=t=>toasts.push(t);const guarded=f=>f();
const modelFrequencyStatus='global';
const normalizeModel=(m,p)=>({...m,provider:p.id});let renders=0;const renderModelCatalog=()=>{renders++;},renderProvider=()=>{},populateSourceSelect=()=>{};
fields.modelDialog={open:true};fields.cliDialog={open:false,showModal(){this.open=true;}};
global.window={confirm:()=>true};
const lib=new Function('$','state','el','button','api','toast','guarded','normalizeModel','renderModelCatalog','renderProvider','populateSourceSelect','URLSearchParams','modelFrequencyStatus',
  `${kinds}\n${settings}\n${block('function allModels(){','function currentModel(){')}\nreturn {sourceKind,renderModelKindTabs,ensureCliCatalog,loadModelCatalog,allModels,cliCatalogLoads,openCliSettings,collectCliValues,saveCliSettings,resetCliSession,cliPanel};`)
  ($,state,el,button,api,toast,guarded,normalizeModel,renderModelCatalog,renderProvider,populateSourceSelect,URLSearchParams,modelFrequencyStatus);

(async()=>{
  assert.strictEqual(lib.sourceKind(state.providers[0]),'api');
  assert.strictEqual(lib.sourceKind(state.providers[1]),'cli');
  assert.strictEqual(lib.sourceKind(state.providers[2]),'cli');
  assert.strictEqual(lib.sourceKind({kind:'cli_api'}),'cli_api');
  // Claude Code sources: selectable protocol, 4Router templates, and CLI-only UI gates that include cli_api.
  assert(html.includes('value="cli_claude"')&&html.includes('value="router4_max"')&&html.includes('value="router4_sale"'));
  assert(source.includes("router4_max:{")&&source.includes("group:'ccMax-sale'"));
  assert(source.includes("commandsButton.hidden=sourceKind(p)==='api';")&&!/尚未接入/.test(kinds));
  assert(!html.includes('id="cliSettingsButton"'),'CLI settings live in the general settings panel');
  assert.strictEqual(lib.sourceKind(undefined),'api');
  lib.renderModelKindTabs();
  const tabs=$('modelKindTabs').children;assert.strictEqual(tabs.length,4);
  assert.match(tabs[2].className,/active/);assert.strictEqual(tabs[2].children[0].textContent,'2');
  assert.match(tabs[2].title,/CLI 自带登录/);assert.strictEqual($('modelKindNote').hidden,true);
  tabs[0].listeners.click();assert.strictEqual(state.modelKind,'all');tabs[1].listeners.click();assert.strictEqual(state.modelKind,'api');state.modelKind='cli';
  // Lazy CLI catalog: fetched once, on demand.
  lib.ensureCliCatalog(state.providers[1]);lib.ensureCliCatalog(state.providers[1]);
  await new Promise(r=>setTimeout(r,10));
  assert.strictEqual(calls.filter(c=>c.url.startsWith('/api/models')).length,1);
  assert.deepStrictEqual(state.catalogs.get('agy_cli').map(m=>m.id),['gemini-x']);
  assert.strictEqual(state.providers[1].model,'gemini-x');assert.strictEqual(state.providers[1].models_loaded,true);
  lib.ensureCliCatalog(state.providers[1]);assert.strictEqual(calls.filter(c=>c.url.startsWith('/api/models')).length,1);
  const owner=state.providers[0],linked={id:'linked',kind:'cli_api',api_source_id:owner.id,model:'saved-default'};
  state.providers.push(linked);state.model='existing-chat-model';
  let releaseFirst;
  modelsReply=new Promise(resolve=>{releaseFirst=resolve;});
  const stale=lib.loadModelCatalog(state.providers[1]);
  modelsReply={models:[{id:'second'},{id:'first',default:true}]};
  await lib.loadModelCatalog(state.providers[1],true);
  releaseFirst({models:[{id:'retired'}]});await stale;
  assert.equal(state.providers[1].model,'first');
  const before=calls.length;
  modelsReply={models:[{id:'updated'}]};
  await Promise.all([lib.loadModelCatalog(linked,true),lib.loadModelCatalog(owner,true)]);
  assert.deepEqual(calls.slice(before).map(c=>c.url),['/api/models?provider=api1&refresh=1']);
  assert.deepEqual(lib.allModels().filter(m=>m.provider==='linked').map(m=>m.id),['updated']);
  assert.equal(linked.models[0].id,'updated');assert.equal(linked.model,'saved-default');
  modelsReply=new Error('offline');await assert.rejects(lib.loadModelCatalog(owner,true),/offline/);
  assert.equal(lib.allModels().find(m=>m.provider==='linked').id,'updated');
  modelsReply={models:[]};await lib.loadModelCatalog(owner,true);
  assert(!lib.allModels().some(m=>m.provider==='linked'));assert.equal(state.model,'existing-chat-model');
  // Settings panel renders the schema and posts typed values.
  await lib.openCliSettings('agy_cli');
  assert.strictEqual($('cliDialog').open,true);
  assert.strictEqual(footer.hidden,false);
  const inputs=$('cliSettingsBody').querySelectorAll('[data-cli-key]');
  assert.deepStrictEqual(inputs.map(i=>i.dataset.cliKey),['full_mode','sandbox','print_timeout','add_dirs','settings','skip_permissions']);
  assert.match($('cliSessionInfo').textContent,/conv1/);assert.strictEqual($('cliResetSession').disabled,false);
  inputs[0].value='auto';inputs[1].checked=true;inputs[2].value='30';inputs[3].value=' D:\\a \n\nD:\\b';inputs[4].value='{"x":1}';
  assert.deepStrictEqual(lib.collectCliValues(),{full_mode:'auto',sandbox:true,print_timeout:30,add_dirs:['D:\\a','D:\\b'],settings:'{"x":1}',skip_permissions:false});
  inputs[2].value='1.5';assert.throws(()=>lib.collectCliValues(),/整数/);inputs[2].value='30';
  await lib.saveCliSettings();
  const post=calls.find(c=>c.url==='/api/cli/options'&&c.body);assert.strictEqual(post.body.provider,'agy_cli');assert.strictEqual(post.body.values.full_mode,'auto');
  await lib.resetCliSession();
  assert.deepStrictEqual(calls.at(-1),{url:'/api/cli/reset-session',body:{provider:'agy_cli',chat_id:'chat_1'}});
  await assert.rejects(()=>lib.openCliSettings('api1'),/不是外部 CLI/);
  console.log('cli_categories_ui test ok');
})().catch(e=>{console.error(e);process.exit(1);});
