// Edge, isolated origin and synthetic data only. No MW or Codex processes are launched.
const {chromium} = require('./browser_env.cjs').loadPlaywright();
const assert = require('node:assert/strict'), path = require('node:path'), fs = require('node:fs');
const root = path.resolve(__dirname, '../static'), origin = 'http://127.0.0.1:38711';
const project = {id:'work', name:'工作台', path:'D:/mock'};
const provider = {id:'mock', label:'离线测试', protocol:'responses', configured:true, model:'mock', models:['mock']};
const native = (key, title) => ({
  id:'codex:' + key.repeat(8) + '-1111-2222-3333-444444444444', title, project_id:project.id,
  project_name:project.name, provider:'codex_desktop', model:'测试模型', native_codex:true, updated_at:'2026-12-15T04:24:00Z'
});
const one = native('a','会话一：整理文档'), two = native('b','会话二：检查方案');
const earlier = {id:'old',role:'assistant',content:'较早的回复'};
const history = [
  {id:'1',role:'user',content:'检查一下目前的进展'},
  {id:'2',role:'assistant',phase:'commentary',content:'正在整理记录。'},
  {id:'3',role:'assistant',phase:'final_answer',content:'已经检查过 **文档**，详见 [文件](D:/mock/a.md)。\n<img src="/should-not-fetch" onerror="throw 1">'},
  {id:'4',role:'user',status:'queued',content:'等会再检查一次'}
];
const errors = [], writes = [], queries = [], opened = [];
let enabled = false, failNextSend = false, failRead = false, holdRead, holdSend, delivered;
async function respond(route) {
  const req = route.request(), url = new URL(req.url()), pathname = url.pathname;
  const reply = (json,status=200) => route.fulfill({status,json});
  if (url.origin !== origin) { errors.push('Off-origin request'); return route.abort(); }
  if (!pathname.startsWith('/api/')) {
    if (pathname === '/layout.css') return route.fulfill({contentType:'text/css',body:''});
    if (pathname === '/should-not-fetch') errors.push('unsafe markup');
    const file = path.resolve(root, pathname === '/' ? 'index.html' : pathname.slice(1));
    if (!file.startsWith(root+path.sep) || !fs.existsSync(file)) return route.fulfill({status:404,body:''});
    return route.fulfill({path:file});
  }
  if (pathname.startsWith('/api/codex/')) {
    if (req.headers()['x-workbench-token'] !== 'mock-credential') errors.push('auth');
    queries.push(url);
  }
  if (/^\/api\/(send|open|cli\/import|run\/input|chats)$/.test(pathname) && req.method()==='POST') errors.push(pathname);
  if (pathname === '/api/bootstrap') return reply({projects:[project],providers:[provider],default_provider:'mock',default_model:'mock',codex_desktop:enabled});
  if (pathname === '/api/codex/threads') {
    if (url.searchParams.get('q') === '列表失败') return reply({error:'列表不可用'},503);
    const chats = +url.searchParams.get('offset') ? [two] : [one,two];
    const inProject = url.searchParams.get('project_id');
    return reply({chats:inProject ? [two] : chats, next_offset:chats.length===2 && !inProject ? 2 : null});
  }
  if (pathname === '/api/codex/thread') {
    const id = url.searchParams.get('id'), full = Number(url.searchParams.get('limit'))>12;
    if (id === one.id && holdRead) await holdRead;
    if (failRead) return reply({error:'离线'},502);
    if (id === two.id) return reply({chat:{...two,messages:[{...earlier,content:'第二条会话'},...(delivered?[delivered]:[])]}});
    return reply({chat:{...one,messages:full ? [earlier,...history] : history,has_more:!full,queue_count:1,can_open:true}});
  }
  if (pathname === '/api/codex/open') {
    opened.push(req.postDataJSON());
    return reply({opened:true});
  }
  if (pathname === '/api/codex/queue') {
    const body = req.postDataJSON();
    writes.push(body);
    if (holdSend) await holdSend;
    if (failNextSend) { failNextSend = false; return route.abort(); }
    const client_id = 'native-' + body.request_id;
    delivered = {id:'delivery',role:'user',client_id,status:'complete',content:body.text};
    return reply({queued:true,client_id});
  }
  return reply({ok:true,chats:[],items:[],runs:[],next_offset:null});
}

async function main() {
  const browser = await chromium.launch({headless:true, executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});
  try {
    const page = await browser.newPage({viewport:{width:1280,height:860}});
    page.setDefaultTimeout(5000);
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', respond);
    await page.goto(origin+'/#token=mock-credential');
    await page.waitForFunction(()=>state.connected);
    const find = id => page.locator('#'+id);
    assert(await find('openCodexDesktop').isHidden());
    enabled = true;
    await page.reload();
    await find('openCodexDesktop').waitFor();
    assert.equal(queries.length,0);
    await find('promptInput').fill('MW 输入不变');
    const open = async () => {
      await find('openCodexDesktop').click();
      await page.waitForSelector('#cdList .cd-row');
    };
    const choose = row => page.locator('#cdList .cd-row').filter({hasText:row.title}).click();
    await open();
    await find('cdNext').click();
    await find('cdNext').waitFor({state:'hidden'});
    assert.equal(await page.locator('#cdList .cd-row').count(), 2, 'deduplicate paged IDs');
    await find('cdProject').selectOption('work');
    await page.waitForFunction(()=>document.querySelectorAll('.cd-row').length===1);
    assert(queries.some(url=>url.searchParams.get('project_id')==='work'));
    await find('cdProject').selectOption('');
    await find('cdSearch').fill('列表失败');
    await page.waitForFunction(()=>$('cdListStatus').textContent.includes('列表不可用'));
    await find('cdSearch').fill('');
    let release;
    holdRead = new Promise(resolve=>{release=resolve;});
    await choose(one);
    await choose(two);
    await page.waitForFunction(()=>$('cdMessages').textContent.includes('第二条会话'));
    release(); holdRead = null;
    assert(await find('cdOpen').isHidden());
    await find('cdText').fill('会话二草稿');
    assert.equal(await find('cdTitle').textContent(), two.title);
    await choose(one);
    await find('cdOlder').waitFor();
    assert.match(await find('cdMessages').textContent(),/进度/);
    assert.match(await find('cdMessages').textContent(),/已排队/);
    assert.equal(await page.locator('#cdMessages .file-reference,#cdMessages img').count(),0);
    assert.equal(await page.locator('#cdMessages strong').textContent(),'文档');
    await find('cdOlder').click();
    await page.waitForFunction(()=>$('cdMessages').textContent.includes('较早的回复'));
    assert(await find('cdOlder').isHidden());
    await find('cdOpen').click();
    await page.waitForFunction(()=>!$('cdOpen').disabled);
    assert.deepEqual(opened,[{chat_id:one.id}]);
    assert.equal(writes.length,0,'opening a thread never submits a message');
    await find('cdText').fill('会话一草稿');
    if (process.env.MW_CODEX_TEST_SCREEN) console.log('SHOT '+(await page.screenshot()).toString('base64'));
    await choose(two);
    await page.waitForFunction(()=>!$('cdText').disabled);
    assert.equal(await find('cdText').inputValue(),'会话二草稿');
    failRead = true;
    await find('cdRefresh').click();
    await find('cdReadError').waitFor();
    assert(await find('cdQueue').isDisabled());
    failRead = false;
    await find('cdRefresh').click();
    await find('cdReadError').waitFor({state:'hidden'});
    failNextSend = true;
    await find('cdText').press('Enter');
    await find('cdRelease').waitFor();
    assert.equal(writes.length, 1);
    assert.equal(writes[0].chat_id,two.id);
    assert.equal(writes[0].text,'会话二草稿');
    assert.match(writes[0].request_id,/^[a-f0-9]{32}$/);
    await page.locator('[data-close-dialog="codexDesktopDialog"]').click();
    assert.equal(await find('promptInput').inputValue(),'MW 输入不变');
    await page.reload();
    await open();
    await choose(two);
    await find('cdRelease').waitFor();
    await page.waitForFunction(()=>!$('cdQueue').disabled);
    assert(await find('cdText').evaluate(n=>n.readOnly));
    assert.equal(await find('cdQueue').textContent(),'核对结果');
    assert.equal(writes.length,1,'never auto-send on reconnect');
    holdSend = new Promise(resolve=>{release=resolve;});
    await find('cdQueue').click();
    await page.evaluate(()=>$('cdComposer').requestSubmit());
    assert(await find('cdQueue').isDisabled());
    await choose(one);
    assert.equal(await find('cdText').inputValue(),'会话一草稿');
    release(); holdSend = null;
    await page.waitForFunction(()=>!$('cdText').disabled);
    await page.setViewportSize({width:390,height:720});
    assert(await find('cdBack').isVisible());
    assert(await find('codexDesktopDialog').evaluate(n=>n.scrollWidth<=n.clientWidth));
    if (process.env.MW_CODEX_TEST_SCREEN) console.log('SHOT '+(await page.screenshot()).toString('base64'));
    await find('cdBack').click();
    await choose(two);
    await page.waitForFunction(()=>$('cdText').value==='' && !$('cdText').disabled);
    assert.equal(writes.length,2);
    assert.deepEqual(writes[1],{...writes[0],check_only:true},'check receipt without resubmitting');
    await page.waitForFunction(()=>$('cdReceipt').textContent.includes('已进入原会话'));
    await find('cdText').fill('新消息');
    await find('cdText').press('Shift+Enter');
    await find('cdText').press('Enter');
    await page.waitForFunction(()=>$('cdText').value==='' && $('cdReceipt').textContent.includes('已进入原会话'));
    assert.equal(writes.length,3);
    assert.notEqual(writes[2].request_id,writes[0].request_id);
    assert.equal(writes[2].text,'新消息\n');
    assert(!writes[2].check_only);
    assert.deepEqual(errors,[]);
    console.log('codex_desktop_ui OK: bootstrap, filter, history, drafts, open, no MW send, stale guards, check-only, narrow view');
  } finally { await browser.close(); }
}
main().catch(error=>{console.error(error);process.exitCode=1;});
