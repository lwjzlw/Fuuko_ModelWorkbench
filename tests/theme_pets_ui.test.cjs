// Browser coverage for the MW pet importer and state display. Start only the
// isolated HTTP fixture. The atlas and still image are generated in memory.
const assert = require('node:assert/strict');
const {execFileSync, spawn} = require('node:child_process');
const {once} = require('node:events');
const fs = require('node:fs');
const path = require('node:path');
const {setTimeout: delay} = require('node:timers/promises');
const env = require('./browser_env.cjs');
const {chromium} = env.loadPlaywright();
const output = env.outputDir('pets-ui');
const receipt = {checks: [], pageErrors: [], externalRequests: [], rendered: [], screenshots: []};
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

// Each row has its own color so a CSS positioning error cannot pass just by
// setting the right data-row. The eyes and antenna vary across the columns.
const colors = ['#337ca0', '#e0803e', '#ce4e7c', '#8254b2', '#269265', '#cf4242',
  '#b57b27', '#128d96', '#4456ad', '#683d7e', '#44954d'];
async function images() {
  const data = await page.evaluate(colors => {
    const atlas = document.createElement('canvas');
    atlas.width = 192 * 8;
    atlas.height = 208 * 11;
    const ctx = atlas.getContext('2d');
    const box = (x, y, w, h, radius, color) => {
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.roundRect(x, y, w, h, radius);
      ctx.fill();
    };
    const ink = '#172b48';
    for (let row = 0; row < 11; row++) {
      for (let col = 0; col < 8; col++) {
        const wave = Math.sin(col * Math.PI / 4);
        ctx.save();
        ctx.translate(col * 192, row * 208 + 4 * wave);
        box(55, 171, 32, 18, 8, ink);
        box(105, 171, 32, 18, 8, ink);
        box(92, 25, 8, 34, 4, ink);
        box(85, 12 + wave*3, 22, 22, 11, '#ffad28');
        box(33, 46, 126, 136, 40, ink);
        box(38, 51, 116, 126, 35, colors[row]);
        box(48, 64, 96, 64, 27, '#e7f7ff');
        for (const x of [68, 108]) box(x + wave*3, col === 2 ? 96 : 83, 16, col === 2 ? 5 : 26, 8, ink);
        box(62, 141, 14, 14, 7, '#fdf8e8');
        box(78, 141, 14, 14, 7, '#ffc053');
        box(14, 115, 25, 37, 12, ink);
        box(153, row === 3 ? 68 + wave*12 : 115, 25, 37, 12, ink);
        ctx.restore();
      }
    }
    const encode = (w, h, type, row = 0) => {
      const part = document.createElement('canvas');
      part.width = w;
      part.height = h;
      part.getContext('2d').drawImage(atlas, 0, -row * 208);
      return part.toDataURL(type, 1).split(',')[1];
    };
    return [encode(1536, 1872, 'image/png'), encode(1536, 2288, 'image/webp'),
      ...[0, 1, 6].map(row => encode(192, 208, 'image/png', row))];
  }, colors);
  const file = (name, mimeType, base64) => ({name, mimeType, buffer: Buffer.from(base64, 'base64')});
  return {
    png: file('spritesheet.png', 'image/png', data[0]),
    webp: file('spritesheet.webp', 'image/webp', data[1]),
    still: file('小灯.png', 'image/png', data[2]),
    poses: [file('idle.png', 'image/png', data[3]), file('waiting.png', 'image/png', data[4])],
  };
}

function pack(image, title, overrides = {}) {
  const manifest = {id: 'lamp', displayName: title, spritesheetPath: image.name, ...overrides};
  return [{name: 'pet.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(manifest))}, image];
}

function zip(files) {
  const script = `
import base64, io, json, sys, zipfile
buffer = io.BytesIO()
with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
    for name, data in json.load(sys.stdin):
        archive.writestr('lamp/' + name, base64.b64decode(data))
sys.stdout.buffer.write(buffer.getvalue())
`;
  const input = JSON.stringify(files.map(f => [f.name, f.buffer.toString('base64')]));
  const buffer = execFileSync(env.pythonExe(), ['-I', '-B', '-c', script], {input, windowsHide: true});
  return {name: 'lamp.zip', mimeType: 'application/zip', buffer};
}

async function shot(name) {
  await page.screenshot({path: path.join(output, name + '.png'), animations: 'disabled'});
  receipt.screenshots.push(name + '.png');
}

async function drawn(selector, row) {
  // Read the actual compositor output, independent of canvas vs CSS rendering.
  const node = page.locator(selector);
  const bounds = await node.boundingBox();
  assert(bounds && bounds.width > 8 && bounds.height > 8, selector + ' has no painted area');
  const bytes = await page.screenshot({clip: bounds});
  const count = await page.evaluate(async ([png, hex]) => {
    const image = new Image();
    image.src = 'data:image/png;base64,' + png;
    await image.decode();
    const canvas = document.createElement('canvas');
    canvas.width = image.naturalWidth;
    canvas.height = image.naturalHeight;
    const ctx = canvas.getContext('2d');
    ctx.drawImage(image, 0, 0);
    const pixels = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
    const rgb = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16));
    let count = 0;
    for (let i = 0; i < pixels.length; i += 4) {
      if (rgb.every((value, j) => Math.abs(pixels[i + j] - value) < 10)) count++;
    }
    return count;
  }, [bytes.toString('base64'), colors[row]]);
  assert(count > 12, selector + ' did not draw the expected atlas row ' + row);
  receipt.rendered.push({selector, row, pixels: count});
}

async function test() {
  const session = await fixture();
  const origin = 'http://127.0.0.1:' + session.port;
  browser = await chromium.launch({channel: 'msedge', headless: true});
  receipt.browser = browser.version();
  const desktop = {width: 1280, height: 860};
  page = await browser.newPage({viewport: desktop, reducedMotion: 'no-preference'});
  page.setDefaultTimeout(5000);
  page.on('pageerror', e => receipt.pageErrors.push(e.message));
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.origin === origin || url.protocol === 'data:') return route.continue();
    receipt.externalRequests.push(url.hostname);
    return route.abort();
  });
  const catalog = () => page.evaluate(() => api('/api/theme/pets'));
  const palette = () => page.evaluate(async () => (await api('/api/theme')).preference);
  const click = selector => page.locator(selector).click();
  const ready = () => page.waitForFunction(id => state.chat?.id === id && window.MWPets && !!confirmedTheme, session.chat_id);
  const actor = page.locator('#petActor');
  const dialog = page.locator('#petDialog');
  const preview = page.locator('#petPreview');
  const enabled = page.locator('#petEnabled');
  const settled = () => page.waitForFunction(() => !document.querySelector('#petDialog').inert);
  async function open() {
    if (!await page.isVisible('#paletteDialog')) {
      await click('#configure');
      await page.locator('#settingsDialog').getByRole('button', {name: /界面配色/}).click();
    }
    await click('#petOpen');
    await dialog.waitFor();
    await page.locator('#petScope option[value=default]').waitFor({state: 'attached'});
    await settled();
  }
  async function select(files, valid = true) {
    const response = page.waitForResponse(r => r.url() === origin + '/api/theme/pets/preview');
    await page.setInputFiles('#petFiles', files);
    assert.equal((await response).ok(), valid);
    await settled();
    if (!valid) await page.locator('#petFeedback:not(:empty)').waitFor();
  }
  async function apply() {
    await click('#petApply');
    await page.waitForFunction(() => !document.querySelector('#paletteDialog[open], #petDialog[open]'));
  }
  async function expectRow(node, action, row) {
    await node.and(page.locator('[data-action="' + action + '"][data-row="' + row + '"]')).waitFor();
  }
  await page.goto(origin + '/#token=' + session.token + '&chat=' + session.chat_id);
  await ready();
  const {png, webp, still, poses} = await images();
  const original = await catalog();
  const originalPalette = await palette();
  const v1 = pack(png, '小灯一号');
  const v2 = pack(webp, '小灯二号', {spriteVersionNumber: 2});
  let id;
  await check('Disabled by default, invalid atlas and external references rejected', async () => {
    assert.equal(original.settings.enabled, false);
    assert.equal(original.items.length, 0);
    assert(!await actor.isVisible());
    await open();
    assert.equal(await page.inputValue('#petScope'), 'default');
    await select(pack(still, 'wrong dimensions'), false);
    assert.match(await page.textContent('#petFeedback'), /精灵图|尺寸/);
    await select(pack(png, 'remote', {spritesheetPath: 'https://example.invalid/never.png'}), false);
    assert.deepEqual(await catalog(), original);
  });
  await check('Single-image preview and cancel do not write to the library', async () => {
    await select(still);
    await preview.locator('img').waitFor();
    await drawn('#petPreview', 0);
    await click('#petBack');
    await dialog.waitFor({state: 'hidden'});
    assert.deepEqual(await catalog(), original);
    assert(!await actor.isVisible());
  });
  await check('Opt in and save a two-file PNG atlas after previewing real frames', async () => {
    await open();
    await select(v1);
    await expectRow(preview, 'idle', 0);
    assert.equal(await page.inputValue('#petName'), '小灯一号');
    await drawn('#petPreview', 0);
    const first = await preview.getAttribute('data-frame');
    await page.waitForFunction(f => document.querySelector('#petPreview').dataset.frame !== f, first);
    await page.fill('#petName', '小灯');
    await page.fill('#petSize', '164');
    await enabled.check();
    await shot('preview');
    assert.deepEqual(await catalog(), original);
    await apply();
    await expectRow(actor, 'idle', 0);
    await drawn('#petActor', 0);
    const saved = await catalog();
    id = saved.settings.bindings.default;
    assert(id);
    assert.equal(saved.settings.size, 164);
    assert.equal(saved.settings.enabled, true);
    assert.deepEqual(saved.items, [{id, name: '小灯', kind: 'codex'}]);
  });
  await check('Reload, greet, drag and persist relative position', async () => {
    await page.reload();
    await ready();
    await expectRow(actor, 'idle', 0);
    await actor.click();
    await expectRow(actor, 'wave', 3);
    await drawn('#petActor', 3);
    await expectRow(actor, 'idle', 0);
    const before = await actor.boundingBox();
    const save = page.waitForResponse(r => r.url() === origin + '/api/theme/pets' && r.request().method() === 'POST');
    const x = before.x + before.width / 2, y = before.y + before.height / 2;
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(x - 210, y - 125, {steps: 10});
    await page.mouse.up();
    assert((await save).ok());
    const after = await actor.boundingBox();
    assert(before.x - after.x > 100 && before.y - after.y > 50);
    await page.reload();
    await ready();
    await expectRow(actor, 'idle', 0);
    const reloaded = await actor.boundingBox();
    assert(Math.abs(after.x - reloaded.x) < 3 && Math.abs(after.y - reloaded.y) < 3);
  });
  await check('Only the current chat drives thinking, tools, output, waiting and completion', async () => {
    // Supply synthetic run state to the real display without dispatching any model.
    await page.evaluate(() => {
      state.runs.set('unrelated', {chatId:'unrelated', status:'running', tools:[], waiting:{question:'other'}});
      MWPets.sync();
      MWPets.finish('unrelated', 'complete');
    });
    assert.equal(await actor.getAttribute('data-action'), 'idle');
    for (const [action, row, patch] of [
      ['thinking', 8, {}],
      ['review', 8, {tools:[{name:'read', status:'running'}]}],
      ['tool', 7, {tools:[{name:'write', status:'running'}]}],
      ['output', 7, {output:'正在回答'}],
      ['waiting', 6, {waiting:{question:'请继续', options:[]}}],
    ]) {
      await page.evaluate(patch => {
        const chatId = state.chat.id;
        state.runs.set(chatId, {chatId, status:'running', tools:[], output:'', draft:'', ...patch});
        paintRunningHeader();
      }, patch);
      await expectRow(actor, action, row);
      await drawn('#petActor', row);
      if (action === 'thinking') await shot('thinking');
    }
    await page.evaluate(() => {
      state.runs.delete('unrelated');
      state.runs.delete(state.chat.id);
      paintRunningHeader();
      MWPets.finish(state.chat.id, 'complete');
    });
    await expectRow(actor, 'complete', 4);
    await drawn('#petActor', 4);
    await page.evaluate(() => MWPets.finish(state.chat.id, 'error'));
    await expectRow(actor, 'failed', 5);
    await drawn('#petActor', 5);
  });
  await check('Zipped WebP v2 follows the pointer and respects reduced motion', async () => {
    await open();
    await select(zip(v2));
    await expectRow(preview, 'idle', 0);
    const rect = await preview.boundingBox();
    const x = rect.x + rect.width / 2;
    await page.mouse.move(x + 150, rect.y + rect.height / 2);
    await expectRow(preview, 'idle', 9);
    await drawn('#petPreview', 9);
    await page.mouse.move(x - 150, rect.y + rect.height / 2);
    await expectRow(preview, 'idle', 10);
    await drawn('#petPreview', 10);
    await page.emulateMedia({reducedMotion: 'reduce'});
    await expectRow(preview, 'idle', 0);
    assert.equal(await preview.getAttribute('data-frame'), '6');
    await page.emulateMedia({reducedMotion: 'no-preference'});
    await click('#petBack');
    assert.equal((await catalog()).items.length, 1);
  });
  await check('DSH filenames in a nested ZIP select the correct idle and waiting artwork', async () => {
    await open();
    const folder = 'theme/images/dsh-whale-state-';
    await select(zip([
      {...poses[0], name: folder + 'idle-cute.png'},
      {...poses[1], name: folder + 'waiting.png'},
      {name: 'theme/README.md', buffer: Buffer.from('Fixture metadata')},
    ]));
    await preview.locator('img').waitFor();
    await drawn('#petPreview', 1);
    await click('#petActions button[data-key="waiting"]');
    await drawn('#petPreview', 6);
    await click('#petBack');
    assert.equal((await catalog()).items.length, 1);
  });
  await check('A Claude-specific pose set overrides the default only for that model family', async () => {
    await open();
    await select(poses);
    await page.selectOption('#petScope', 'claude');
    await settled();
    await preview.locator('img').waitFor();
    await page.fill('#petName', '橙灯');
    await drawn('#petPreview', 1);
    await click('#petActions button[data-key="waiting"]');
    await drawn('#petPreview', 6);
    await apply();
    const saved = await catalog();
    assert.equal(saved.settings.bindings.default, id);
    const second = saved.settings.bindings.claude;
    assert(second && second !== id);
    assert.deepEqual(saved.items.find(p => p.id === second), {id: second, name: '橙灯', kind: 'poses'});
    await page.reload();
    await ready();
    await expectRow(actor, 'idle', 0);
    const originalModel = await page.evaluate(() => state.model);
    const change = model => page.evaluate(model => {state.model = model; MWPets.sync();}, model);
    await change('claude-fixture');
    await actor.locator('img').waitFor();
    assert.match(await actor.getAttribute('title'), /橙灯/);
    await drawn('#petActor', 1);
    await page.evaluate(() => {
      state.runs.set(state.chat.id, {status: 'running', tools: [], waiting: {question: '继续'}});
      MWPets.sync();
    });
    await drawn('#petActor', 6);
    await page.evaluate(() => state.runs.delete(state.chat.id));
    await change('gemini-fixture');
    await expectRow(actor, 'idle', 0);
    await drawn('#petActor', 0);
    await change(originalModel);
  });
  await check('Narrow settings, reset and disable persist without changing the color theme', async () => {
    await page.setViewportSize({width: 375, height: 740});
    const box = await actor.boundingBox();
    assert(box && box.x >= 0 && box.x + box.width <= 375);
    assert(box.y >= 0 && box.y + box.height <= (await page.locator('#composer').boundingBox()).y);
    await click('#toggleSidebar');
    await open();
    assert(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth + 1));
    await shot('narrow');
    await click('#petReset');
    await enabled.uncheck();
    await apply();
    await actor.waitFor({state: 'hidden'});
    await page.reload();
    await ready();
    const saved = await catalog();
    assert.equal(saved.settings.enabled, false);
    assert.equal(saved.settings.bindings.default, id);
    assert.deepEqual([saved.settings.x, saved.settings.y], [1, 1]);
    assert(!await actor.isVisible());
    assert.deepEqual(await palette(), originalPalette);
  });
  assert.deepEqual(receipt.pageErrors, []);
  assert.deepEqual(receipt.externalRequests, []);
}

test().catch(err => {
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
