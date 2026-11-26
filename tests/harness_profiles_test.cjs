// Exercise the actual provider form with synthetic data, no server or secrets.
const fs=require('fs'),path=require('path'),assert=require('assert');
const source=fs.readFileSync(path.join(__dirname,'..','static','app.js'),'utf8');
const html=fs.readFileSync(path.join(__dirname,'..','static','index.html'),'utf8');
const start=source.indexOf('async function submitProvider('),end=source.indexOf('async function loadMemoryHistory(',start);
const fields={};const $=id=>fields[id]??={value:'',checked:false,disabled:false};
const sent=[],state={providers:[{id:'fixture',configured:true}],providerEditingId:'fixture',providerEditVersion:1};
const submit=new Function('$','state','api',`
 const isKimiCodeEndpoint=()=>false,bootstrap=async()=>{},editProvider=()=>{},renderProviderList=()=>{},toast=()=>{};
 ${source.slice(start,end)}
 return submitProvider;
`)($,state,async(route,body)=>{sent.push(JSON.parse(JSON.stringify(body)));return {provider:{id:'fixture'}};});
(async()=>{
 for(const id of ['providerModelOptions','providerModelOverrides','providerContextWindow'])assert(html.includes('id="'+id+'"'));
 $('providerProtocol').value='anthropic';$('providerAuthMode').value='bearer';
 $('providerModelOptions').value='{"output_config":{"effort":"high"}}';
 $('providerModelOverrides').value='{"exact-fixture":{"max_output_tokens":4096,"options":{"output_config":{"effort":"low"}}}}';
 $('providerContextWindow').value='200000';
 await submit();
 assert.deepStrictEqual(sent[0].options,{output_config:{effort:'high'}});
 assert.strictEqual(sent[0].model_overrides['exact-fixture'].max_output_tokens,4096);
 assert.strictEqual(sent[0].context_window_tokens,200000);assert.strictEqual(sent[0].key,'');
 for(const value of ['{','[]','null']){
   $('providerModelOptions').value=value;await assert.rejects(submit,/JSON/);
 }
 assert.strictEqual(sent.length,1);
 $('providerModelOptions').value='{}';$('providerModelOverrides').value='{}';$('providerContextWindow').value='0';
 await submit();assert.deepStrictEqual(sent[1].model_overrides,{});assert.strictEqual(sent[1].context_window_tokens,0);
  const a=source.indexOf('function deepSeekProfileOptions('),b=source.indexOf('function renderProviderTemplateHint(',a);
  const profile=new Function('$','toast',source.slice(a,b)+';return {options:deepSeekProfileOptions,apply:applyDeepSeekProfile};')($,()=>{});
  assert(html.includes('id="applyDeepseekProfile"'));
  for(const [protocol,url,options] of [
    ['chat_completions','https://api.deepseek.com/v1',{thinking:{type:'enabled'},reasoning_effort:'high'}],
    ['anthropic','https://api.deepseek.com/anthropic',{thinking:{type:'enabled'},output_config:{effort:'high'}}],
    ['responses','https://api.deepseek.com',{reasoning:{effort:'high'}}],
  ]){
    assert.deepStrictEqual(profile.options(url,protocol),options);
    $('providerProtocol').value=protocol;$('providerEndpoint').value=url;
    $('providerModelOverrides').value=JSON.stringify({other:{context_chars:30000},'deepseek-flash':{max_output_tokens:4096,options:{temperature:0.4}}});
    profile.apply();const result=JSON.parse($('providerModelOverrides').value);
    assert.strictEqual(result['deepseek-flash'].max_output_tokens,4096);
    assert.strictEqual(result['deepseek-flash'].context_window_tokens,1000000);
    assert.deepStrictEqual(result['deepseek-flash'].options,{temperature:0.4,...options});
    assert.deepStrictEqual(result.other,{context_chars:30000});
    assert.strictEqual(sent.length,2,'preset edits form only; no save/API call');
  }
  for(const url of ['http://api.deepseek.com','https://api.deepseek.com.evil/v1','https://evil/api.deepseek.com','https://api.deepseek.com:444/v1','https://key@api.deepseek.com/v1','https://api.deepseek.com/v1?x=1','https://api.deepseek.com/v1#x','https://api.deepseek.com/v1?','https://api.deepseek.com/v1#','https://api.deepseek.com/proxy','https://api.deepseek.com/other/../v1','https://api.deepseek.com\\v1']){
    assert.strictEqual(profile.options(url,'chat_completions'),null,url);
  }
  assert.strictEqual(profile.options('https://api.deepseek.com/v1','anthropic'),null);
  $('providerProtocol').value='anthropic';$('providerEndpoint').value='https://api.deepseek.com/anthropic';
  for(const bad of ['[]','null','{','{"deepseek-flash":{"options":[]}}']){
    $('providerModelOverrides').value=bad;assert.throws(profile.apply);assert.strictEqual($('providerModelOverrides').value,bad);
  }
 console.log('harness provider controls: ok');
})().catch(error=>{console.error(error);process.exitCode=1;});
