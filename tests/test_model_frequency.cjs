// Offline tests; no production data, credentials or dependencies.
const fs=require('fs'),path=require('path'),assert=require('assert');
const src=fs.readFileSync(path.join(__dirname,'..','static','app.js'),'utf8');
function block(a,b){const s=src.indexOf(a),e=src.indexOf(b,s);assert(s>=0&&e>s,a);return src.slice(s,e);}
const freq=block('// MODEL_FREQUENCY_START','// MODEL_FREQUENCY_END');
function store(raw=null){const data=new Map(raw===null?[]:[['model-workbench-model-frequency-v1',raw]]);return {data,getItem:k=>data.get(k)||null,setItem:(k,v)=>data.set(k,v)};}
function lib(storage){return new Function('localStorage',freq+';return {modelFrequency,recordModelSubmission,compareModelFrequency};')(storage);}
const m=(provider,id,rest={})=>({provider,id,label:id,family:'GPT',source:provider,recommended:false,verified:false,text:true,tools:true,tags:[],...rest});
function node(tag='',className='',text=''){return {tag,className,textContent:String(text),children:[],value:'',disabled:false,append(...n){this.children.push(...n);},replaceChildren(...n){this.children=n;},setAttribute(k,v){this[k]=v;},get childElementCount(){return this.children.length;},close(){}};}
(async()=>{
const s=store(),l=lib(s),a=m('a','same'),b=m('b','same');
const cold=[b,a,m('a','rec',{picker_rank:10}),m('a','verified',{picker_rank:20,verified:true})];
assert.deepEqual(cold.sort(l.compareModelFrequency).map(x=>x.id),['rec','verified','same','same']);assert.equal(cold[2].provider,'a');assert.deepEqual([...cold].reverse().sort(l.compareModelFrequency),cold);assert.equal(s.data.size,0);
assert.equal(l.recordModelSubmission('a','same',null),false);assert.equal(l.recordModelSubmission('a','same',''),false);
assert.equal(l.recordModelSubmission('a','same','r1'),true);assert.equal(l.recordModelSubmission('a','same','r1'),false);
l.recordModelSubmission('b','same','r2');l.recordModelSubmission('b','same','r3');assert.equal(l.modelFrequency(a),1);assert.equal(l.modelFrequency(b),2);
assert.equal(l.modelFrequency(m('b','base',{effort_variants:{high:'same',medium:'base'}})),2);assert.deepEqual([a,b].sort(l.compareModelFrequency),[b,a]);assert.equal(lib(s).modelFrequency(b),2);assert.equal(lib(store()).modelFrequency(b),0);
assert.deepEqual(Object.keys(JSON.parse(s.data.values().next().value)).sort(),['entries','version']);
l.recordModelSubmission('a\nb','c','k1');l.recordModelSubmission('a','b\nc','k2');assert.equal(l.modelFrequency(m('a\nb','c')),1);assert.equal(l.modelFrequency(m('a','b\nc')),1);
lib(s).recordModelSubmission('b','same','r4');l.recordModelSubmission('b','same','r5');assert.equal(l.modelFrequency(b),4);
for(const raw of ['oops','null','[]','{"version":2,"entries":[["a","same",99]]}',JSON.stringify({version:1,entries:[null,[],['a','same',-1],['a','same',1.5],['a','same','8'],['a','same',1e20],['','same',2]]})]){const bad=lib(store(raw));assert.equal(bad.modelFrequency(a),0);bad.recordModelSubmission('a','same','ok');assert.equal(bad.modelFrequency(a),1);}
const bad=lib({getItem(){throw Error('denied');},setItem(){throw Error('quota');}});bad.recordModelSubmission('a','same','q1');bad.recordModelSubmission('a','same','q2');assert.equal(bad.modelFrequency(a),2);assert.equal(bad.recordModelSubmission('a','same','q1'),false);
let requests=[];const remote=new Function('localStorage','api','$','renderModelCatalog',freq+';return {modelFrequency,refreshModelFrequencies,getStatus:()=>modelFrequencyStatus};')(store(),()=>new Promise((resolve,reject)=>requests.push({resolve,reject})),()=>({open:false}),()=>{});
const first=remote.refreshModelFrequencies(),second=remote.refreshModelFrequencies();requests[1].resolve({entries:[['a','same',8],['b','same',3]]});await second;requests[0].resolve({entries:[['a','same',1]]});await first;assert.equal(remote.modelFrequency(a),8);assert.equal(remote.getStatus(),'global');
const failing=remote.refreshModelFrequencies();requests[2].reject(Error('offline'));await failing;assert.equal(remote.getStatus(),'unavailable');assert.equal(remote.modelFrequency(a),0);
const fields={},$=id=>fields[id]??=node();$('modeSelect').value='full';
const classes=new Set();
$('modelDialog').classList={toggle(key,on){if(on)classes.add(key);else classes.delete(key);return on;}};
const state={provider:'b',model:'same',modelKind:'api',modelFamily:'全部',providers:[{id:'a',label:'A',kind:'api',configured:true},{id:'b',label:'B',kind:'api',configured:true},{id:'cli',label:'CLI',kind:'cli',configured:true}],catalogs:new Map()};
const models=[m('a','rec',{recommended:true}),a,b,m('a','chat-only',{tools:false}),m('cli','cli-model')],choices=[];
const env={$,state,composerMode:x=>x?.tools===false?'chat':'full',el:node,button:(label,ic,action,cls)=>Object.assign(node('button',cls,label),{action}),allModels:()=>models,eligiblePickerSource:p=>p.configured!==false,matchesModel:(m,id)=>m.id===id,sourceKind:p=>p.kind,renderModelKindTabs:()=>{},ensureCliCatalog:()=>{},cliCatalogLoads:new Map(),modelCanUse:x=>x.tools!==false,guarded:f=>f(),changeModel:async(p,id)=>choices.push([p,id]),modelTestControl:()=>node(),sourceHealthTag:()=>null,contextWindowTag:()=>null,openProviderSettings:()=>{},openCliSettings:()=>{},icon:()=>node(),modelFrequencyStatus:'global',modelFrequency:l.modelFrequency,compareModelFrequency:l.compareModelFrequency};
const render=new Function(...Object.keys(env),block('function renderModelCatalog(){','// MODEL_TEST_START')+';return renderModelCatalog;')(...Object.values(env));
const rows=()=>$('modelCatalog').children.filter(n=>n.className?.split(' ').includes('model-option'));
render();assert.equal(rows()[0].children[1].children[1].textContent,'b');assert.match(rows()[0].className,/selected/);assert.equal(state.provider,'b');assert.equal(state.model,'same');assert.equal(rows().some(n=>n.children[1].children[0].textContent==='chat-only'),false);
assert(!block('function renderModelCatalog(){','// MODEL_TEST_START').includes('model-catalog-heading'));assert(!$('modelCatalog').children.some(n=>n.className==='model-catalog-heading'));
assert.deepEqual(rows().map(n=>n.children[1].children[1].textContent),['b','a','a']);
state.modelKind='team';render();
assert(classes.has('teams-only'));assert.match($('modelSearch').placeholder,/项目组/);assert.equal(rows().length,0);
state.modelKind='all';render();assert(!classes.has('teams-only'));assert.doesNotMatch($('modelSearch').placeholder,/项目组/);assert.deepEqual(rows().map(n=>n.children[1].children[1].textContent),['b','a','cli','a']);state.modelKind='api';
const before=l.modelFrequency(b);render();await rows()[0].action();assert.deepEqual(choices,[['b','same']]);assert.equal(l.modelFrequency(b),before);
$('modelSourceFilter').value='a';render();assert(rows().every(n=>n.children[1].children[1].textContent==='a'));$('modelSearch').value='rec';render();assert.equal(rows().length,1);
$('modelSearch').value='';$('modelSourceFilter').value='';state.modelFamily='Claude';render();assert.equal(rows().length,0);state.modelFamily='全部';state.modelKind='cli';render();assert.equal(rows().length,1);assert.equal(rows()[0].children[1].children[0].textContent,'cli-model');assert($('modelCatalog').children.some(n=>n.className==='model-cli-source'));
let refreshes=0;const pickerState={providers:[],provider:'b',modelKind:'cli',modelSource:'cli',modelFamily:'Claude'};const pickerFields={};const picker$=id=>pickerFields[id]??=Object.assign(node(),{showModal(){this.open=true;},focus(){}});
let healthRefreshes=0,windowRefreshes=0;const open=new Function('state','$','populateSourceSelect','refreshModelFrequencies','refreshSourceHealth','refreshContextWindows','renderModelCatalog','renderModelDefault','setTimeout',block('function openModelPicker(){','function renderModelCatalog(){')+';return openModelPicker;')(pickerState,picker$,()=>{},()=>{refreshes++;},()=>{healthRefreshes++;},()=>{windowRefreshes++;},()=>{},()=>{},f=>f());open();assert.equal(pickerState.modelKind,'all');assert.equal(pickerState.modelSource,'');assert.equal(pickerState.modelFamily,'全部');assert.equal(refreshes,1);assert.equal(healthRefreshes,1);assert.equal(windowRefreshes,1);
const sent=lib(store());let reply=new Error('rejected'),refreshFail=false;
const draft={text:'hello',files:[],attachments:[],sending:false};const sendState={runs:new Map(),chat:{id:'chat'},project:{id:'project'},provider:'a',model:'same'};
const sendEnv={isMwMemoryCommand:text=>/^\/mw-(?:remember|notes|use)(?=\s|$)/i.test(String(text).trim()),state:sendState,effortField:()=>({}),composerMode:()=>'full',saveComposerDraft:()=>draft,currentComposerKey:()=>'project|chat',selectedProvider:()=>({configured:true,kind:'api'}),sourceKind:p=>p.kind,draftAttachmentIssue:()=>null,modelCanUse:()=>true,currentModel:()=>a,$:()=>({value:'full'}),updateComposer:()=>{},api:async()=>{if(reply instanceof Error)throw reply;return reply;},recordModelSubmission:sent.recordModelSubmission,composerDrafts:new Map(),persistComposerDrafts:()=>{},persist:()=>{},restoreComposerDraft:()=>{},loadChat:async()=>{if(refreshFail)throw Error('refresh');},startPolling:()=>{},refreshChats:async()=>{},toast:()=>{},scrollBottom:()=>{},openProjectDialog:()=>{}};
const send=new Function(...Object.keys(sendEnv),block('async function sendMessage(','// Background hints:')+';return sendMessage;')(...Object.values(sendEnv));
await assert.rejects(send,/rejected/);assert.equal(sent.modelFrequency(a),0);assert.equal(draft.sending,false);
reply={run_id:'accepted'};refreshFail=true;await assert.rejects(send,/refresh/);assert.equal(sent.modelFrequency(a),1);refreshFail=false;draft.text='retry';await send();assert.equal(sent.modelFrequency(a),1);
reply={run_id:'accepted-2'};draft.text='next';await send();assert.equal(sent.modelFrequency(a),2);await send();assert.equal(sent.modelFrequency(a),2);
for(const code of [block('async function changeModel(','function openProjectDialog('),block('function openModelPicker(){','function renderModelCatalog(){'),block('// MODEL_TEST_START','// MODEL_TEST_END'),block('function startPolling(','// Mid-run interaction:')])assert(!code.includes('recordModelSubmission('));
console.log('test_model_frequency OK: frequency/source identity/cold start/persistence errors/selection/filter/CLI/accepted submission and retry deduplication');
})().catch(e=>{console.error(e);process.exitCode=1;});
