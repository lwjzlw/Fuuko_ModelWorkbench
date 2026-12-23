// Local images only. Codex atlas layout and frame times follow codex-pet-lab/docs/FORMAT.md.
(() => {
  'use strict';
  const cellW = 192, cellH = 208;
  const durations = [
    [280, 110, 110, 140, 140, 320],             // idle
    [120, 120, 120, 120, 120, 120, 120, 220],  // right
    [120, 120, 120, 120, 120, 120, 120, 220],  // left
    [140, 140, 140, 280],                      // wave
    [140, 140, 140, 140, 280],                 // jump
    [140, 140, 140, 140, 140, 140, 140, 240],  // failed
    [150, 150, 150, 150, 150, 260],            // waiting
    [120, 120, 120, 120, 120, 220],            // running
    [150, 150, 150, 150, 150, 280],            // review
  ];
  const states = {idle: 0, thinking: 8, tool: 7, output: 7, waiting: 6, review: 8, failed: 5, complete: 4};
  const reactions = {wave: 3, jump: 4, left: 2, right: 1};
  const fallback = {
    idle: [], thinking: ['review', 'tool'], tool: ['output', 'thinking'], output: ['tool', 'thinking'],
    waiting: ['wave'], review: ['thinking', 'tool'], failed: ['waiting'], complete: ['wave'],
    wave: ['complete'], jump: ['complete', 'wave'], left: ['alt', 'wave'], right: ['alt', 'wave'],
  };
  const raster = uri => typeof uri === 'string' && /^data:image\/(?:png|apng|gif|webp|jpeg);base64,/i.test(uri);

  window.MWPetRenderer = function (element) {
    const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
    let pet = null, image, canvas, visible = true, destroyed = false;
    let state = 'idle', reaction = '', frame = 0, gaze = null, timer, source = '';
    const action = () => reaction || state;
    const paused = () => document.hidden || !visible;
    const observer = new IntersectionObserver(entries => {
      const next = entries[entries.length - 1].isIntersecting;
      if (next !== visible) { visible = next; refresh(); }
    });

    function show(node) {
      if (element.firstChild === node) return;
      node.style.cssText = 'display:block;width:100%;height:100%;object-fit:contain;object-position:center bottom;pointer-events:none';
      element.replaceChildren(node);
    }

    function drawCell(row, column) {
      const ctx = canvas.getContext('2d');
      const w = image.naturalWidth / 8, h = image.naturalHeight / (pet.version === 2 ? 11 : 9);
      ctx.clearRect(0, 0, cellW, cellH);
      ctx.drawImage(image, column * w, row * h, w, h, 0, 0, cellW, cellH);
      element.dataset.row = row;
      element.dataset.frame = column;
      show(canvas);
    }

    function drawPose(key) {
      const pose = [key, ...fallback[key], 'idle'].find(k => raster(pet.images[k]));
      if (!pose) return;
      const pair = !motion.matches && raster(pet.images[pose+'2']);
      const src = pet.images[pair && frame ? pose+'2' : pose];
      if (source !== src) {
        source = src;
        image.src = source;
      }
      if (pair) {
        timer = setTimeout(() => {
          frame = 1-frame;
          if (reaction && !frame) finish();
          else refresh();
        }, 450);
      }
      if (!motion.matches) {
        show(image); // Let the browser play GIF, WebP and APNG at their original speed.
      } else if (image.complete && image.naturalWidth) {
        // CSS cannot pause an animated image. A canvas snapshot shows its first frame.
        const scale = Math.min(1, 1024 / Math.max(image.naturalWidth, image.naturalHeight));
        canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
        canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
        canvas.getContext('2d').drawImage(image, 0, 0, canvas.width, canvas.height);
        show(canvas);
      }
    }

    function finish() {
      reaction = '';
      frame = 0;
      refresh();
    }

    // One timeout for the currently displayed frame, none for a static pose or gaze.
    function refresh() {
      clearTimeout(timer);
      timer = null;
      if (!pet) return;
      const key = action();
      element.dataset.action = key;
      if (paused()) {
        if (pet.kind === 'poses' && source) {
          image.removeAttribute('src');
          source = '';
        }
        return;
      }
      const row = reaction ? reactions[key] : states[key];
      const times = durations[row];
      if (pet.kind === 'poses') {
        drawPose(key);
      } else {
        if (!image.complete || !image.naturalWidth) return;
        if (pet.version === 2 && key === 'idle' && (motion.matches || gaze !== null)) {
          if (motion.matches || gaze < 0) drawCell(0, 6);
          else drawCell(9 + Math.floor(gaze / 8), gaze % 8);
          return;
        }
        if (!motion.matches) {
          drawCell(row, frame);
          timer = setTimeout(() => {
            frame = (frame + 1) % times.length;
            if (reaction && !frame) finish();
            else refresh();
          }, times[frame]);
          return;
        }
        drawCell(row, 0);
      }
      if (reaction && !timer) timer = setTimeout(finish, times.reduce((a, b) => a + b, 0));
    }

    function look(event) {
      if (paused() || motion.matches || action() !== 'idle' || event.pointerType === 'touch') return;
      const box = element.getBoundingClientRect();
      const scale = Math.min(box.width / cellW, box.height / cellH);
      if (!scale) return;
      const dx = event.clientX - (box.left + box.width / 2);
      const dy = event.clientY - (box.bottom - cellH * scale / 2);
      const index = Math.hypot(dx, dy) < 18 * scale ? -1 : (Math.round(Math.atan2(dx, -dy) * 8 / Math.PI) + 16) % 16;
      if (gaze !== index) { gaze = index; refresh(); }
    }

    function resetGaze() {
      if (gaze !== null) { gaze = null; refresh(); }
    }

    function set(next) {
      if (destroyed || next === pet) return;
      clearTimeout(timer);
      observer.disconnect();
      document.removeEventListener('visibilitychange', refresh);
      document.removeEventListener('pointermove', look);
      document.removeEventListener('pointerleave', resetGaze);
      window.removeEventListener('blur', resetGaze);
      motion.removeEventListener('change', refresh);
      if (image) { image.onload = null; image.removeAttribute('src'); }
      image = canvas = null;
      source = reaction = '';
      frame = 0;
      gaze = null;
      visible = true;
      pet = null;
      element.replaceChildren();
      for (const key of ['action', 'row', 'frame']) delete element.dataset[key];
      if (!next?.images || !(next.kind === 'codex' ? raster(next.images.sheet) :
          next.kind === 'poses' && raster(next.images.idle))) return;
      pet = next;
      image = new Image();
      image.alt = '';
      image.draggable = false;
      canvas = document.createElement('canvas');
      canvas.width = cellW;
      canvas.height = cellH;
      if (pet.kind === 'codex') {
        image.onload = refresh;
        image.src = pet.images.sheet;
        if (pet.version === 2) {
          document.addEventListener('pointermove', look, {passive: true});
          document.addEventListener('pointerleave', resetGaze);
          window.addEventListener('blur', resetGaze);
        }
      } else {
        image.onload = () => { if (motion.matches && !paused()) drawPose(action()); };
      }
      motion.addEventListener('change', refresh);
      document.addEventListener('visibilitychange', refresh);
      observer.observe(element);
      refresh();
    }

    return {
      set,
      state(key) {
        if (destroyed || state === key || !Object.hasOwn(states, key)) return;
        state = key;
        gaze = null;
        if (!reaction) { frame = 0; refresh(); }
      },
      react(key) {
        if (!pet || !Object.hasOwn(reactions, key)) return;
        reaction = key;
        gaze = null;
        frame = 0;
        refresh();
      },
      destroy() { set(null); destroyed = true; },
    };
  };
})();
