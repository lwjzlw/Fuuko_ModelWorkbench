// Offline UI check for the per-model upstream connection test. No server, no model.
const fs=require('fs'),path=require('path'),assert=require('assert');
const root=path.join(__dirname,'..','static');
const source=fs.readFileSync(path.join(root,'app.js'),'utf8');
const html=fs.readFileSync(path.join(root,'index.html'),'utf8');
const css=fs.readFileSync(path.join(root,'style.css'),'utf8');
const a=source.indexOf('// MODEL_TEST_START'),b=source.indexOf('// MODEL_TEST_END');
assert(a>=0&&b>a,'MODEL_TEST section missing');
const block=source.slice(a,b);
assert(source.includes('flags.append(modelTestControl(model))'),'catalog rows must include the test control');
assert(html.includes('id="testExactModel"'),'exact model test button missing');
assert(/\.model-test\.ok\{/.test(css)&&/\.model-test\.fail\{/.test(css),'test state styles missing');

function node(tag,cls='',text=''){return {tag,className:cls,textContent:String(text??''),dataset:{},listeners:{},attrs:{},tabIndex:-1,title:'',disabled:false,value:'',
  setAttribute(k,v){this.attrs[k]=v;},addEventListener(t,fn){(this.listeners[t]||(this.listeners[t]=[])).push(fn);},
  fire(t,e={}){const ev={prevented:false,stopped:false,preventDefault(){this.prevented=true;},stopPropagation(){this.stopped=true;},...e};for(const fn of this.listeners[t]||[])fn(ev);return ev;}};}

async function run(){
  const ids={modelDialog:{open:true},testExactModel:node('button','','测试'),exactModelSource:{value:'claude'},exactModelName:{value:' claude-opus-5-5 '}};
  const calls=[],toasts=[];let renders=0;let reply={result:{ok:true,latency_ms:1234,reply:'OK',returned_model:'claude-opus-5-5-x'}};
  let healthRefreshes=0;
  const env={state:{providers:[]},$:id=>ids[id],el:node,toast:t=>toasts.push(t),renderModelCatalog:()=>{renders++;},refreshSourceHealth:()=>{healthRefreshes++;},
    api:async(url,body)=>{calls.push({url,body});if(reply instanceof Error)throw reply;return reply;},
    guarded:async fn=>{try{return await fn();}catch(e){env.lastError=e;}},setTimeout:()=>0};
  const names=Object.keys(env);
  const api=new Function(...names,block+';return {modelTests,modelTestControl,testModel,modelTestLabel};')(...names.map(k=>env[k]));
  const model={provider:'claude',id:'claude-opus-5-5',label:'Opus 5.5'};

  let c=api.modelTestControl(model);
  assert.strictEqual(c.textContent,'测试连接');assert.strictEqual(c.attrs.role,'button');assert.strictEqual(c.tabIndex,0);
  const ev=c.fire('click');assert(ev.stopped&&ev.prevented,'click must not select the model row');
  await new Promise(r=>setImmediate(r));
  assert.deepStrictEqual(calls[0],{url:'/api/model/test',body:{provider:'claude',model:'claude-opus-5-5'}});
  const ok=api.modelTests.get('claude\nclaude-opus-5-5');
  assert.strictEqual(ok.state,'ok');assert(ok.detail.includes('上游返回模型：claude-opus-5-5-x'));assert(ok.detail.includes('回复：OK'));
  c=api.modelTestControl(model);assert.strictEqual(c.textContent,'连通 1.2s');assert(c.className.includes('ok'));
  assert(renders>=2);assert(toasts.at(-1).includes('连通'));
  // A finished test refreshes the source health marks shown in the open picker.
  assert.strictEqual(healthRefreshes,1);

  // running state ignores repeat clicks
  api.modelTests.set('claude\nclaude-opus-5-5',{state:'running'});const before=calls.length;
  api.modelTestControl(model).fire('click');await new Promise(r=>setImmediate(r));assert.strictEqual(calls.length,before);

  // upstream failure
  reply={result:{ok:false,error_type:'HTTPError',error:'401 未授权'}};
  let t=await api.testModel(model);assert.strictEqual(t.state,'fail');assert(t.detail.includes('HTTPError：401 未授权'));
  assert.strictEqual(api.modelTestControl(model).textContent,'失败 · 重测');assert(toasts.at(-1).includes('测试失败'));

  // transport failure from api()
  reply=new Error('本机服务未连接');t=await api.testModel(model);assert.strictEqual(t.state,'fail');assert(t.detail.includes('本机服务未连接'));

  // exact model button trims the name and uses the chosen source
  reply={result:{ok:true,latency_ms:50}};
  await ids.testExactModel.listeners.click[0]();
  assert.deepStrictEqual(calls.at(-1).body,{provider:'claude',model:'claude-opus-5-5'});
  assert.strictEqual(ids.testExactModel.textContent,'连通');assert.strictEqual(ids.testExactModel.disabled,false);
  ids.exactModelName.value='';await ids.testExactModel.listeners.click[0]();assert(env.lastError&&/精确模型名/.test(env.lastError.message));
  console.log('model_test_ui_test OK');
}
run().catch(e=>{console.error(e);process.exit(1);});
