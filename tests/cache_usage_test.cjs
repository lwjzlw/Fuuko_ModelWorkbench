// Offline cache accounting and provider form checks; never reads runtime data or calls a model.
const fs=require('fs'),path=require('path'),assert=require('assert');
const source=fs.readFileSync(path.join(__dirname,'..','static','app.js'),'utf8');
function section(start,end){const a=source.indexOf(start),b=source.indexOf(end,a);assert(a>=0&&b>a);return source.slice(a,b);}
function el(tag,cls='',text=''){
  return {tag,cls,text,children:[],dataset:{},open:false,
    append(...children){for(const child of children){child.parent=this;this.children.push(child);}},
    insertBefore(child,anchor){child.parent=this;const i=this.children.indexOf(anchor);if(i<0)this.children.push(child);else this.children.splice(i,0,child);},
    replaceChildren(...children){this.children=[];this.append(...children);},
    remove(){if(this.parent)this.parent.children=this.parent.children.filter(n=>n!==this);},
    querySelector(selector){for(const child of this.children){if(selector[0]==='.'?child.cls.split(' ').includes(selector.slice(1)):child.tag===selector)return child;const found=child.querySelector?.(selector);if(found)return found;}return null;}
  };
}
const state={chat:{id:'chat'},runs:new Map()};
const helpers=new Function('el','state',`
  const providerLabel=()=> 'Fixture',dateText=()=>'',renderMessageAttachments=()=>{},renderMarkdown=(node,text)=>node.text=text;
  const button=(text)=>el('button','',text),guarded=()=>{},copyText=()=>{},rememberMessage=()=>{},retryLastRun=()=>{};
  ${section('const USAGE_FIELDS=','async function retryLastRun(')}
  return {usageValue,usageSummary,usagePartial,applyUsageEvent,renderUsage,messageNode};
`)(el,state);
const full={requests:2,usage_reported_requests:2,cache_reported_requests:2,input_tokens:12800,output_tokens:300,cache_read_tokens:12000,cache_write_tokens:600,uncached_input_tokens:200,reported_requests:{input_tokens:2,output_tokens:2,cache_read_tokens:2,cache_write_tokens:2,uncached_input_tokens:2}};
assert.strictEqual(helpers.usageValue(full,'input_tokens'),'12,800');
assert.strictEqual(helpers.usageValue({cache_read_tokens:0},'cache_read_tokens'),'0');
for(const value of [null,undefined,-1,NaN,'0',false])assert.strictEqual(helpers.usageValue({cache_read_tokens:value},'cache_read_tokens'),'未报告');
assert(!helpers.usagePartial(full));
assert(helpers.usagePartial({...full,usage_reported_requests:1}));
assert(helpers.usagePartial({...full,cache_reported_requests:1}));
assert(helpers.usagePartial({...full,reported_requests:{...full.reported_requests,cache_write_tokens:1}}));
assert(helpers.usageSummary({...full,cache_read_tokens:null}).includes('缓存读取 未报告'));
assert(helpers.usageSummary({...full,cache_reported_requests:1}).endsWith('已报告部分'));
assert(!helpers.usageSummary({requests:1,usage_reported_requests:0,cache_reported_requests:0,reported_requests:{}}).includes('已报告部分'),'no reported values are unknown, not partial totals');

// Repeated cumulative events replace the snapshot, never double count replayed polls.
const run={};helpers.applyUsageEvent(run,{usage:full});helpers.applyUsageEvent(run,{usage:full});
assert.strictEqual(run.usage.input_tokens,12800);
helpers.applyUsageEvent(run,{usage:{...full,input_tokens:15000}});assert.strictEqual(run.usage.input_tokens,15000);
helpers.applyUsageEvent(run,{usage:null});assert.strictEqual(run.usage.input_tokens,15000);

// History restores accounting; old histories and user messages remain unchanged.
assert.strictEqual(helpers.messageNode({id:'old',role:'assistant',status:'complete',content:'old'}).querySelector('.message-usage'),null);
assert.strictEqual(helpers.messageNode({id:'user',role:'user',content:'question',usage:full}).querySelector('.message-usage'),null);
for(const status of ['pending','complete','error','cancelled']){
  const message=helpers.messageNode({id:status,role:'assistant',status,content:'answer',usage:full});
  const usage=message.querySelector('.message-usage');assert(usage,'usage missing for '+status);
  assert(usage.querySelector('summary').text.includes('缓存读取 12,000'));
  // Token, request and timing details share one row (.message-meta) placed before the actions.
  const meta=message.querySelector('.message-meta');assert(meta&&meta.children.includes(usage),'usage lives in the run-details row');
  if(status!=='pending')assert(message.children.indexOf(meta)<message.children.indexOf(message.querySelector('.message-actions')));
  usage.open=true;helpers.renderUsage(message,{...full,output_tokens:400});
  assert.strictEqual(message.querySelector('.message-usage'),usage);assert(usage.open,'polling must preserve expanded details');
  assert.strictEqual(meta.children.filter(n=>n.cls==='message-usage').length,1);
}
const partial={...full,input_tokens:null,cache_read_tokens:null,cache_write_tokens:null,reported_requests:{...full.reported_requests,input_tokens:1,cache_read_tokens:1,cache_write_tokens:1},known_totals:{input_tokens:6400,cache_read_tokens:0,cache_write_tokens:600}};
assert.strictEqual(helpers.usageValue(partial,'input_tokens'),'6,400（已报告部分）');
assert.strictEqual(helpers.usageValue(partial,'cache_read_tokens'),'0（已报告部分）');
assert.strictEqual(helpers.usageValue({...partial,reported_requests:{cache_read_tokens:0}},'cache_read_tokens'),'未报告');
assert.strictEqual(helpers.usageValue({...partial,known_totals:{}},'cache_write_tokens'),'未报告');
assert(helpers.usageSummary(partial).includes('缓存读取 0（已报告部分）'));
const partialNode=el('article');helpers.renderUsage(partialNode,partial);
assert(partialNode.querySelector('.usage-counts').children.some(n=>n.text==='600（已报告部分）'));
assert(partialNode.querySelector('.usage-note').text.includes('2 次返回用量'));
helpers.renderUsage(partialNode,null);assert.strictEqual(partialNode.querySelector('.message-usage'),null);
assert.match(source,/event\.type==='usage'\)\s*\{?\s*applyUsageEvent\(run,event\);/);
assert(source.includes('if(run.usage||run.context)renderUsage(node,run.usage,run.context)'));

// The actual source form preserves empty-key updates and gates cache control by protocol.
const fields={};const $=id=>fields[id]??=( {value:'',checked:false,disabled:false} );
const sent=[];
const formState={providers:[{id:'fixture',configured:true}],providerEditingId:'fixture',providerEditVersion:1};
const forms=new Function('$','state','api',`
  const isKimiCodeEndpoint=()=>false,bootstrap=async()=>{},editProvider=()=>{},renderProviderList=()=>{},toast=()=>{};
  ${section('function renderProviderPromptCache(',"$('providerTimeoutEnabled').addEventListener")}
  ${section('async function submitProvider(','async function loadMemoryHistory(')}
  return {renderProviderPromptCache,submitProvider};
`)($,formState,async(route,body)=>{sent.push({route,body:JSON.parse(JSON.stringify(body))});return {provider:{id:'fixture'}};});
$('providerProtocol').value='anthropic';$('providerPromptCache').value='anthropic_5m';
forms.renderProviderPromptCache();assert(!$('providerPromptCache').disabled);assert.strictEqual($('providerPromptCache').value,'anthropic_5m');
$('providerProtocol').value='responses';forms.renderProviderPromptCache();assert($('providerPromptCache').disabled);assert.strictEqual($('providerPromptCache').value,'off');
assert(source.includes("$('providerProtocol').addEventListener('change',()=>{$('providerPromptCache').value=defaultPromptCache($('providerProtocol').value);"));
assert(source.includes("function defaultPromptCache(protocol){return protocol==='anthropic'?'anthropic_5m':'off';}"));
$('providerProtocol').value='anthropic';$('providerPromptCache').value='anthropic_1h';forms.renderProviderPromptCache();assert.strictEqual($('providerPromptCache').value,'anthropic_1h');
assert(source.includes("$('providerPromptCache').value=p?.prompt_cache||'off'"));
(async()=>{
  $('providerAuthMode').value='bearer';$('providerProtocol').value='anthropic';$('providerPromptCache').value='anthropic_5m';
  await forms.submitProvider();assert.strictEqual(sent[0].body.prompt_cache,'anthropic_5m');assert.strictEqual(sent[0].body.key,'');assert.strictEqual(sent[0].body.timeout_seconds,0);
  $('providerProtocol').value='chat_completions';await forms.submitProvider();assert.strictEqual(sent[1].body.prompt_cache,'off');assert.strictEqual(sent[1].body.key,'');
  assert(!$('saveProvider').disabled);console.log('cache usage and provider form: ok');
})().catch(error=>{console.error(error);process.exitCode=1;});
