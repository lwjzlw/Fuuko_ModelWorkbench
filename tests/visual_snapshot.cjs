// Visual regression snapshots for CSS refactors: the same seeded data, fixed states, animations off.
// Usage: node tests/visual_snapshot.cjs DATA_DIR OUT_DIR   (DATA_DIR from ui_stability_seed.py, its printed ids in DATA_DIR.seed.json; not modified)
// Compare two OUT_DIRs with: python tests/visual_compare.py BEFORE AFTER
const env=require('./browser_env.cjs'),{chromium}=env.loadPlaywright();
const fs=require('fs'),os=require('os'),path=require('path'),cp=require('child_process');
const root=path.resolve(__dirname,'..'),[source,out]=process.argv.slice(2);
const delay=ms=>new Promise(r=>setTimeout(r,ms));
async function main(){
  if(!source||!out)throw new Error('usage: visual_snapshot.cjs DATA_DIR OUT_DIR');
  const data=fs.mkdtempSync(path.join(os.tmpdir(),'mw-visual-'));fs.cpSync(source,data,{recursive:true});
  for(const f of ['session.json','ui_layout.json'])fs.rmSync(path.join(data,f),{force:true});
  fs.mkdirSync(out,{recursive:true});
  const server=cp.spawn(env.pythonExe(),['-B',path.join(root,'server.py'),'--data-dir',data,'--idle-seconds','0'],{windowsHide:true,stdio:'ignore'});
  let session;for(let i=0;i<100&&!session;i++){try{session=JSON.parse(fs.readFileSync(path.join(data,'session.json'),'utf8'));}catch{await delay(100);}}
  const seed=JSON.parse(fs.readFileSync(source.replace(/[\/]+$/,'')+'.seed.json','utf8'));
  const browser=await chromium.launch({channel:'msedge',headless:true});
  const shot=async(page,name)=>{await page.evaluate(()=>document.activeElement?.blur?.());await delay(250);await page.screenshot({path:path.join(out,name+'.png'),animations:'disabled',caret:'hide'});};
  try{
    for(const [w,h] of [[1440,900],[1024,768],[390,844]]){
      const page=await browser.newPage({viewport:{width:w,height:h},bypassCSP:true});
      await page.goto('http://127.0.0.1:'+session.port+'/#token='+session.token+'&chat='+seed.long_chat);
      await page.waitForFunction(id=>state.chat?.id===id&&document.querySelectorAll('#messageList .message').length>10,seed.long_chat);
      await page.addStyleTag({content:'*{transition:none!important;animation:none!important}'});
      await page.evaluate(()=>{const a=document.getElementById('messagesScroll');a.scrollTop=0;});await shot(page,w+'-top');
      await page.evaluate(()=>{const m=document.querySelectorAll('#messageList .message.assistant')[3];const t=m.querySelector('.tool-details');t.open=true;const e=m.querySelector('.tool-entry');e.open=true;m.scrollIntoView({block:'start'});});await delay(300);await shot(page,w+'-tools');
      await page.evaluate(()=>{const a=document.getElementById('messagesScroll');a.scrollTop=a.scrollHeight;});await shot(page,w+'-bottom');
      if(w>760){await page.locator('#sidebarViewRecent').click();await page.waitForFunction(()=>!recentView.loading);await shot(page,w+'-recent');await page.locator('#sidebarViewProjects').click();
        await env.menuClick(page,'#openMemories');await delay(300);await shot(page,w+'-memory');await page.locator('#closeMemories').click();
        await page.locator('.topbar .mw-menu-trigger').click();await shot(page,w+'-menu');await page.keyboard.press('Escape');await page.mouse.click(5,h-5);}
      else{await page.locator('#toggleSidebar').click();await delay(300);await shot(page,w+'-sidebar');}
      await page.close();
    }
  }finally{await browser.close();try{await fetch('http://127.0.0.1:'+session.port+'/api/shutdown',{method:'POST',headers:{'X-Workbench-Token':session.token,'Content-Type':'application/json'},body:'{}'});}catch{}
    for(let i=0;i<30&&server.exitCode===null;i++)await delay(100);if(server.exitCode===null)server.kill();await delay(200);fs.rmSync(data,{recursive:true,force:true});}
  console.log('visual_snapshot OK: '+out);
}
main().catch(e=>{console.error(e);process.exitCode=1;});
