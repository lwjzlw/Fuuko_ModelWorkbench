// Headless, synthetic colour tiles only. No application server, model or pet assets.
const assert = require('node:assert/strict');
const path = require('node:path');
const {chromium} = require('./browser_env.cjs').loadPlaywright();

(async () => {
  const browser = await chromium.launch({channel: 'msedge', headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 800, height: 600}, reducedMotion: 'no-preference'});
    const errors = [], requests = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('request', request => requests.push(request.url()));
    await page.setContent('<style>div {width:96px;height:150px}</style><div id="a"></div><div id="b"></div>');
    await page.addScriptTag({path: path.resolve(__dirname, '../static/pet_renderer.js')});
    await page.evaluate(() => {
      // A deterministic frame clock lets us inspect every duration and assert no
      // extra timers are left over after switching, hiding or destroying a pet.
      const queue = new Map();
      let serial = 0;
      window.setTimeout = (fn, ms) => { queue.set(++serial, [fn, ms]); return serial; };
      window.clearTimeout = id => queue.delete(id);
      window.count = () => queue.size;
      window.step = () => {
        const [id, [fn, ms]] = queue.entries().next().value;
        queue.delete(id);
        fn();
        return ms;
      };
      window.hidePage = value => {
        Object.defineProperty(document, 'hidden', {configurable: true, value});
        document.dispatchEvent(new Event('visibilitychange'));
      };
      const sheet = rows => {
        const canvas = document.createElement('canvas');
        canvas.width = 1536;
        canvas.height = 208 * rows;
        const ctx = canvas.getContext('2d');
        for (let y = 0; y < rows; y++) for (let x = 0; x < 8; x++) {
          ctx.fillStyle = 'rgb(' + [y, x, 200].join(',') + ')';
          ctx.fillRect(192 * x, 208 * y, 192, 208);
        }
        return canvas.toDataURL();
      };
      window.v1 = {kind: 'codex', version: 1, images: {sheet: sheet(9)}};
      window.v2 = {kind: 'codex', version: 2, images: {sheet: sheet(11)}};
      window.first = MWPetRenderer(document.querySelector('#a'));
      window.second = MWPetRenderer(document.querySelector('#b'));
      window.frame = () => {
        const el = document.querySelector('#a');
        const [row, col, blue] = el.firstChild.getContext('2d').getImageData(96, 104, 1, 1).data;
        if (+el.dataset.row !== row || +el.dataset.frame !== col || blue !== 200) throw Error('Wrong crop');
        return [el.dataset.action, row, col];
      };
      first.set(v1);
    });
    await page.waitForFunction(() => document.querySelector('#a canvas'));
    assert.deepEqual(await page.evaluate(() => frame()), ['idle', 0, 0]);
    assert.deepEqual(await page.evaluate(() => {
      const node = document.querySelector('#a canvas');
      const {objectFit, objectPosition} = getComputedStyle(node);
      return [node.offsetWidth, node.offsetHeight, objectFit, objectPosition];
    }), [96, 150, 'contain', '50% 100%']);
    assert.deepEqual(await page.evaluate(() => {
      const delays = Array.from({length: 6}, () => { first.state('idle'); return step(); });
      return [delays, frame(), count()];
    }), [[280, 110, 110, 140, 140, 320], ['idle', 0, 0], 1]);
    for (const [key, row] of Object.entries({thinking: 8, tool: 7, output: 7, review: 8,
                                            waiting: 6, complete: 4, failed: 5})) {
      assert.deepEqual(await page.evaluate(key => { first.state(key); return frame(); }, key), [key, row, 0]);
    }
    for (const [key, row, n, total] of [['wave', 3, 4, 700], ['jump', 4, 5, 840],
                                         ['left', 2, 8, 1060], ['right', 1, 8, 1060]]) {
      const result = await page.evaluate(([key, n]) => {
        first.react(key);
        const start = frame();
        first.state('waiting');
        let elapsed = 0;
        while (n--) elapsed += step();
        return [start, elapsed, frame(), count()];
      }, [key, n]);
      assert.deepEqual(result, [[key, row, 0], total, ['waiting', 6, 0], 1]);
    }
    assert.deepEqual(await page.evaluate(() => {
      second.set(v1);
      step();
      const before = frame();
      hidePage(true);
      const frozen = count();
      hidePage(false);
      return [before, frozen, frame()];
    }), [['waiting', 6, 1], 0, ['waiting', 6, 1]]);
    await page.waitForFunction(() => count() === 2);
    // Closing a preview dialog must not keep its animation clock running.
    await page.evaluate(() => { document.querySelector('#b').hidden = true; });
    await page.waitForFunction(() => count() === 1);
    await page.evaluate(() => { document.querySelector('#b').hidden = false; });
    await page.waitForFunction(() => count() === 2);
    await page.evaluate(() => { second.destroy(); first.state('idle'); first.set(v2); });
    await page.waitForFunction(() => document.querySelector('#a canvas'));
    const directions = await page.evaluate(() => {
      const box = document.querySelector('#a').getBoundingClientRect();
      return Array.from({length: 17}, (_, i) => {
        const theta = i * Math.PI / 8, radius = i === 16 ? 0 : 36;
        document.dispatchEvent(new PointerEvent('pointermove', {
          clientX: box.left + 48 + Math.sin(theta) * radius, clientY: box.bottom - 52 - Math.cos(theta) * radius,
        }));
        return frame().slice(1);
      });
    });
    assert.deepEqual(directions, Array.from({length: 16}, (_, i) => [9 + (i >> 3), i % 8]).concat([[0, 6]]));
    assert.equal(await page.evaluate(() => count()), 0);
    await page.evaluate(() => document.dispatchEvent(new PointerEvent('pointerleave')));
    assert.equal(await page.evaluate(() => count()), 1);
    await page.emulateMedia({reducedMotion: 'reduce'});
    await page.waitForFunction(() => count() === 0);
    assert.deepEqual(await page.evaluate(() => {
      const neutral = frame();
      first.react('wave');
      return [neutral, frame(), step(), frame(), count()];
    }), [['idle', 0, 6], ['wave', 3, 0], 700, ['idle', 0, 6], 0]);
    await page.evaluate(() => {
      const image = document.createElement('canvas');
      image.width = 123;
      image.height = 186;
      window.poses = {kind: 'poses', images: {idle: image.toDataURL(),
        tool: 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=='}};
      first.set(poses);
    });
    await page.waitForFunction(() => document.querySelector('#a canvas')?.width === 123);
    await page.evaluate(() => first.state('tool'));
    await page.waitForFunction(() => document.querySelector('#a canvas')?.width === 1);
    assert.equal(await page.evaluate(() => count()), 0);
    await page.evaluate(() => first.state('idle'));
    await page.emulateMedia({reducedMotion: 'no-preference'});
    await page.waitForFunction(() => document.querySelector('#a img')?.naturalHeight === 186);
    assert.deepEqual(await page.evaluate(() => {
      first.set({kind:'poses',images:{idle:poses.images.idle,idle2:poses.images.tool}});
      const img=document.querySelector('#a img');
      const result=[img.src===poses.images.idle,step(),img.src===poses.images.tool,step(),img.src===poses.images.idle];
      first.react('wave');
      step();step();
      result.push(document.querySelector('#a').dataset.action);
      first.set(poses);
      return result;
    }), [true,450,true,450,true,'idle']);
    assert.deepEqual(await page.evaluate(() => {
      first.state('output');
      const img = document.querySelector('#a img');
      const tool = img.src === poses.images.tool;
      hidePage(true);
      const paused = !img.hasAttribute('src');
      hidePage(false);
      first.state('failed');
      const idle = img.src === poses.images.idle;
      first.set({kind: 'poses', images: {idle: 'https://example.invalid/untrusted.png'}});
      second.set(v1);
      first.destroy();
      first.set(v2);
      return [tool, paused, idle, count(), document.querySelectorAll('img,canvas').length];
    }), [true, true, true, 0, 0]);
    assert.deepEqual(errors, []);
    assert.deepEqual(requests, []);
    console.log('pet renderer ok: 2 atlases, 16 directions, pose fallbacks, clock, motion, cleanup');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
