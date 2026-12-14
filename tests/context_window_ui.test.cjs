// Offline UI check (2026-12-06): models on the long-context window assumption are tagged in the picker.
const fs=require('fs'),path=require('path'),assert=require('assert');
const root=path.join(__dirname,'..','static');
const source=fs.readFileSync(path.join(root,'app.js'),'utf8');
const css=fs.readFileSync(path.join(root,'style.css'),'utf8');
function block(a,b){const s=source.indexOf(a),e=source.indexOf(b,s);assert(s>=0&&e>s,a);return source.slice(s,e);}
const code=block('// CONTEXT_WINDOW_START','// CONTEXT_WINDOW_END');
assert(/\.model-tag\.window-assumed\{/.test(css),'missing style for the assumed-window tag');
assert(source.includes("const windowTag=model.text&&model.selectable!==false?contextWindowTag(model):null;if(windowTag)flags.append(windowTag);"),
  'catalog rows must append the window tag for chat models');
assert(block('function openModelPicker(){','function renderModelCatalog(){').includes('refreshContextWindows()'),'opening the picker refreshes windows');

function node(tag='',className='',text=''){return {tag,className,textContent:String(text??''),title:''};}

(async()=>{
  const requests=[];let renders=0;const dialog={open:true};
  const env={api:url=>{assert.strictEqual(url,'/api/context-windows');return new Promise((resolve,reject)=>requests.push({resolve,reject}));},
    $:id=>id==='modelDialog'?dialog:null,renderModelCatalog:()=>{renders++;},el:node};
  const names=Object.keys(env);
  const lib=new Function(...names,code+';return {refreshContextWindows,contextWindowTag,get:()=>contextWindowCache};')(...names.map(k=>env[k]));
  const unknown={provider:'relay',id:'mystery-model'},known={provider:'relay',id:'gpt-6.2-sol'};
  assert.strictEqual(lib.contextWindowTag(unknown),null,'no tag before data arrives');

  // The newest response wins.
  const first=lib.refreshContextWindows(),second=lib.refreshContextWindows();
  requests[1].resolve({assumed_tokens:128000,providers:{relay:{
    'mystery-model':{tokens:128000,kind:'total',source:'assumed',budget_mode:'tokens',available_input_tokens:96000},
    'gpt-6.2-sol':{tokens:922000,kind:'input',source:'official_model_docs',budget_mode:'tokens',available_input_tokens:922000}}}});
  await second;requests[0].resolve({providers:{}});await first;
  assert.ok(lib.get().providers.relay,'older response ignored');assert.strictEqual(renders,1);

  const tag=lib.contextWindowTag(unknown);
  assert.strictEqual(tag.className,'model-tag window-assumed');
  assert.strictEqual(tag.textContent,'窗口未登记');
  assert.match(tag.title,/按 128K 保守假定/);
  assert.match(tag.title,/context_window_tokens/);
  assert.strictEqual(lib.contextWindowTag(known),null,'documented windows get no tag');
  assert.strictEqual(lib.contextWindowTag({provider:'other',id:'mystery-model'}),null);

  const failing=lib.refreshContextWindows();requests[2].reject(new Error('offline'));await failing;
  assert.strictEqual(lib.get(),null);assert.strictEqual(lib.contextWindowTag(unknown),null);
  console.log('context_window_ui_test OK');
})().catch(e=>{console.error(e);process.exit(1);});
