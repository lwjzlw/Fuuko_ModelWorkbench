// Real HTTP and browser, isolated server data, no live providers or external resources.
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const {once} = require('node:events');
const {setTimeout: delay} = require('node:timers/promises');
const env = require('./browser_env.cjs');
const {chromium} = env.loadPlaywright();
const output = env.outputDir('themes-ui');
const receipt = {checks: [], pageErrors: [], externalRequests: [], screenshots: []};
let browser, child, page, stage = 'start';

async function fixture() {
  child = spawn(env.pythonExe(), ['-B', path.join(__dirname, 'test_team_runtime_integration.py'), '--serve-ui'], {
    windowsHide: true, env: {...process.env, PYTHONIOENCODING: 'utf-8', MW_TEAM_RUNTIME_FIXTURE: ''},
  });
  let stdout = '', stderr = '';
  child.stdout.on('data', b => stdout += b);
  child.stderr.on('data', b => stderr += b);
  for (let n = 0; n < 300; n++) {
    const line = stdout.split(/\r?\n/).find(s => s.startsWith('{') && s.endsWith('}') && s.includes('chat_id'));
    if (line) return JSON.parse(line);
    if (child.exitCode !== null) break;
    await delay(50);
  }
  throw Error(stderr || 'Isolated MW server did not start.');
}

async function check(name, run) {
  stage = name;
  await run();
  receipt.checks.push(name);
}

async function test() {
  const session = await fixture();
  const origin = 'http://127.0.0.1:' + session.port;
  browser = await chromium.launch({channel: 'msedge', headless: true});
  receipt.browser = browser.version();
  const desktop = {width: 1360, height: 940};
  page = await browser.newPage({viewport: desktop, acceptDownloads: true});
  page.setDefaultTimeout(7000);
  page.on('pageerror', e => receipt.pageErrors.push(e.message));
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.origin === origin || url.protocol === 'data:') return route.continue();
    receipt.externalRequests.push(url.hostname);
    return route.abort();
  });
  const shot = async name => {
    await page.screenshot({path: path.join(output, name + '.png'), animations: 'disabled'});
    receipt.screenshots.push(name + '.png');
  };
  const pref = () => page.evaluate(async () => (await api('/api/theme')).preference);
  const catalog = () => page.evaluate(async () => (await api('/api/theme/catalog')).items);
  const variable = name => page.evaluate(n => document.documentElement.style.getPropertyValue('--' + n), name);
  const painted = bg => page.waitForFunction(color =>
    document.documentElement.style.getPropertyValue('--bg') === color, bg);
  const ready = () => page.waitForFunction(id => state.chat?.id === id && !!confirmedTheme, session.chat_id);
  const finished = () => page.waitForFunction(() => !document.querySelector('#themeDialog').inert);
  const click = selector => page.locator(selector).click();
  const palette = async () => {
    await click('#configure');
    await page.locator('#settingsDialog').getByRole('button', {name: /界面配色/}).click();
    await page.locator('#paletteDialog[open]').waitFor();
  };
  const library = async () => {
    await click('#themeOpen');
    await page.locator('#themeDialog[open] #themeCatalog button').first().waitFor();
    await finished();
  };
  const apply = async () => {
    await click('#themeApply');
    await page.waitForFunction(() => !document.querySelector('#paletteDialog[open], #themeDialog[open]'));
  };
  const paste = async text => {
    if (!await page.isVisible('#themeClipboard')) await click('#themePaste');
    await page.fill('#themeText', text);
    await click('#themeParse');
    await finished();
  };
  const upload = async (button, name, mimeType, buffer) => {
    const picker = page.waitForEvent('filechooser');
    await click(button);
    await (await picker).setFiles({name, mimeType, buffer});
    await finished();
  };
  const fits = async selector => {
    const metrics = await page.locator(selector).evaluate(e => {
      const {left, right, top, bottom} = e.getBoundingClientRect();
      return {overflow: e.scrollWidth - e.clientWidth, left, top, right: right - innerWidth, bottom: bottom - innerHeight};
    });
    assert(metrics.overflow <= 1 && metrics.left >= -1 && metrics.top >= -1 && metrics.right <= 1 && metrics.bottom <= 1,
      selector + ' does not fit ' + JSON.stringify(metrics));
  };
  await page.goto(origin + '/#token=' + session.token + '&chat=' + session.chat_id);
  await ready();
  const original = await pref(), initial = await catalog();
  const tokens = {'--dsw-alias-bg-base': {light: '#fff9ec', dark: '#161629'},
    '--dsw-alias-label-primary': {light: '#382e2c', dark: '#faf0ff'},
    '--dsw-alias-brand-primary': {light: '#924130', dark: '#c2a6fc'},
    '--dsw-specific-sidebar-fill': {light: '#f6ecde', dark: '#101020'}};
  const paired = JSON.stringify({id: 'violet', label: '紫藤', tokens});
  let saved, exported;
  await check('Preview and cancel a DSH pair without persisting it', async () => {
    await palette();
    await library();
    assert.equal(await page.locator('#themeCatalog button').count(), initial.length);
    await paste(paired);
    assert.equal(await page.locator('#themeVariants option').count(), 2);
    await painted('#fff9ec');
    await page.selectOption('#themeVariants', '1');
    await painted('#161629');
    assert.equal(await variable('sidebar'), '#101020');
    await fits('#themeDialog');
    await shot('preview-dsh');
    assert.deepEqual(await pref(), original);
    assert.deepEqual(await catalog(), initial);
    await page.keyboard.press('Escape');
    await painted(original.background);
    assert.equal(await variable('sidebar'), '');
    assert.deepEqual(await pref(), original);
  });
  await check('Shared palette formats are routed to their respective importers', async () => {
    await library();
    const samples = [
      [/DSH CSS/, 'body { --dsw-alias-bg-base:#edf4fb; --dsw-alias-brand-primary:#315e99 }', '#315e99'],
      [/DSH TUI/, JSON.stringify({base:'dark', colors:{promptBorder:'#456', accent:'#6ab'}}), '#66aabb'],
      [/Antigravity CLI/, JSON.stringify({base:'dark', colors:{fg:'#ddd', accent:'#7bc'}}), '#77bbcc'],
      [/Codex/, 'codex-theme-v1:' + JSON.stringify({theme:{ink:'#242', surface:'#efe', accent:'#163'}}), '#116633'],
      [/Claude/, JSON.stringify({name:'Clay', base:'light', overrides:{claude:'#641', text:'#421'}}), '#664411'],
    ];
    for (const [source, text, color] of samples) {
      await paste(text);
      assert.equal(await page.textContent('#themeFeedback'), '');
      assert.match(await page.textContent('#themeSource'), source);
      assert.equal(await variable('accent'), color);
    }
    assert.deepEqual(await pref(), original);
    assert.deepEqual(await catalog(), initial);
  });
  await check('Low-contrast draft and invalid JSON or CSS', async () => {
    await paste(JSON.stringify({label: '浅色', mode: 'light',
      seeds: {background: '#ffffff', foreground: '#ffffff', primary: '#ffffff'}}));
    await painted('#ffffff');
    receipt.contrast = await page.evaluate(() => {
      const ctx = document.createElement('canvas').getContext('2d', {willReadFrequently: true});
      function luminance() {
        const [r, g, b] = Array.from(ctx.getImageData(0, 0, 1, 1).data,
          x => x <= 10 ? x / 3294.6 : ((x / 255 + .055) / 1.055) ** 2.4);
        return .05 + .2126*r + .7152*g + .0722*b;
      }
      function paint(color) {
        ctx.fillStyle = color;
        ctx.fillRect(0, 0, 1, 1);
        return luminance();
      }
      return Object.fromEntries(['themeDialog', 'themeTitle', 'themeBack', 'themeImport', 'themeApply'].map(id => {
        const style = getComputedStyle(document.getElementById(id));
        paint(getComputedStyle(document.getElementById('themeDialog')).backgroundColor);
        const bg = paint(style.backgroundColor), fg = paint(style.color);
        return [id, Math.round(100 * Math.max(fg / bg, bg / fg)) / 100];
      }));
    });
    for (const [id, ratio] of Object.entries(receipt.contrast)) assert(ratio >= 4.5, id + ' contrast ' + ratio);
    await click('#themeCatalog [data-id="night"]');
    const name = await page.inputValue('#themeName');
    for (const text of ['{"tokens":', 'body{--dsw-alias-bg-base:url(https://example.invalid/never)}']) {
      await paste(text);
      assert((await page.textContent('#themeFeedback')).trim());
      assert.equal(await page.inputValue('#themeName'), name);
      assert.equal(await variable('bg'), '#151b2b');
    }
    await click('#themeBack');
    await painted(original.background);
  });
  await check('A rejected save keeps the draft available, cancel restores the last confirmed theme', async () => {
    await library();
    await click('#themeCatalog [data-id="night"]');
    const reject = r => r.request().method() === 'POST'
      ? r.fulfill({status: 400, json: {error: '模拟写入失败'}}) : r.fallback();
    await page.route(origin + '/api/theme', reject);
    try {
      await click('#themeApply');
      await finished();
      assert.match(await page.textContent('#themeFeedback'), /模拟写入失败/);
      assert(await page.isVisible('#themeDialog'));
      assert.equal(await variable('bg'), '#151b2b');
      await click('#themeCancel');
      await painted(original.background);
    } finally {
      await page.unroute(origin + '/api/theme', reject);
    }
    assert.deepEqual(await pref(), original);
  });
  await check('Import an agy file, customize its palette, attach a local wallpaper and export', async () => {
    await library();
    const json = JSON.stringify({id: 'moon', label: '月影', mode: 'dark',
      seeds: {background: '#142336', foreground: '#e9f0fa', primary: '#77c7cf', sidebar: '#101d2d'},
      wallpapers: {chat: {src: 'wall/night.png', opacity: 0.15}}});
    await upload('#themeImport', 'moon.json', 'application/json', Buffer.from(json));
    await painted('#142336');
    assert.match(await page.textContent('#themeSource'), /Antigravity/);
    assert.match(await page.textContent('#themeHint'), /night\.png/);
    assert.equal(await variable('theme-image'), '');
    await page.fill('#themeName', '月影 · 海风');
    await click('#themeEdit > summary');
    await page.locator('#themeFields input[aria-label="强调色"]').fill('#add7ef');
    assert.equal(await variable('accent'), '#add7ef');
    const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="240" height="180">' +
      '<circle cx="172" cy="40" r="22" fill="#a3d9ff"/><path fill="#3378ae" d="M0 160L92 68L170 150L225 97L240 134V180H0Z"/></svg>';
    await upload('#themeImage', 'sky.svg', 'image/svg+xml', Buffer.from(svg));
    await page.locator('#themeOpacity').fill('19');
    assert.equal(await variable('theme-opacity'), '0.19');
    const download = page.waitForEvent('download');
    await click('#themeExport');
    const file = await download;
    exported = fs.readFileSync(await file.path());
    const doc = JSON.parse(exported);
    assert.equal(doc.format, 'mw-theme-v1');
    assert.equal(doc.colors.accent, '#add7ef');
    assert.match(doc.wallpaper, /^data:image\/webp;base64,/);
    assert.equal(doc.opacity, 0.19);
    assert.equal(doc.id, undefined);
    await shot('edit');
    await apply();
    saved = (await pref()).profile;
    assert.equal(saved.name, '月影 · 海风');
    assert.equal(saved.wallpaper, doc.wallpaper);
    assert.equal((await catalog()).length, initial.length + 1);
  });
  await check('Reload and verify rendered Markdown, user message, wallpaper and sidebar', async () => {
    await page.reload();
    await ready();
    await painted('#142336');
    assert.match(await variable('theme-image'), /data:image\/webp/);
    // Exercise the normal renderer with synthetic content in memory only.
    await page.evaluate(() => {
      const sample = {provider: 'team_a', model: 'fixture-model', status: 'complete', created_at: new Date().toISOString()};
      const fence = String.fromCharCode(96).repeat(3);
      state.chat.messages = [
        {...sample, id: 'q', role: 'user', content: '怎么用 Python 算出前三个正整数的平方？'},
        {...sample, id: 'a', role: 'assistant', content: [
          '从 1 开始，用列表推导式就能得到 **1、4、9**。', '',
          fence + 'python', 'squares = [n ** 2 for n in range(1, 4)]', 'print(squares)', fence, '',
          '右边界 4 不参与计算。详见 [Python 文档](https://docs.python.org/3/library/stdtypes.html#range)。'
        ].join('\n')},
      ];
      updateView();
    });
    const rendered = await page.evaluate(() => {
      const root = document.documentElement;
      const role = name => {
        const hex = root.style.getPropertyValue('--' + name);
        return 'rgb(' + [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16)).join(', ') + ')';
      };
      const targets = [
        ['.sidebar', 'backgroundColor', 'sidebar'],
        ['.message.user .message-content', 'backgroundColor', 'theme-user'],
        ['.message.user .message-content', 'color', 'theme-user-ink'],
        ['.message.assistant .code-block pre', 'backgroundColor', 'code-bg'],
        ['.message.assistant .code-block pre', 'color', 'code-ink'],
        ['.message.assistant .message-content a', 'color', 'theme-link'],
      ];
      return targets.map(([selector, key, variable]) => {
        const node = document.querySelector(selector);
        return {selector, key, actual: node && getComputedStyle(node)[key], expected: role(variable)};
      });
    });
    await shot('applied');
    for (const {selector, key, actual, expected} of rendered) assert.equal(actual, expected, selector + ' ' + key);
  });
  await check('Invert, change reading preferences and reload again', async () => {
    await palette();
    await click('[data-reading-size="large"]');
    await click('[data-reading-font="serif"]');
    await click('#paletteInvert');
    await page.evaluate(() => themeWrites);
    const value = await pref();
    assert.equal(value.profile.id, saved.id);
    assert.equal(value.invert, true);
    assert.equal(value.read_size, 'large');
    assert.equal(value.read_font, 'serif');
    await page.reload();
    await ready();
    await painted('#ebdcc9');
    assert.equal(await variable('accent'), '#522810');
    assert.equal(await page.locator('html').getAttribute('data-read-size'), 'large');
    assert.equal(await page.locator('html').getAttribute('data-read-font'), 'serif');
  });
  await check('Switch to a built-in theme and re-import the saved export without duplication', async () => {
    await palette();
    await library();
    await click('#themeCatalog [data-id="paper"]');
    await apply();
    assert.equal((await pref()).profile.id, 'paper');
    assert.equal((await pref()).invert, false);
    assert.equal(await variable('theme-image'), '');
    await palette();
    await library();
    await upload('#themeImport', 'result.mw-theme.json', 'application/json', exported);
    await painted('#142336');
    await apply();
    assert.deepEqual((await pref()).profile, saved);
    assert.equal((await catalog()).length, initial.length + 1);
  });
  await check('Narrow palette and editor fit, cancel restores wallpaper', async () => {
    await page.setViewportSize({width: 375, height: 740});
    await click('#toggleSidebar');
    await palette();
    await fits('#paletteDialog');
    await library();
    await fits('#themeDialog');
    await shot('narrow');
    await click('#themeEdit > summary');
    await fits('#themeDialog');
    await click('#themeClearImage');
    assert.equal(await variable('theme-image'), '');
    await click('#themeBack');
    await page.waitForFunction(() => document.documentElement.style.getPropertyValue('--theme-image'));
    assert.equal((await pref()).profile.id, saved.id);
    await page.setViewportSize(desktop);
  });
  await check('Restore defaults, preserve reading settings, remove an inactive copy', async () => {
    await click('#paletteColors > summary');
    await click('#paletteReset');
    await page.evaluate(() => themeWrites);
    assert.deepEqual(await pref(), {...original, read_size: 'large', read_font: 'serif'});
    assert.equal(await variable('theme-image'), '');
    assert.equal(await variable('sidebar'), '');
    await library();
    await click('#themeCatalog [data-id="' + saved.id + '"]');
    await painted('#142336');
    page.once('dialog', d => d.accept());
    await click('#themeRemove');
    await finished();
    assert.deepEqual(await catalog(), initial);
    await click('#themeCancel');
    await painted(original.background);
    assert.equal(await page.locator('html').getAttribute('data-profile'), null);
  });
  await check('Light and night alerts stay clear of messages and composer actions remain legible', async () => {
    if(await page.isVisible('#paletteDialog'))await page.keyboard.press('Escape');
    receipt.composer = {};
    for(const name of ['light','night']){
      if(name==='night'){
        await palette();await library();
        await click('#themeCatalog [data-id="night"]');await painted('#151b2b');await apply();
      }
      await page.setViewportSize({width:900,height:760});
      await page.evaluate(()=>{
        const sample={provider:'team_a',model:'fixture-model',status:'complete',created_at:new Date().toISOString()};
        state.chat.messages=[{...sample,id:'q2',role:'user',content:'请核对这条消息是否完整可见。'}];
        state.chat.title='核对当前会话的输入与提醒是否完整可见';
        updateView();
        document.querySelector('#errorText').textContent='连接已中断，请检查网络。';
        document.querySelector('#errorBanner').hidden=false;
      });
      const read=()=>page.evaluate(()=>{
        const $=s=>document.querySelector(s),rect=s=>$(s).getBoundingClientRect();
        const ctx=document.createElement('canvas').getContext('2d',{willReadFrequently:true});
        const brightness=color=>{
          ctx.fillStyle=color;ctx.fillRect(0,0,1,1);
          const [r,g,b]=Array.from(ctx.getImageData(0,0,1,1).data,v=>v<=10?v/3294.6:((v/255+.055)/1.055)**2.4);
          return .05+.2126*r+.7152*g+.0722*b;
        };
        const ratio=s=>{
          const style=getComputedStyle($(s)),a=brightness(style.backgroundColor),b=brightness(style.color);
          return +(Math.max(a/b,b/a)).toFixed(2);
        };
        return {send:ratio('#sendMessage'),brand:ratio('#brandMark'),newChat:ratio('#newChat'),alert:ratio('#errorBanner'),
          titleWidth:rect('.conversation-bar').width,clearance:rect('.message.user').top-rect('#errorBanner').bottom,
          overflow:$('.topbar').scrollWidth-$('.topbar').clientWidth};
      });
      await page.locator('#sendMessage:disabled').waitFor();
      const before=await read();
      await page.fill('#promptInput','准备发送的草稿');
      await page.locator('#sendMessage:enabled').waitFor();
      const after=await read();
      receipt.composer[name]={...after,disabledSend:before.send};
      assert(before.send>=3.5&&after.send>=4.5&&after.alert>=4.5&&after.newChat>=4.5&&after.brand>=4.5,JSON.stringify(receipt.composer[name]));
      assert(after.clearance>=0&&after.overflow<=1);
      await shot('alert-'+name);
      await page.evaluate(()=>document.querySelector('#errorText').textContent='错误详情'.repeat(500));
      assert(await page.locator('#errorText').evaluate(el=>el.scrollHeight>el.clientHeight));
      assert((await read()).clearance>=0);
      await click('#dismissError');await page.fill('#promptInput','');
    }
  });
  assert.deepEqual(receipt.pageErrors, []);
  assert.deepEqual(receipt.externalRequests, []);
}

test().catch(async err => {
  receipt.failure = stage + ': ' + err.message;
  console.error(stage, err);
  process.exitCode = 1;
}).finally(async () => {
  await browser?.close();
  if (child && child.exitCode === null) {
    const closed = once(child, 'close');
    child.stdin.end('\n');
    const [status] = await closed;
    if (status !== 0) {
      receipt.failure = 'Fixture shutdown failed';
      process.exitCode = 1;
    }
  }
  receipt.passed = !receipt.failure;
  fs.writeFileSync(path.join(output, 'receipt.json'), JSON.stringify(receipt, null, 2));
  console.log(JSON.stringify(receipt));
});
