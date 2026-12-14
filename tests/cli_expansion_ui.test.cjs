// Real browser + local static HTTP fixture. No production data, CLI execution or model calls.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),path=require('path'),http=require('http'),assert=require('assert');
const root=path.resolve(__dirname,'..'),output=env.outputDir('cli-expansion-ui');
const chatId='c'.repeat(32),projectId='a'.repeat(32),requests=[],errors=[];
const commands=[
  {name:'help',label:'命令帮助',description:'列出当前 CLI 的命令与支持方式。',mode:'host',action:'display',accepts_arguments:false},
  {name:'compact',label:'压缩上下文',description:'使用 CLI 原生压缩当前会话。',mode:'native',action:'run_command',accepts_arguments:false},
  {name:'model',label:'选择模型',description:'打开工作台模型选择器。',mode:'host',action:'open_models',accepts_arguments:false},
  {name:'login',label:'登录',description:'请在本机终端使用 codex login；工作台不读取登录令牌。',mode:'terminal',action:'unsupported',accepts_arguments:false,usage:'codex login'},
];
const provider={id:'codex_fixture',label:'Codex · 测试 API',protocol:'cli_codex',kind:'cli_api',configured:true,model:'fixture-model',models:['fixture-model'],models_loaded:true,supports_input:true,supports_images:true,api_source_id:'responses_fixture',cli_api_protocol:'responses'};
const sources=[{id:'responses_fixture',label:'已登记 Responses',protocol:'responses',model:'fixture-model',models:['fixture-model','fixture-quality']},{id:'anthropic_fixture',label:'已登记 Anthropic',protocol:'anthropic',model:'fixture-claude',models:['fixture-claude']},{id:'chat_fixture',label:'已登记 Chat',protocol:'chat_completions',model:'fixture-deepseek',models:['fixture-deepseek']}];
const types=[{id:'codex',label:'Codex',protocol:'cli_codex',available:true,api_protocols:['responses']},{id:'dsh',label:'DSH',protocol:'cli_dsh',available:true,api_protocols:['chat_completions','anthropic']},{id:'claude',label:'Claude Code',protocol:'cli_claude',available:true,api_protocols:['anthropic']}];
let values={effort:'high',sandbox:'workspace-write',timeout:0,add_dirs:[]};
const describe=()=>({label:'Codex',available:true,executable:'synthetic/codex.exe',mode_map:{chat:'read-only',read:'read-only',full:'workspace-write'},conversation_id:'synthetic-cli-session',managed_by_cli:['MCP','登录'],info:[['version','版本']],values:{...values},defaults:{effort:'medium',sandbox:'workspace-write',timeout:0,add_dirs:[]},profile:{label:'应用使用习惯',description:'简体中文、质量优先、按项目工作；保留审批与沙箱。'},commands,schema:[{key:'effort',label:'推理强度',type:'select',group:'模型与质量',choices:[['medium','标准'],['high','高']]},{key:'sandbox',label:'执行范围',type:'select',group:'权限与执行',choices:[['read-only','只读'],['workspace-write','项目内写入']]},{key:'timeout',label:'等待上限（秒）',type:'int',min:0,max:600,group:'权限与执行'},{key:'add_dirs',label:'附加工作目录',type:'lines',group:'项目上下文'}]});
const project={id:projectId,name:'CLI 合成项目',path:'D:/synthetic-cli-project',archived:false};
const chat={id:chatId,title:'CLI 能力验证',project_id:projectId,provider:provider.id,model:provider.model,origin:'human',messages:[],links:[],archived:false,updated_at:'2026-11-10T01:00:00Z',created_at:'2026-11-10T01:00:00Z'};
let server,browser;
function reply(res,value,status=200){res.writeHead(status,{'Content-Type':'application/json; charset=utf-8'});res.end(JSON.stringify(value));}
async function handle(req,res){const url=new URL(req.url,'http://fixture');let body='';for await(const data of req)body+=data;const parsed=body?JSON.parse(body):null;requests.push({path:url.pathname,query:url.search,body:parsed});
 if(url.pathname==='/api/bootstrap')return reply(res,{providers:[provider,...sources.map(p=>({...p,kind:'api',configured:true}))],projects:[project],default_provider:provider.id,default_model:provider.model,default_mode:'full'});
 if(url.pathname==='/api/chats')return reply(res,{chats:[chat]});
 if(url.pathname==='/api/chat')return reply(res,{chat});
 if(url.pathname==='/api/cli/catalog')return reply(res,{types,api_sources:sources});
 if(url.pathname==='/api/cli/options'){if(parsed)values={...parsed.values};return reply(res,describe());}
 if(url.pathname==='/api/cli/profile'){values.effort='high';return reply(res,describe());}
 if(url.pathname==='/api/cli/commands')return reply(res,{commands});
 if(url.pathname==='/api/cli/command'){
   if(parsed.command==='help')return reply(res,{action:'display',text:'当前类型共有 4 条命令，登录需在终端完成。'});
   if(parsed.command==='compact')return reply(res,{action:'run_command',cli_command:{name:'compact',arguments:''}});
   if(parsed.command==='model')return reply(res,{action:'open_models'});
   return reply(res,{error:'此命令不支持在工作台执行。'},400);
 }
 if(url.pathname==='/api/send')return reply(res,{run_id:'synthetic-command-run',omitted_messages:0});
 if(url.pathname==='/api/run')return reply(res,{status:'complete',events:[],next:0});
 if(url.pathname==='/api/models')return reply(res,{models:[{id:'fresh-model',capabilities:['text','tools','vision']}]});
 if(url.pathname==='/api/providers')return reply(res,{provider:{id:provider.id}});
 if(url.pathname.startsWith('/api/'))return reply(res,{ok:true,items:[],chats:[],runs:[],next_offset:null,item:null});
 const rel=url.pathname==='/'?'index.html':decodeURIComponent(url.pathname.slice(1)),file=path.resolve(root,'static',rel),base=path.resolve(root,'static')+path.sep;
 if(!file.startsWith(base)||!fs.existsSync(file))return res.writeHead(404).end();
 const mime={'.html':'text/html','.js':'text/javascript','.css':'text/css','.woff2':'font/woff2'}[path.extname(file)]||'application/octet-stream';res.writeHead(200,{'Content-Type':mime+'; charset=utf-8'});res.end(fs.readFileSync(file));
}
async function main(){
 server=http.createServer((req,res)=>handle(req,res).catch(error=>{errors.push(error.message);reply(res,{error:error.message},500);}));await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));const base='http://127.0.0.1:'+server.address().port;
 browser=await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true});const page=await browser.newPage({viewport:{width:1280,height:900}});page.on('pageerror',error=>errors.push(error.message));await page.route('**/*',route=>new URL(route.request().url()).origin===base?route.continue():route.abort());
 await page.goto(base+'/#token=synthetic&chat='+chatId);await page.waitForFunction(id=>state.chat?.id===id,chatId);
 await page.locator('#modelPickerTrigger').click();
 await page.locator('#modelKindTabs .model-kind-tab').filter({hasText:'CLI + 外部 API'}).click();
 await page.selectOption('#modelSourceFilter',provider.id);
 await page.locator('#refreshModelCatalog').click();await page.waitForFunction(()=>!document.querySelector('#refreshModelCatalog').disabled);
 assert.deepEqual(requests.filter(r=>r.path==='/api/models').map(r=>r.query),['?provider=responses_fixture&refresh=1']);
 assert.deepEqual(await page.locator('.model-option-main>strong').allTextContents(),['fresh-model']);
 assert.equal(await page.evaluate(()=>state.model),'fixture-model');
 await page.locator('#modelKindTabs .model-kind-tab').filter({hasText:'工作台 API'}).click();
 await page.selectOption('#modelSourceFilter','responses_fixture');
 assert.deepEqual(await page.locator('.model-option-main>strong').allTextContents(),['fresh-model']);
 await page.locator('[data-close-dialog="modelDialog"]').click();
 await page.evaluate(()=>openCliSettings(state.provider));assert(await page.locator('[data-cli-key="effort"]').isVisible());
 assert(await page.locator('[data-cli-key="timeout"]').isHidden());
 await page.locator('#cliDialog').screenshot({path:path.join(output,'simple-cli.png')});
 await page.locator('.cli-advanced>summary').click();assert(await page.locator('[data-cli-key="timeout"]').isVisible());
 await page.locator('#cliPresets>summary').click();
 await page.locator('#cliResetDefaults').click();assert.equal(await page.locator('[data-cli-key="effort"]').inputValue(),'medium');assert(!requests.some(r=>r.path==='/api/cli/options'&&r.body));
 await page.locator('#cliSaveOptions').click();await page.waitForFunction(()=>cliPanel.data.values.effort==='medium');assert.deepEqual(requests.find(r=>r.path==='/api/cli/options'&&r.body).body.values,describe().defaults);
 await page.locator('#cliApplyProfile').click();await page.waitForFunction(()=>cliPanel.data.values.effort==='high');assert(requests.some(r=>r.path==='/api/cli/profile'&&r.body.apply===true));
 await page.screenshot({path:path.join(output,'settings-desktop.png')});
 await page.locator('#cliCommandsTab').click();assert.equal(await page.locator('.cli-command-row').count(),4);await page.locator('.cli-command-row').filter({hasText:'/login'}).getByRole('button',{name:'查看说明'}).click();assert.match(await page.locator('#cliCommandOutput').textContent(),/本机终端/);assert(!requests.some(r=>r.path==='/api/send'));
 await page.locator('#cliCommandInput').fill('/help');await page.locator('#cliExecuteCommand').click();await page.waitForFunction(()=>document.querySelector('#cliCommandOutput').textContent.includes('4 条命令'));assert(!requests.some(r=>r.path==='/api/send'));
 await page.screenshot({path:path.join(output,'commands-desktop.png')});
 const unknown=await page.evaluate(async()=>{try{await executeCliCommand('/unknown');return '';}catch(error){return error.message;}});assert.match(unknown,/不支持/);assert(!requests.some(r=>r.path==='/api/send'));
 await page.locator('[data-close-dialog="cliDialog"]').click();await page.locator('#promptInput').fill('/co');await page.waitForSelector('#cliCommandSuggestions:not([hidden])');assert.match(await page.locator('#cliCommandSuggestions').textContent(),/compact/);
 await page.locator('#promptInput').fill('/compact');await page.evaluate(()=>sendMessage());await page.waitForFunction(()=>!state.runs.size);const sent=requests.find(r=>r.path==='/api/send');assert.deepEqual(sent.body.cli_command,{name:'compact',arguments:''});assert.equal(sent.body.text,'/compact');
 // Capabilities belong to the adapter, independently of source category.
 const capabilities=await page.evaluate(()=>{const p=selectedProvider();p.kind='cli';p.supports_input=true;state.runs.set(state.chat.id,{status:'running'});syncSteer();const inputShown=!document.querySelector('#steerRun').hidden;p.supports_input=false;syncSteer();const inputHidden=document.querySelector('#steerRun').hidden;state.runs.clear();p.supports_images=false;const blocked=draftAttachmentIssue({attachments:[{kind:'image',status:'ready'}]});p.supports_images=true;return {inputShown,inputHidden,blocked};});assert(capabilities.inputShown&&capabilities.inputHidden);assert.match(capabilities.blocked,/不支持图片/);
 await page.evaluate(()=>{openProviderSettings();editProvider();});await page.waitForFunction(()=>cliCatalog.types.length===3);await page.selectOption('#providerProtocol','cli_codex');assert(await page.locator('#providerAdvanced').isHidden());assert.match(await page.locator('#providerCliHint').textContent(),/由所选 CLI 管理/);assert.deepEqual(await page.locator('#providerApiSource option').evaluateAll(nodes=>nodes.map(n=>n.value)),['','responses_fixture']);await page.selectOption('#providerApiSource','responses_fixture');assert(await page.locator('#providerApiKey').isDisabled());assert(await page.locator('#providerKeyField').isHidden());assert.equal(await page.locator('#providerDefaultModel').inputValue(),'fixture-model');await page.locator('#providerDefaultModel').fill('fixture-quality');await page.locator('#providerName').fill('Codex quality');await page.evaluate(()=>submitProvider());const saved=requests.find(r=>r.path==='/api/providers'&&r.body);assert.equal(saved.body.api_source_id,'responses_fixture');assert.equal(saved.body.cli_api_protocol,'responses');assert.equal(saved.body.model,'fixture-quality');assert(!Object.hasOwn(saved.body,'key'));
 await page.evaluate(()=>editProvider());await page.selectOption('#providerProtocol','cli_dsh');assert.deepEqual(await page.locator('#providerApiSource option').evaluateAll(nodes=>nodes.map(n=>n.value)),['','anthropic_fixture','chat_fixture']);await page.selectOption('#providerApiSource','chat_fixture');assert.equal(await page.locator('#providerCliApiProtocol').inputValue(),'chat_completions');
 await page.setViewportSize({width:390,height:844});await page.screenshot({path:path.join(output,'api-binding-mobile.png')});assert(await page.locator('#providerDialog').evaluate(node=>node.getBoundingClientRect().right<=innerWidth&&node.getBoundingClientRect().left>=0));
 assert.deepEqual(errors,[]);console.log('cli_expansion_ui OK: typed settings, defaults/profile, per-type command handling, native RPC wire, API reuse, capability gates; screenshots '+output);
}
main().catch(error=>{console.error(error);process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();if(server)await new Promise(resolve=>server.close(resolve));});
