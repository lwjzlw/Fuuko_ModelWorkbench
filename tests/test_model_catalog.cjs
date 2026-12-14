// Offline current GPT catalog regression; no browser, network or production data.
const fs=require('fs'),path=require('path'),assert=require('assert');
const src=fs.readFileSync(path.join(__dirname,'..','static','app.js'),'utf8');
function block(a,b){const s=src.indexOf(a),e=src.indexOf(b,s);assert(s>=0&&e>s,a);return src.slice(s,e);}
const owner={id:'official',label:'Synthetic official catalog',kind:'api',model:'gpt-6.1-sol'};
const linked={id:'linked',label:'Synthetic linked CLI',kind:'cli_api',api_source_id:'official',model:'saved-default'};
const relay={id:'relay',label:'Synthetic third-party',kind:'api',model:'existing'};
const state={providers:[owner,linked,relay],catalogs:new Map(),provider:'relay',model:'existing',defaultProvider:'relay',defaultModel:'existing'};
const ids=['gpt-6.2-astra','gpt-6.2-sol'];
let reply={models:ids.map(id=>({id,family:'gpt',capabilities:['text','tools','image_input'],capability_source:'name_inference',image_input_source:'official_model_docs',verified:false,selectable:true}))};
const calls=[];
const api=async url=>{calls.push(url);if(reply instanceof Error)throw reply;return reply;};
const code=block('function familyOf(','// MODEL_FREQUENCY_START')+block('function sourceKind(','function renderModelKindTabs(')+block('const catalogRequests=','function ensureCliCatalog(');
const lib=new Function('state','api','selectedProvider','URLSearchParams',code+';return {normalizeModel,allModels,modelCanUse,modelDisplayName,loadModelCatalog};')(state,api,()=>relay,URLSearchParams);
(async()=>{
  await Promise.all([lib.loadModelCatalog(owner,true),lib.loadModelCatalog(linked,true)]);
  assert.deepEqual(calls,['/api/models?provider=official&refresh=1']);
  for(const provider of ['official','linked']){
    const rows=lib.allModels().filter(m=>m.provider===provider);
    assert.deepEqual(rows.map(m=>m.id),ids);
    for(const row of rows){assert.equal(row.family,'GPT');assert.equal(row.tools,true);assert.equal(row.verified,false);assert.equal(row.recommended,false);assert.deepEqual(row.tags,['可读图片']);for(const mode of ['chat','read','full'])assert(lib.modelCanUse(row,mode));}
  }
  assert.equal(state.model,'existing');assert.equal(state.provider,'relay');
  assert.equal(owner.model,'gpt-6.1-sol');assert.equal(linked.model,'saved-default');
  assert.equal(state.defaultProvider,'relay');assert.equal(state.defaultModel,'existing');
  // An identical ID on a relay keeps that relay's source identity, not OpenAI's.
  await lib.loadModelCatalog(relay,true);
  assert.equal(lib.allModels().find(m=>m.provider==='relay').source,'Synthetic third-party');
  reply=new Error('offline');await assert.rejects(lib.loadModelCatalog(owner,true),/offline/);
  assert.deepEqual(lib.allModels().filter(m=>m.provider==='official').map(m=>m.id),ids);
  for(const id of ['gpt-image-2.6-sunburst','gpt-image-2.6-flare','gpt-realtime-2.1']){
    const m=lib.normalizeModel({id,capabilities:['image','non_chat'],selectable:false},owner);
    for(const mode of ['chat','read','full'])assert.equal(lib.modelCanUse(m,mode),false);
  }
  reply={models:[]};await lib.loadModelCatalog(owner,true);
  assert(!lib.allModels().some(m=>m.provider==='official'||m.provider==='linked'));
  assert.equal(state.model,'existing');assert.equal(state.defaultModel,'existing');
  owner.picker_label='中转 · A';linked.picker_label='中转 · A · Codex';relay.picker_unavailable=true;
  const consolidated={id:'gemini-4-neon',label:'Gemini 4 Neon',picker_brand:'Gemini',effort_variants:{high:'gemini-4-neon-high'}};
  reply={models:[consolidated],source_catalogs:{official:[consolidated],linked:[]}};
  await lib.loadModelCatalog(linked,true);
  assert.equal(lib.modelDisplayName('official','gemini-4-neon-high'),'Gemini 4 Neon');
  assert.deepEqual(lib.allModels().map(row=>[row.id,row.source]),[['gemini-4-neon','中转 · A']]);
  console.log('test_model_catalog OK: current GPT IDs / owner and linked refresh / source identity / defaults / failure cache / non-chat filtering');
})().catch(e=>{console.error(e);process.exitCode=1;});