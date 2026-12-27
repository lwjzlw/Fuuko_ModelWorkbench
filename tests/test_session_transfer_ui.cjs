// Real isolated desktop and browser. Intercept only the inbox endpoints to
// exercise their UI without reading a real pairing or touching a real site.
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),path=require('path'),cp=require('child_process'),assert=require('assert'),os=require('os');
const root=path.resolve(__dirname,'..'),data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-xfer-ui-'));
const output=env.outputDir('session-transfer'),pause=ms=>new Promise(r=>setTimeout(r,ms));
let server,browser,session,base;
const errors=[],unexpected=[];
async function api(route,body){
  const response=await fetch(base+route,{method:body?'POST':'GET',
    headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:body&&JSON.stringify(body)});
  const result=await response.json();assert.equal(response.status,200,JSON.stringify(result));return result;
}
async function main(){
  fs.writeFileSync(path.join(data,'providers.json'),JSON.stringify({schema_version:1,providers:[{
    id:'fixture',label:'Fixture',protocol:'chat_completions',base_url:'https://synthetic.invalid',
    model:'fixture-model',auth:{mode:'none'},models:['fixture-model']}]}));
  fs.writeFileSync(path.join(data,'memory_settings.json'),JSON.stringify({version:1,auto_enabled:false,semantic_enabled:false}));
  server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--idle-seconds','0'],
    {windowsHide:true,env:{...process.env,MODELWORKBENCH_AGY_CLI:'0'},stdio:['ignore','ignore','pipe']});
  let stderr='';server.stderr.on('data',b=>stderr+=b);
  for(let i=0;i<100;i++){
    try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));break;}catch{}await pause(100);
  }
  assert(session,stderr);base='http://127.0.0.1:'+session.port;
  const directory=path.join(data,'project');fs.mkdirSync(directory);
  const project=(await api('/api/projects',{name:'设备测试',path:directory})).project;
  const target={project_id:project.id,provider:'fixture',model:'fixture-model'};
  const source=(await api('/api/chats',{...target,title:'当前对话'})).chat;
  const key='abcd'.repeat(16);
  const packet={version:1,origin:'mobile',id:key,title:'QQ 清理记录',settings:{provider:'手机来源',model:'手机模型',mode:'full'},
    items:[{role:'user',text:'查找共享目录中的缓存。',attachments:['f0']},
      {role:'tool',name:'qq_scan',args:'{"path":"cache"}',text:'{"ok":true,"count":7}',ok:true},
      {role:'assistant',text:'已找到 7 个候选文件，等待确认。'}],
    draft:{text:'先保留资料，暂不删除。',attachments:['f0']},
    files:[{id:'f0',name:'清单示例.txt',data:Buffer.from('example').toString('base64')}]};
  browser=await chromium.launch({channel:'msedge',headless:true});
  const page=await browser.newPage({viewport:{width:1280,height:900}});page.setDefaultTimeout(12000);
  page.on('pageerror',e=>errors.push(e.message));
  let receives=0,chat;
  await page.route('**/*',async route=>{
    const req=route.request(),u=new URL(req.url());
    if(u.origin!==base)return route.abort();
    if(['/api/send','/api/handoff/start','/api/run/input','/api/model/test'].includes(u.pathname)){
      unexpected.push(u.pathname);return route.abort();
    }
    if(u.pathname==='/api/session/inbox'){
      assert.deepEqual(req.postDataJSON(),{});
      return route.fulfill({json:{ok:true,items:[{id:key,created:1755500000,size:9923}]}});
    }
    if(u.pathname==='/api/session/receive'){
      assert.deepEqual(req.postDataJSON(),{...target,id:key});receives++;
      const result=await api('/api/session/import',{...target,package:packet});
      chat=result.chat;
      return route.fulfill({json:result});
    }
    return route.continue();
  });
  await page.goto(base+'/#token='+session.token+'&chat='+source.id);
  await page.waitForFunction(id=>state.chat?.id===id,source.id);
  const prompt=page.locator('#promptInput');
  await prompt.fill('原有聊天的草稿');
  const openInbox=async()=>{
    const row=page.locator('[data-chat-id="'+source.id+'"] .chat-menu:visible').first();
    await row.click();await page.locator('.chat-menu-popover').getByText('从自建站点导入手机会话').click();
    const dialog=page.locator('dialog.sidebar-picker[open]');await dialog.getByText(/点击领取/).waitFor();
    return dialog;
  };
  const dialog=await openInbox();
  assert((await dialog.innerText()).includes('fixture-model'));
  await page.screenshot({path:path.join(output,'inbox.png'),animations:'disabled'});
  page.once('dialog',d=>d.dismiss());await dialog.getByText(/点击领取/).click();
  assert.equal(receives,0);
  page.once('dialog',d=>d.accept());await dialog.getByText(/点击领取/).click();
  await page.waitForFunction(()=>state.chat?.title==='QQ 清理记录');
  assert.equal(await prompt.inputValue(),packet.draft.text);
  assert((await page.locator('#chatLinks').innerText()).includes('来自手机'));
  assert((await page.locator('#attachmentChips').innerText()).includes('清单示例.txt'));
  assert((await page.locator('#messageList').innerText()).includes('已找到 7 个候选文件'));
  await page.screenshot({path:path.join(output,'restored.png'),animations:'disabled'});
  await page.evaluate(()=>syncDrafts());
  const original=await api('/api/drafts');
  assert.equal(original.drafts.find(r=>r.chat_key===source.id)?.text,'原有聊天的草稿');
  assert.equal((await api('/api/chat?id='+chat.id)).chat.messages[1].tools[0].name,'qq_scan');
  await prompt.fill('本地编辑保留');
  const retry=await openInbox();
  page.once('dialog',d=>d.accept());await retry.getByText(/点击领取/).click();await retry.waitFor({state:'hidden'});
  await page.waitForFunction(()=>state.chat?.title==='QQ 清理记录');
  assert.equal(await prompt.inputValue(),'本地编辑保留');
  assert.equal(receives,2);
  // An online mobile import arrives in an already open project. Refresh the
  // sidebar without switching the current selection or overwriting its draft.
  const online={...packet,id:'efab'.repeat(16),title:'在线接续'};
  const fresh=(await api('/api/session/import',{...target,package:online})).chat;
  await page.evaluate(()=>refreshActiveRuns());
  const row=page.locator('[data-chat-id="'+fresh.id+'"] .chat-select:visible').first();
  await row.waitFor();
  assert.equal(await prompt.inputValue(),'本地编辑保留');
  await row.click();
  await page.waitForFunction(id=>state.chat?.id===id,fresh.id);
  assert.equal(await prompt.inputValue(),packet.draft.text);
  assert.deepEqual(errors,[]);assert.deepEqual(unexpected,[]);
  console.log('session transfer browser OK');
}
main().catch(e=>{console.error(e);process.exitCode=1;}).finally(async()=>{
  await browser?.close();
  if(server){
    try{await api('/api/shutdown',{});}catch{}
    for(let n=0;n<30&&server.exitCode===null;n++)await pause(100);
    if(server.exitCode===null)server.kill();
  }
  const resolved=path.resolve(data);
  if(path.dirname(resolved)===path.resolve(os.tmpdir())&&path.basename(resolved).startsWith('mw-xfer-ui-'))
    fs.rmSync(resolved,{recursive:true,force:true,maxRetries:5});
});
