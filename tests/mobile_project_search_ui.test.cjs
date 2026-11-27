// Phone project search is filtered before pagination; matches outside the first global page stay reachable.
// Only a local synthetic API and static assets are used: no stored accounts, production data or model calls.
const fs=require('fs'),path=require('path'),http=require('http'),assert=require('assert');
const {chromium}=require('./browser_env.cjs').loadPlaywright();
const web=path.resolve(__dirname,'..','mobile_remote','web'),token='synthetic-project-search';
const errors=[],requests=[];let browser;
const rows=[...Array.from({length:40},(_,i)=>({id:'other-'+i,project_id:'other',title:'needle other '+i})),
  ...Array.from({length:45},(_,i)=>({id:'wanted-'+i,project_id:'wanted',title:'needle wanted '+i}))]
  .map(row=>({...row,provider:'fixture',model:'fixture-model',updated_at:'2026-11-27T00:00:00+00:00'}));
const boot={version:'fixture',projects:[{id:'wanted',name:'Selected project',kind:'regular'},{id:'other',name:'Other project',kind:'regular'}],
  providers:[{id:'fixture',label:'Fixture',configured:true,kind:'api',models:[{id:'fixture-model'}]}],default_provider:'fixture',default_model:'fixture-model'};
const send=(res,value,status=200)=>{res.writeHead(status,{'Content-Type':'application/json','Cache-Control':'no-store'});res.end(JSON.stringify(value));};
const server=http.createServer((req,res)=>{try{
  const url=new URL(req.url,'http://fixture'),route=url.pathname.replace(/^\/mw\//,'');
  if(!url.pathname.startsWith('/mw/'))return send(res,{},404);
  if(!route.startsWith('api/')){const name=route||'index.html',file=path.join(web,name);if(name.includes('..')||!fs.existsSync(file))return send(res,{},404);
    const types={html:'text/html',js:'text/javascript',css:'text/css',svg:'image/svg+xml',webmanifest:'application/manifest+json'};
    res.writeHead(200,{'Content-Type':types[name.split('.').pop()]||'application/octet-stream','Cache-Control':'no-store'});return res.end(fs.readFileSync(file));}
  if(req.headers.authorization!=='Bearer '+token)return send(res,{},401);
  if(route==='api/bootstrap')return send(res,boot);
  if(route==='api/runs/active')return send(res,{runs:[]});
  if(route==='api/models')return send(res,{models:[{id:'fixture-model'}]});
  if(route==='api/effort')return send(res,{mode:'none',options:[]});
  if(route==='api/chats'||route==='api/chats/recent'){
    const project=url.searchParams.get('project_id'),query=url.searchParams.get('q')||'';
    let matches=rows.filter(row=>(!project||row.project_id===project)&&row.title.includes(query));
    if(route==='api/chats')return send(res,{chats:matches});
    const offset=Number(url.searchParams.get('offset')||0),limit=Number(url.searchParams.get('limit')||10);
    requests.push({project,query,offset,limit});
    return send(res,{chats:matches.slice(offset,offset+limit),next_offset:offset+limit<matches.length?offset+limit:null});
  }
  return send(res,{},404);
}catch(error){errors.push(error.message);send(res,{error:error.message},500);}});
(async()=>{
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  browser=await chromium.launch({channel:'msedge',headless:true});
  const page=await browser.newPage({viewport:{width:390,height:844}});page.setDefaultTimeout(10000);page.on('pageerror',error=>errors.push(error.message));
  await page.goto('http://127.0.0.1:'+server.address().port+'/mw/#token='+token);
  await page.locator('[data-chat-id="other-0"]').waitFor();
  await page.locator('#projectFilter').selectOption('wanted');await page.locator('[data-chat-id="wanted-44"]').waitFor();
  const searched=page.waitForResponse(response=>response.url().includes('/api/chats/recent?')&&response.url().includes('q=needle'));
  await page.locator('#search').fill('needle');await searched;await page.waitForTimeout(100);
  const first=requests.filter(request=>request.query==='needle');
  assert.equal(first[0]?.project,'wanted','the server filters this project before slicing the first page');
  assert.equal(await page.locator('#chatList [data-chat-id]').count(),40,'first page contains forty matches from this project');
  assert.equal(await page.locator('[data-chat-id^="other-"]').count(),0);
  assert(await page.locator('#moreChats').isVisible(),'project search offers the next page');
  await page.locator('#moreChats').click();await page.locator('[data-chat-id="wanted-44"]').waitFor();
  assert.equal(await page.locator('#chatList [data-chat-id]').count(),45,'the next page includes older matches');
  assert(await page.locator('#moreChats').isHidden(),'no more button after the final page');
  assert(requests.filter(request=>request.query==='needle').every(request=>request.project==='wanted'&&request.limit<=100));
  assert.deepEqual(errors,[]);console.log('mobile_project_search_ui OK');
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(async()=>{if(browser)await browser.close();await new Promise(resolve=>server.close(resolve));});
