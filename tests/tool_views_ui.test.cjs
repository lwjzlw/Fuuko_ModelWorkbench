// Real browser check of readable CLI tool cards and nested subagent tools. Synthetic events; no CLI or model.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),os=require('os'),path=require('path'),cp=require('child_process'),assert=require('assert');
const root=path.resolve(__dirname,'..'),data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-tool-views-')),output=env.outputDir('tool-views');
const delay=ms=>new Promise(r=>setTimeout(r,ms));let server,browser,session,base;const errors=[];
async function api(route,body){const r=await fetch(base+route,{method:body===undefined?'GET':'POST',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});const j=await r.json();assert.equal(r.status,200,JSON.stringify(j));return j;}
const cc=(tool,id,input,extra={})=>({name:'cc·'+tool,call_id:'cc-'+id,status:'complete',arguments:{source:'claude',tool,input,...(extra.lines?{lines:extra.lines}:{})},result:{ok:true,result:{source:'claude',output:'ok'}},...extra.origin});
async function main(){
  assert(fs.readFileSync(path.join(root,'static/cli-receipts.js')).equals(fs.readFileSync(path.join(root,'mobile_remote/web/cli-receipts.js'))),'phone and desktop must ship the same renderer');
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
    {name:'cc·mcp__demo_server__demo_search',call_id:'cc-m1',status:'complete',arguments:{source:'claude',tool:'mcp__demo_server__demo_search',input:{query:'周会'}}},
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
  assert.deepEqual(info.titles,['终端','修改','待办','委派给 Explore · Map tool display · 子代理','MCP demo_server · demo_search','读取']);
  assert.equal(info.previews[0],'Run unit tests');
  assert.equal(info.previews[1],'−1 +2 行');
  assert.equal(info.previews[2],'1/3 完成 · 进行中：正在改测试');
  assert.equal(info.previews[4],'周会');assert.equal(info.previews[5],'','resource links replace repeated path text');
  assert.equal(info.children,2);assert.match(info.childNote,/子代理 2 步 · 正在读取文件：/);
  assert.equal(info.childTitle,'子代理 Explore · Map tool display · 搜索');
  assert.deepEqual(info.diff,['− old line','+ new line','+ second']);assert(info.rawClosed,'raw JSON folded for known tools');
  assert.deepEqual(info.todos,['✓读代码','▶正在改测试','○写报告']);
  assert.match(info.status,/^正在子代理 Explore · Map tool display 读取文件：/);
  const additional=await page.evaluate(()=>{
    const tools=[
      {name:'agy·read_file',arguments:{source:'agy',tool:'read_file',title:'File /D:/p/a.txt',input:{Path:'D:/p/a.txt'}}},
      {name:'kimi·Shell',arguments:{source:'kimi',tool:'Shell',input:{command:'python -V'}}},
      {name:'read_file',arguments:{source:'dsh',tool:'read_file',input:{path:'settings.json'}},result:{ok:true,text:'fixture data'}},
      {name:'codex_mcpToolCall',arguments:{server:'fixture',tool:'lookup',arguments:{query:'保留服务和工具归属'}}},
      {name:'codex_commandExecution',arguments:{command:'exit 3'},result:{aggregatedOutput:'stderr fixture',error_summary:'退出码 3'},status:'error'}
    ];
    const node=document.createElement('div');node.append(Object.assign(document.createElement('div'),{className:'message-content'}));
    document.body.append(node);renderTools(node,tools);
    node.querySelector('.tool-details').open=true;
    node.querySelectorAll('.tool-entry').forEach(e=>e.open=true);
    return new Promise(resolve=>setTimeout(()=>resolve({views:tools.map(t=>[MWReceipts.toolView(t).label,MWReceipts.toolPreview(t)]),
      text:[...node.querySelectorAll('.tool-readable')].map(x=>x.textContent).join(' ')}),100));
  });
  assert.deepEqual(additional.views,[['读取','D:/p/a.txt'],['终端','终端任务'],['读取','settings.json'],['MCP','fixture · lookup'],['终端','终端任务']]);
  for(const text of ['fixture data','stderr fixture','退出码 3'])assert(additional.text.includes(text));
  const native=await page.evaluate(async()=>{
    const tools=[
      {name:'read_file',call_id:'native-read',status:'complete',arguments:{path:'D:/project/src/main.py',offset:1024,max_bytes:8192},result:{ok:true,result:{content:'native file contents'}}},
      {name:'run_command',call_id:'native-command',status:'running',arguments:{script:'python -m unittest tests.test_example',cwd:'D:/project',timeout:120}},
      {name:'search_text',call_id:'native-search',status:'complete',arguments:{path:'D:/project',text:'renderTools',glob:'*.js'}},
      {name:'toolbox_call',call_id:'native-memory',status:'complete',arguments:{tool:'memory_search',arguments:{query:'界面显示'}},result:{ok:true,result:{tool:'memory_search',result:{text:'native lookup result'}}}},
      {name:'apply_patch',call_id:'native-patch',status:'complete',arguments:'*** Begin Patch\n*** Update File: static/app.js\n@@\n-old\n+new\n*** End Patch'},
      {name:'ask_user',call_id:'native-question',status:'waiting',arguments:{question:'是否采用紧凑显示？'}}
    ];
    const node=document.createElement('div');node.append(Object.assign(document.createElement('div'),{className:'message-content'}));
    document.body.append(node);renderTools(node,tools);node.querySelector('.tool-details').open=true;
    const entries=[...node.querySelectorAll('.tool-log>.tool-entry')];entries[0].open=true;entries[1].open=true;entries[3].open=true;
    await new Promise(r=>setTimeout(r,80));
    const raw=entries[0].querySelector('.tool-value[data-kind="args"]');raw.open=true;
    tools[1]={...tools[1],status:'complete',result:{ok:true,result:{output:'native command result'}}};
    renderTools(node,tools);await new Promise(r=>setTimeout(r,80));
    return {titles:entries.map(e=>e.querySelector('summary strong').textContent),previews:tools.map(t=>MWReceipts.toolPreview(t)),
      read:entries[0].querySelector('.tool-readable').textContent,command:entries[1].querySelector('.tool-readable').textContent,
      memory:entries[3].querySelector('.tool-readable').textContent,live:node.querySelector('.tool-live-count').textContent,
      state:entries[1].dataset.status,sameNode:entries[0]===node.querySelector('.tool-entry'),rawOpen:raw.open,
      readStatus:MWReceipts.toolStatusText(tools[0],{}),memoryStatus:MWReceipts.toolStatusText(tools[3],{})};
  });
  assert.deepEqual(native.titles,['读取','终端','搜索','检索记忆','修改','向你提问']);
  assert.equal(native.previews[0],'…/project/src/main.py · 字节 1024 起');
  assert.equal(native.previews[1],'终端任务');
  assert.equal(native.previews[2],'renderTools · *.js D:/project');
  assert.equal(native.previews[3],'界面显示');assert.equal(native.previews[4],'static/app.js');
  assert.match(native.read,/字节 1024 起，最多 8192 字节/);assert.match(native.read,/native file contents/);
  for(const text of ['120 秒','native command result','D:/project'])assert(native.command.includes(text));
  assert.match(native.memory,/native lookup result/);assert.equal(native.live,'1 条等你处理');assert.equal(native.state,'complete');
  assert(native.sameNode&&native.rawOpen,'polling preserves opened receipt nodes and raw detail choice');
  assert.equal(native.readStatus,'读取文件完成，继续处理…');assert.equal(native.memoryStatus,'检索记忆完成，继续处理…');
  const clipped=await page.evaluate(async()=>{
    const node=document.createElement('div');node.append(Object.assign(document.createElement('div'),{className:'message-content'}));document.body.append(node);
    renderTools(node,[{name:'write_file',status:'complete',arguments:{path:'example.txt',content:'synthetic line\n'.repeat(45)}}]);
    node.querySelector('.tool-entry').open=true;await new Promise(r=>setTimeout(r,80));
    return {lines:node.querySelectorAll('.tool-diff-line').length,hint:node.querySelector('.field-hint').textContent,
      catalog:MWReceipts.toolView({name:'toolbox',arguments:{action:'describe',tool:'read_file'}}).label};
  });
  assert.equal(clipped.lines,40);assert.match(clipped.hint,/预览已省略后续内容/);assert.equal(clipped.catalog,'查找工具箱');
  const resources=await page.evaluate(()=>{
    const read={name:'read_file',status:'complete',arguments:{path:'src/main.py'},result:{ok:true,result:{path:'D:/project/src/main.py'}}};
    const edit={name:'codex_fileChange',status:'complete',arguments:{changes:[{path:'D:/project/src/main.py'},{path:'D:\\project\\src\\main.py'}]}};
    const image={name:'view_image',status:'complete',arguments:{path:'D:/project/preview.png'}};
    const web={name:'toolbox_call',status:'complete',arguments:{tool:'deepseek_search',arguments:{query:'资源展示'}},result:{ok:true,result:{results:[
      {title:'界面参考',url:'https://example.com/guide#section'},
      {title:'重复结果',url:'https://example.com/guide'},
      {title:'非法协议',url:'javascript:alert(1)'}]}}};
    const directory={name:'agy·list_dir',arguments:{source:'agy',input:{path:'D:/project/static'}}};
    const many=MWReceipts.toolResources({...web,result:{results:Array.from({length:85},(_,index)=>({url:'https://example.com/'+index}))}});
    const cwdRead=MWReceipts.toolResources({...read,arguments:{path:'src/main.py',cwd:'D:/project'}});
    const generated=MWReceipts.toolResources({name:'toolbox_call',status:'complete',arguments:{tool:'laozhang_generate_image',arguments:{prompt:'synthetic'}},result:{result:{saved:'D:/project/result.png'}}});
    const nested={url:'https://example.com/deep'};nested.result=nested;
    let wrapped=nested;for(let index=0;index<30;index++)wrapped={result:{results:[wrapped]}};
    const longURL='https://example.com/?q='+'a'.repeat(6000);
    return {read:MWReceipts.toolResources(read),edit:MWReceipts.toolResources(edit),image:MWReceipts.toolResources(image),
      web:MWReceipts.toolResources(web),directory:MWReceipts.toolResources(directory),
      cwd:cwdRead,generated,many:{length:many.length,last:many.at(-1).url},
      deep:MWReceipts.toolResources({...web,result:wrapped}),
      longURL:MWReceipts.resourceTarget(longURL,'url'),
      lateTextURL:MWReceipts.toolResources({name:'cc·WebSearch',status:'complete',arguments:{source:'claude',tool:'WebSearch',input:{query:'fixture'}},result:{result:{output:'a'.repeat(50000)+' https://example.com/late'}}}),
      longPath:MWReceipts.resourceTarget('D:/project/'+'folder/'.repeat(700)+'source.py','file'),
      mismatchedCwd:MWReceipts.toolResources({...read,arguments:{path:'src/main.py',cwd:'D:/projectA'},result:{path:'D:/projectB/src/main.py'}}),
      anotherCwd:MWReceipts.toolResources({...read,arguments:{path:'src/main.py',cwd:'D:/another'},result:undefined}),
      failedWrite:MWReceipts.toolResources({name:'write_file',status:'complete',arguments:{path:'D:/project/output.txt',content:'fixture'},result:{ok:false}}),
      failedEdit:MWReceipts.toolResources({name:'edit_file',status:'complete',arguments:{path:'D:/project/source.py'},result:{success:false}}),
      textSearch:MWReceipts.toolResources({name:'cc·WebSearch',status:'complete',arguments:{source:'claude',tool:'WebSearch',input:{query:'搜索来源'}},result:{result:{output:'[公开参考](https://example.com/reference)\nhttps://example.org/result。'}}}),
      unknownPreview:MWReceipts.toolPreview({name:'plugin_execute',arguments:{script:'$private = run_command()'}}),
      command:MWReceipts.toolResources({name:'run_command',arguments:{script:'Get-Content private.txt'}}),
      commandLiteral:MWReceipts.toolResources({name:'codex_commandExecution',status:'complete',arguments:{command:'Get-Content -LiteralPath "src/my notes.txt"',cwd:'D:/project'}}),
      commandUnsafe:MWReceipts.toolResources({name:'run_command',arguments:{script:'Get-Content secret.txt | Send-Thing'}}),
      commandVariable:MWReceipts.toolResources({name:'run_command',arguments:{script:'cat $selected'}}),
      commandFailed:MWReceipts.toolResources({name:'codex_commandExecution',status:'complete',arguments:{command:'cat missing.txt'},result:{exitCode:1}}),
      commandActions:MWReceipts.toolResources({name:'codex_commandExecution',status:'complete',arguments:{command:'complex command',cwd:'D:/project',commandActions:[{type:'read',path:'src/a.py'},{type:'read',path:'src/b.py'},{type:'other',path:'irrelevant'}]}}),
      claudeMcp:MWReceipts.toolResources({name:'cc·mcp__workspace__read_file',status:'complete',arguments:{source:'claude',tool:'mcp__workspace__read_file',input:{file_path:'D:/project/src/a.py'}}}),
      codexMcp:MWReceipts.toolResources({name:'codex_mcpToolCall',status:'complete',arguments:{tool:'view_image',arguments:{path:'D:/project/image.png'}}}),
      mcpResults:MWReceipts.toolResources({name:'codex_mcpToolCall',status:'complete',arguments:{tool:'lookup'},result:{result:{
        content:[{type:'resource_link',uri:'https://example.org/resource',name:'网页资源'},{type:'resource',resource:{uri:'file:///D:/project/embedded.png'}},{type:'resource_link',uri:'file:///D:/project/image',mimeType:'image/png'}],
        structuredContent:{files:[{path:'D:/project/structured.txt'}]}}}}),
      mcpFailed:MWReceipts.toolResources({name:'cc·mcp__workspace__read_file',status:'complete',arguments:{source:'claude',tool:'mcp__workspace__read_file',input:{file_path:'D:/project/missing.txt'}},result:{result:{isError:true}}}),
      failed:MWReceipts.toolResources({...web,status:'error'}),
      authenticated:MWReceipts.resourceTarget('https://user:password@example.com/','url'),
      unsafe:MWReceipts.resourceTarget('javascript:alert(1)','url'),
      legacy:MWReceipts.toolResources({name:'cc·Read',arguments:{source:'claude',parameters:'{"file_path":"D:/legacy/source.py"'}}),
      patch:MWReceipts.toolResources({name:'apply_patch',arguments:'*** Begin Patch\n*** Update File: src/a.py\n*** Add File: src/b.py\n*** End Patch'})};
  });
  assert.equal(resources.read.length,1);assert.equal(resources.read[0].path,'D:/project/src/main.py');
  assert.equal(resources.edit.length,1);assert.equal(resources.edit[0].action,'change');
  assert.equal(resources.image[0].kind,'image');assert.equal(resources.directory[0].kind,'directory');
  assert.equal(resources.web.length,1);assert.equal(resources.web[0].label,'界面参考');assert.equal(resources.web[0].action,'search');
  assert.equal(resources.command[0].path,'private.txt');
  assert.equal(resources.commandLiteral[0].path,'src/my notes.txt');assert.equal(resources.commandLiteral[0].cwd,'D:/project');
  assert.equal(resources.commandUnsafe.length,0);assert.equal(resources.commandVariable.length,0);
  assert.equal(resources.commandFailed[0].path,'missing.txt');assert.equal(resources.commandFailed[0].status,'error');
  assert.deepEqual(resources.commandActions.map(item=>item.path),['src/a.py','src/b.py']);
  assert.equal(resources.claudeMcp[0].path,'D:/project/src/a.py');assert.equal(resources.codexMcp[0].kind,'image');
  assert.deepEqual(resources.mcpResults.map(item=>item.url||item.path),['https://example.org/resource','D:/project/embedded.png','D:/project/image','D:/project/structured.txt']);
  assert.equal(resources.mcpResults[1].kind,'image');assert.equal(resources.mcpResults[2].kind,'image');assert.equal(resources.mcpFailed[0].status,'error');assert.equal(resources.failed.length,0);
  assert.equal(resources.cwd[0].cwd,'D:/project');assert(resources.cwd[0].key.includes('d:/project/src/main.py'));
  assert.equal(resources.cwd[0].path,'D:/project/src/main.py');
  assert.equal(resources.mismatchedCwd.length,2,'an absolute result in another cwd must preserve both declared targets');
  assert.equal(resources.mismatchedCwd[0].path,'src/main.py');assert.equal(resources.mismatchedCwd[1].path,'D:/projectB/src/main.py');
  assert.notEqual(resources.cwd[0].key,resources.anotherCwd[0].key,'same relative name in different working directories stays distinct');
  assert.equal(resources.failedWrite[0].status,'error');assert.equal(resources.failedEdit[0].status,'error');
  assert.equal(resources.generated[0].kind,'image');assert.equal(resources.generated[0].action,'create');
  assert.deepEqual(resources.many,{length:85,last:'https://example.com/84'});
  assert.equal(resources.deep[0].url,'https://example.com/deep');assert.equal(resources.deep.length,1,'visited tracking terminates cyclic input');
  assert.equal(resources.longURL.value,'https://example.com/?q='+'a'.repeat(6000));
  assert.equal(resources.lateTextURL[0].url,'https://example.com/late');assert(resources.longPath.value.length>4096);
  assert.equal(resources.authenticated.value,'https://user:password@example.com/');
  assert.equal(resources.textSearch.length,2);assert.equal(resources.textSearch[0].label,'公开参考');
  assert.equal(resources.unknownPreview,'终端任务');
  assert.equal(resources.unsafe,null);assert.equal(resources.legacy[0].path,'D:/legacy/source.py');assert.equal(resources.patch.length,2);
  const linked=await page.evaluate(()=>{
    const node=document.createElement('div');node.id='resource-link-fixture';node.className='message assistant';node.append(Object.assign(document.createElement('div'),{className:'message-content'}));document.body.append(node);
    const calls=[];node._resourceCalls=calls;
    MWReceipts.renderTools(node,[{name:'view_image',call_id:'image-click',status:'complete',arguments:{path:'D:/project/preview.png'}}],null,
      {renderResource(resource){const button=document.createElement('button');button.type='button';button.textContent=resource.label;button.addEventListener('click',()=>calls.push(resource));return button;}});
    node.querySelector('.tool-details').open=true;
    return node.querySelector('.tool-resource').textContent;
  });
  assert.equal(linked,'preview.png');await page.locator('#resource-link-fixture .tool-resource').click();
  const opened=await page.locator('#resource-link-fixture').evaluate(node=>({calls:node._resourceCalls,open:node.querySelector('.tool-entry').open}));
  assert.equal(opened.calls[0].kind,'image');assert.equal(opened.calls[0].path,'D:/project/preview.png');assert.equal(opened.open,false,'resource actions do not toggle the tool details');
  await page.evaluate(()=>{
    const node=document.createElement('div');node.id='resource-pagination-fixture';node.className='message assistant';node.append(Object.assign(document.createElement('div'),{className:'message-content'}));document.body.append(node);
    node._tools=[{name:'deepseek_search',call_id:'many-results',status:'running',arguments:{query:'fixture'},result:{results:Array.from({length:85},(_,index)=>({title:'来源 '+index,url:'https://example.com/'+index}))}}];
    node._calls=[];node._options={renderResource(resource){const button=document.createElement('button');button.type='button';button.textContent=resource.label;button.addEventListener('click',()=>node._calls.push(resource.url));return button;}};
    MWReceipts.renderTools(node,node._tools,null,node._options);node.querySelector('.tool-details').open=true;
  });
  const paged=page.locator('#resource-pagination-fixture');
  assert.equal(await paged.locator('.tool-resource').count(),6);
  await paged.locator('.tool-resource-more').click();assert.equal(await paged.locator('.tool-resource').count(),12);
  await paged.evaluate(node=>{node._tools[0]={...node._tools[0],status:'complete'};MWReceipts.renderTools(node,node._tools,null,node._options);});
  assert.equal(await paged.locator('.tool-resource').count(),12,'polling preserves the number of visible resources');
  while(await paged.locator('.tool-resource-more').count())await paged.locator('.tool-resource-more').click();
  assert.equal(await paged.locator('.tool-resource').count(),85,'every saved source remains reachable through normal resource actions');
  await paged.locator('.tool-resource').last().click();
  const pagedResult=await paged.evaluate(node=>({calls:node._calls,open:node.querySelector('.tool-entry').open}));
  assert.deepEqual(pagedResult.calls,['https://example.com/84']);assert.equal(pagedResult.open,false);
  assert.deepEqual(errors,[]);console.log('tool_views_ui OK');
}
main().catch(e=>{console.error(e);process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();if(server){try{await api('/api/shutdown',{});}catch{}for(let i=0;i<30&&server.exitCode===null;i++)await delay(100);if(server.exitCode===null)server.kill();await delay(200);}const r=path.resolve(data),tmp=path.resolve(os.tmpdir())+path.sep;if(r.startsWith(tmp)&&path.basename(r).startsWith('mw-tool-views-'))fs.rmSync(r,{recursive:true,force:true});});
