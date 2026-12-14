// Offline check of the palette colour logic in static/app.js and the grey mapping in style.css (no browser needed).
const fs = require('fs'), path = require('path'), assert = require('assert');
const root = path.join(__dirname, '..', 'static');
const source = fs.readFileSync(path.join(root, 'app.js'), 'utf8').split(/\r?\n/);
const start = source.findIndex(l => l.startsWith('function textOn('));
const end = source.findIndex(l => l.startsWith('function paintTheme('));
assert(start >= 0 && end > start, 'palette helpers not found');
const h = new Function(source.slice(start, end).join('\n') + '\nreturn {textOn,invertHex,resolvedTheme,themeState,MONO_ACCENT,BG_PRESETS};')();
const set = patch => Object.assign(h.themeState, {mode: 'mono', accent: '#005fb8', background: '#ffffff', invert: false, system: '#4e5d82'}, patch);

assert.strictEqual(h.invertHex('#ffffff'), '#000000');
assert.strictEqual(h.invertHex('#005fb8'), '#ffa047');
assert.strictEqual(h.invertHex('#0a0b0c'), '#f5f4f3');

// Default: white background, black text, black/white accent.
set({});
assert.deepStrictEqual(h.resolvedTheme(), {bg: '#ffffff', fg: '#000000', accent: '#1f1f1f'});
// Invert: both background and accent negated; black/white accent stays readable on the dark page.
set({invert: true});
assert.deepStrictEqual(h.resolvedTheme(), {bg: '#000000', fg: '#ffffff', accent: '#e0e0e0'});
set({mode: 'custom', accent: '#005fb8', background: '#f3efe6', invert: true});
assert.deepStrictEqual(h.resolvedTheme(), {bg: '#0c1019', fg: '#ffffff', accent: '#ffa047'});
// A dark background without invert switches text to white; mono accent follows.
set({background: '#2b2b2b'});
assert.deepStrictEqual(h.resolvedTheme(), {bg: '#2b2b2b', fg: '#ffffff', accent: '#e0e0e0'});
// Follow-Windows accent with a tinted background.
set({mode: 'system', background: '#eaf1fb'});
assert.deepStrictEqual(h.resolvedTheme(), {bg: '#eaf1fb', fg: '#000000', accent: '#4e5d82'});
assert(h.BG_PRESETS.every(([hex]) => /^#[0-9a-f]{6}$/.test(hex)) && h.BG_PRESETS[0][0] === '#ffffff');

// style.css: neutral greys come from --fg/--bg; only the fixed logo tile, palette previews and the
// login QR code (must stay scannable on a white backdrop in every theme) keep literal greys.
const css = fs.readFileSync(path.join(root, 'style.css'), 'utf8');
const literal = [];
for (const m of css.matchAll(/([^{}]*)\{([^{}]*)\}/g)) {
  const [, selector, body] = m;
  if (/brand-letter|palette-chip-mono|palette-swatch|palette-bg-swatch|#bilibiliQrImage/.test(selector)) continue;
  for (const decl of body.split(';')) {
    const i = decl.indexOf(':');
    if (i < 0 || /^\s*--(accent|accent-text|bg|fg)\s*$/.test(decl.slice(0, i))) continue;
    for (const c of decl.slice(i + 1).matchAll(/#([0-9a-f]{6}|[0-9a-f]{3})(?![0-9a-z_-])/gi)) {
      const d = c[1].length === 3 ? c[1].replace(/./g, x => x + x) : c[1];
      if (d.slice(0, 2) === d.slice(2, 4) && d.slice(2, 4) === d.slice(4)) literal.push(selector.trim() + ' ' + c[0]);
    }
  }
}
assert.deepStrictEqual(literal, [], 'literal greys left in style.css');
assert(css.includes('--canvas:color-mix(in srgb,var(--fg) 2.4%,var(--bg))'), 'canvas not derived from --bg');
console.log('palette theme ok');
