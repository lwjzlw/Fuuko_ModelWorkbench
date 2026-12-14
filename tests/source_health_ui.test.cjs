// Offline UI check for source/model health tags in the model picker (2026-12-06). No server, no model.
const fs=require('fs'),path=require('path'),assert=require('assert');
const root=path.join(__dirname,'..','static');
const source=fs.readFileSync(path.join(root,'app.js'),'utf8');
const css=fs.readFileSync(path.join(root,'style.css'),'utf8');
function block(a,b){const s=source.indexOf(a),e=source.indexOf(b,s);assert(s>=0&&e>s,a);return source.slice(s,e);}
const health=block('// SOURCE_HEALTH_START','// SOURCE_HEALTH_END');
for(const state of ['healthy','problem','stale'])assert(new RegExp('\\.model-tag\\.health-'+state+'\\{').test(css),'missing style for '+state);
assert(source.includes('const healthTag=p?.configured?sourceHealthTag(model):null;if(healthTag)flags.append(healthTag);'),'catalog rows must append the health tag for configured sources');

function node(tag='',className='',text=''){return {tag,className,textContent:String(text??''),title:'',children:[],append(...n){this.children.push(...n);}};}

(async()=>{
  const requests=[];let renders=0;const dialog={open:true};
  const env={api:url=>{assert.strictEqual(url,'/api/source-health');return new Promise((resolve,reject)=>requests.push({resolve,reject}));},
    $:id=>id==='modelDialog'?dialog:null,renderModelCatalog:()=>{renders++;},el:node};
  const names=Object.keys(env);
  const lib=new Function(...names,health+';return {refreshSourceHealth,sourceHealthTag,sourceHealthAge,get:()=>sourceHealthCache};')(...names.map(k=>env[k]));
  const model={provider:'relay',id:'gpt-6.2-sol'};

  // Before any data, and for unknown entries, no tag is shown.
  assert.strictEqual(lib.sourceHealthTag(model),null);

  // A stale response never overwrites a newer one.
  const first=lib.refreshSourceHealth(),second=lib.refreshSourceHealth();
  requests[1].resolve({health:{providers:{relay:{state:'problem',models:{
    'gpt-6.2-sol':{state:'problem',label:'上游异常 · 网络/连接',kind:'network',origin:'actual_use',age_seconds:120,http_status:null,detail:'连接在传输中被断开',streak:3},
    'gpt-6.2-astra':{state:'healthy',label:'最近正常',origin:'probe',age_seconds:30},
    'gpt-6.1-sol':{state:'stale',label:'较久未用',origin:'actual_use',age_seconds:200000},
    'odd':{state:'unknown'}}}}}});
  await second;
  requests[0].resolve({health:{providers:{relay:{models:{}}}}});
  await first;
  assert.ok(lib.get().relay.models['gpt-6.2-sol'],'older response must be ignored');
  assert.strictEqual(renders,1,'only the newest response re-renders the open picker');

  const problem=lib.sourceHealthTag(model);
  assert.strictEqual(problem.className,'model-tag health-problem');
  assert.strictEqual(problem.textContent,'上游异常 · 网络/连接');
  assert.match(problem.title,/实际使用 · 2 分钟前/);
  assert.match(problem.title,/连接在传输中被断开/);
  assert.match(problem.title,/连续 3 次/);
  assert.match(problem.title,/之后任意一次成功调用或连接测试会清除此标记/);

  const healthy=lib.sourceHealthTag({provider:'relay',id:'gpt-6.2-astra'});
  assert.strictEqual(healthy.className,'model-tag health-healthy');
  assert.match(healthy.title,/连接测试 · 刚刚/);
  assert.doesNotMatch(healthy.title,/清除此标记/);
  assert.strictEqual(lib.sourceHealthTag({provider:'relay',id:'gpt-6.1-sol'}).className,'model-tag health-stale');
  assert.strictEqual(lib.sourceHealthTag({provider:'relay',id:'odd'}),null);
  assert.strictEqual(lib.sourceHealthTag({provider:'other',id:'gpt-6.2-sol'}),null);

  assert.strictEqual(lib.sourceHealthAge(30),'刚刚');
  assert.strictEqual(lib.sourceHealthAge(7200),'2 小时前');
  assert.strictEqual(lib.sourceHealthAge(259200),'3 天前');
  assert.strictEqual(lib.sourceHealthAge(-1),'');

  // A failed refresh drops the marks instead of showing stale ones.
  const failing=lib.refreshSourceHealth();requests[2].reject(new Error('offline'));await failing;
  assert.strictEqual(lib.get(),null);
  assert.strictEqual(lib.sourceHealthTag(model),null);
  console.log('source_health_ui_test OK');
})().catch(e=>{console.error(e);process.exit(1);});
