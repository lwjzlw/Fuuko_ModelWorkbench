// Real browser check of readable CLI tool cards and nested subagent tools. Synthetic events; no CLI or model.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),os=require('os'),path=require('path'),cp=require('child_process'),assert=require('assert');
const root=path.resolve(__dirname,'..'),data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-tool-views-')),output=env.outputDir('tool-views');
const delay=ms=>new Promise(r=>setTimeout(r,ms));let server,browser,session,base;const errors=[];
async function api(route,body){const r=await fetch(base+route,{method:body===undefined?'GET':'POST',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});const j=await r.json();assert.equal(r.status,200,JSON.stringify(j));return j;}
const cc=(tool,id,input,extra={})=>({name:'cc·'+tool,call_id:'cc-'+id,status:'complete',arguments:{source:'claude',tool,input,...(extra.lines?{lines:extra.lines}:{})},result:{ok:true,result:{source:'claude',output:'ok'}},...extra.origin});
async function main(){
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{id:'api_fixture',label:'Synthetic API',protocol:'anthropic',base_url:'https://synthetic.invalid',model:'fixture-model',auth:{mode:'none'},models:['fixture-model']}]}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false}));
  server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--idle-seconds','0'],{windowsHide:true,stdio:['ignore','ignore','pipe']});let stderr='';server.stderr.on('data',c=>stderr+=c);
  for(let i=0;i<100;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await delay(100);}assert(session,stderr);base='http://127.0.0.1:'+session.port;
  browser=await chromium.launch({channel:'msedge',headless:true});const page=await browser.newPage({viewport:{width:1100,height:1000}});page.on('pageerror',e=>errors.push(e.message));
  await page.goto(base+'/#token='+session.token);await page.waitForFunction(()=>typeof renderTools==='function'&&state.connected);
  const tools=[
    cc('Bash','b1',{command:'python -m unittest tests.test_x',description:'Run unit tests'}),
    cc('Edit','e1',{file_path:'C:/Projects/ModelWorkbench/static/app.js',old_string:'old line',new_string:'new line\nsecond'},{lines:{old_string:1,new_string:2}}),
    cc('TodoWrite','t1',{todos:[{content:'读代码',status:'completed'},{content:'改测试',status:'in_progress',activeForm:'正在改测试'},{content:'写报告',status:'pending'}]}),
    {...cc('Agent','a1',{description:'Map tool display',subagent_type:'Explore',prompt:'long brief'}),status:'running',target_agent_label:'Explore · Map tool display'},
    {...cc('Grep','g1',{pattern:'toolPreview',path:'D:/p/static'}),parent_call_id:'cc-a1',agent_id:'ag7',agent_label:'Explore · Map tool display'},
    {...cc('Read','r1',{file_path:'D:/p/static/app.js',offset:540,limit:80}),status:'running',parent_call_id:'cc-a1',agent_id:'ag7',agent_label:'Explore · Map tool display'},
    {name:'cc·mcp__workbench_wechat__wechat_search',call_id:'cc-m1',status:'complete',arguments:{source:'claude',tool:'mcp__workbench_wechat__wechat_search',input:{query:'周会'}}},
    {name:'cc·Read',call_id:'cc-old',status:'complete',arguments:{source:'claude',parameters:'{"file_path": "D:/legacy/old.py", "limit": 20'}},
  ];
  const info=await page.evaluate(async tools=>{const node=document.createElement('div');node.className='message assistant';node.append(Object.assign(document.createElement('div'),{className:'message-content'}));(document.querySelector('#messages')||document.querySelector('main')||document.body).append(node);renderTools(node,tools);node.querySelector('.tool-details').open=true;
    const top=[...node.querySelectorAll('.tool-log>.tool-entry')],titles=top.map(e=>e.querySelector('summary strong').textContent),previews=top.map(e=>e.querySelector('summary .tool-preview').textContent);
    const agent=top[3];agent.open=true;const edit=top[1];edit.open=true;const todo=top[2];todo.open=true;await new Promise(r=>setTimeout(r,80));
    return {count:node.querySelector('.tool-count').textContent,titles,previews,children:agent.querySelectorAll('.tool-children>.tool-entry').length,childNote:agent.querySelector('.tool-child-note')?.textContent,
      childTitle:agent.querySelector('.tool-children .tool-entry summary strong')?.textContent,diff:[...edit.querySelectorAll('.tool-diff-line')].map(x=>x.textContent),rawClosed:!edit.querySelector('.tool-value[data-kind="args"]').open,
      todos:[...todo.querySelectorAll('.tool-todo')].map(x=>x.textContent),status:toolStatusText(tools[5],{})};},tools);
  await page.screenshot({path:path.join(output,'tool-views.png'),fullPage:true});
  assert.equal(info.count,'8 条（含子代理 2 条）');
  assert.deepEqual(info.titles,['命令','修改','待办','委派给 Explore · Map tool display · 子代理','MCP workbench_wechat · wechat_search','读取']);
  assert.equal(info.previews[0],'Run unit tests · $ python -m unittest tests.test_x');
  assert.equal(info.previews[1],'…/ModelWorkbench/static/app.js · −1 +2 行');
  assert.equal(info.previews[2],'1/3 完成 · 进行中：正在改测试');
  assert.equal(info.previews[4],'周会');assert.equal(info.previews[5],'D:/legacy/old.py','legacy clipped JSON still yields the path');
  assert.equal(info.children,2);assert.match(info.childNote,/子代理 2 步 · 正在读取文件：/);
  assert.equal(info.childTitle,'子代理 Explore · Map tool display · 搜索');
  assert.deepEqual(info.diff,['− old line','+ new line','+ second']);assert(info.rawClosed,'raw JSON folded for known tools');
  assert.deepEqual(info.todos,['✓读代码','▶正在改测试','○写报告']);
  assert.match(info.status,/^正在子代理 Explore · Map tool display 读取文件：/);
  assert.deepEqual(errors,[]);console.log('tool_views_ui OK');
}
main().catch(e=>{console.error(e);process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();if(server){try{await api('/api/shutdown',{});}catch{}for(let i=0;i<30&&server.exitCode===null;i++)await delay(100);if(server.exitCode===null)server.kill();await delay(200);}const r=path.resolve(data),tmp=path.resolve(os.tmpdir())+path.sep;if(r.startsWith(tmp)&&path.basename(r).startsWith('mw-tool-views-'))fs.rmSync(r,{recursive:true,force:true});});
