"""Local theme conversion, persistence, authenticated HTTP and interactive CLI."""
from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import mw_paths  # noqa: F401
import mw_interactive
import test_server
import test_mw_cli
import theme_import
import ui_theme

DSH = {'name': '薄荷', 'format': 'dsh-theme', 'tokens': {'--dsw-alias-bg-base': '#f3f8ff'}}
PIXEL = ('data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/'
         'x8AAwMCAO+jRZkAAAAASUVORK5CYII=')


class Conversions(unittest.TestCase):
    def test_precedence_and_jsonc(self):
        examples = [
            ('Antigravity App', '\ufeff// a\n{"label":"b//,}", "seeds":{/*a*/"primary":"#AbC",},}', '#aabbcc'),
            ('Antigravity CLI', '{"base":"dark","colors":{"accent":"ansi256(196)"}}', '#ff0000'),
            ('Claude Code', '{"base":"dark","overrides":{"claude":"rgb(20, 40, 60)"}}', '#14283c'),
            ('Claude Code · tweakcc', '{"colors":{"claude":"ansi:cyanBright"}}', '#00ffff'),
            ('Codex', 'codex-theme-v1:{"theme":{"accent":"#123","surface":"#222","ink":"#eee"}}', '#112233'),
            ('DSH CSS', '[data-ds-dark-theme]{--dsw-alias-brand-primary:hsl(240deg 100% 50%)}', '#0000ff'),
            ('DSH TUI', '{"base":"dark","colors":{"accent":"#412","inputBackground":"#011"}}', '#441122'),
            ('VS Code', '{"include":"file:///ignore","colors":{"button.background":"#314159"}}', '#314159'),
            ('Codex Themes', '[tokens]\naccent_primary="#234"\n[targets.codex]\n', '#223344'),
        ]
        for source, text, accent in examples:
            with self.subTest(source=source):
                item, = theme_import.preview(text)
                self.assertEqual((item['source'], item['colors']['accent']), (source, accent))
                if source == 'Antigravity App':
                    self.assertEqual(item['name'], 'b//,}')
                if source == 'VS Code':
                    self.assertTrue(item['inherited'])

    def test_flat_and_translucent_values(self):
        for v, c in [('#fedcba', '#fedcba'), ('#0008', '#777777'), ('rgba(255,0,0,0.2)', '#ffcccc'),
                     ('hsl(120 100% 50% / 1)', '#00ff00'), ('ansi:grey', '#808080'), ('ansi256(232)', '#080808'),
                     (255, '#eeeeee'), ('255', '#eeeeee'), ('ansi256(99)', '#875fff'), ('#ff000080', '#ff7f7f')]:
            self.assertEqual(theme_import.colour(v), c, v)
        for v in ('url(x)', 'rgb(256,0,0)', 'rgba(0,1,2,2)', 'ansi256(999)', -1, {}, True):
            self.assertIsNone(theme_import.colour(v))

    def test_reject_unrecognised_or_excessive_input(self):
        for text in ('', None, '{}', '{"seeds":', 'codex-theme-v1:blub', '{/* }', '[]',
                     json.dumps({'format': 'mw-theme-v1', 'colors': {'accent': 'url(fake)'}}),
                     '['*2000 + ']'*2000, 'a'*(theme_import.MAX_TEXT+1), json.dumps([DSH]*97)):
            with self.assertRaises(ValueError):
                theme_import.preview(text)

    def test_embedded_wallpaper_bounds_and_sanitization(self):
        example = dict(DSH, wallpaper=PIXEL, name=' \x1b[0m校验\n标题\u202e', css='ignored')
        item, = theme_import.preview(json.dumps(example))
        self.assertNotIn('css', item)
        self.assertEqual(item['wallpaper'], PIXEL)
        self.assertEqual(item['name'], '[0m校验 标题')
        for value in ['https://example.invalid/a.png', 'data:image/svg+xml;base64,AAAA',
                      'data:image/jpeg;base64,AAAA', 'data:image/png;base64,{}', PIXEL+'")']:
            dirty = dict(item, wallpaper=value)
            with self.assertRaises(ValueError):
                theme_import.normalise(dirty)
            fallback, = theme_import.preview(json.dumps(dict(example, wallpaper=value)))
            self.assertNotIn('wallpaper', fallback)
            self.assertTrue(fallback['skippedImage'])

    def test_persistent_theme_and_independent_terminal(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            p, = theme_import.preview(json.dumps(dict(DSH, wallpaper=PIXEL)))
            saved = ui_theme.save(root, {'mode': 'custom', 'new_profile': p, 'read_size': 'large'})
            key = saved['profile']['id']
            self.assertEqual(saved, ui_theme.load(root))
            self.assertEqual(key, ui_theme.remember(root, p)['id'])
            self.assertNotIn(PIXEL, str(ui_theme.catalog(root)))
            self.assertEqual(ui_theme.terminal(root), {})
            ui_theme.terminal(root, 'night')
            self.assertEqual(ui_theme.terminal(root)['id'], 'night')
            self.assertEqual(saved, ui_theme.load(root))
            with self.assertRaises(ValueError):
                ui_theme.forget(root, key)
            with self.assertRaises(ValueError):
                ui_theme.save(root, {'mode': 'custom', 'profile_id': '../no'})
            self.assertEqual(saved, ui_theme.load(root))
            # A damaged library entry must not reset the user's reading choices.
            (root / 'ui_themes' / (key + '.json')).write_text('{bad', encoding='utf-8')
            restored = ui_theme.load(root)
            self.assertNotIn('profile', restored)
            self.assertEqual(restored['read_size'], 'large')
            self.assertEqual(restored['background'], '#f3f8ff')

    def test_wallpaper_swatch_is_lazy_and_optional(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            header, pixel = PIXEL.split(',')
            raw = header + ',' + base64.b64encode(base64.b64decode(pixel) + bytes(4800)).decode()
            p = ui_theme.remember(root, {'name': '蓝海', 'colors': {'accent': '#69e'}, 'wallpaper': raw})
            path = root / 'ui_themes' / (p['id'] + '.json')
            card = path.with_suffix('.swatch')
            self.assertLess(card.stat().st_size, 4096)
            with patch.object(Path, 'read_text', autospec=True, side_effect=Path.read_text) as reads:
                item = ui_theme.catalog(root)[-1]
                self.assertEqual([c.args[0] for c in reads.call_args_list], [card])
            self.assertNotIn('wallpaper', item)
            self.assertEqual(item['colors'], p['colors'])
            self.assertEqual(ui_theme.profile(root, p['id'])['wallpaper'], raw)
            card.write_text('bad', encoding='utf-8')
            self.assertEqual(ui_theme.catalog(root)[-1]['name'], '蓝海')
            ui_theme.remember(root, p)
            path.write_text('{"colors":{"accent":"#fea"},"name":"修改"}', encoding='utf-8')
            self.assertEqual(ui_theme.catalog(root)[-1]['name'], '修改')
            ui_theme.forget(root, p['id'])
            self.assertFalse(card.exists())

    def test_console_rgb_and_no_escape_sequences_when_disabled(self):
        style = mw_interactive.Style(io.StringIO())
        style.profile = {'colors': {'success': '#102030'}}
        self.assertEqual(style.good('ok'), 'ok')
        style.enabled = True
        self.assertEqual(style.good('ok'), '\x1b[38;2;16;32;48mok\x1b[0m')
        self.assertEqual(style.bad('x'), '\x1b[31mx\x1b[0m')
        with patch('mw_interactive._enable_vt', return_value=True), patch.dict('os.environ', NO_COLOR='1'):
            self.assertFalse(mw_interactive.Style(io.StringIO()).enabled)


class HttpTests(unittest.TestCase):
    setUp = test_server.ServerTests.setUp
    tearDown = test_server.ServerTests.tearDown
    request = test_server.ServerTests.request

    def test_pet_library_and_model_associations(self):
        base = '/api/theme/pets'
        body = {'files': [{'name': 'idle.png', 'data': PIXEL.split(',')[1]}]}
        for verb, path in [('GET', base), ('POST', base), ('POST', base+'/preview')]:
            self.assertEqual(self.request(verb, path, auth=False)[0], 401)
        self.assertEqual(self.request('GET', base+'?id=../test')[0], 400)
        self.assertEqual(self.request('GET', base+'/expression', auth=False)[0], 401)
        self.assertEqual(self.request('GET', base+'/expression?id=../test')[0], 400)
        original = self.request('GET', base)[1]
        self.assertFalse(original['settings']['enabled'])
        code, value = self.request('POST', base+'/preview', body)
        self.assertEqual(code, 200, value)
        self.assertEqual(original, self.request('GET', base)[1])
        pet = value['pet']
        code, state = self.request('POST', base, {'scope':'default', 'enabled':True, 'pet':pet})
        self.assertEqual(code, 200)
        key = state['settings']['bindings']['default']
        self.assertNotIn('images', state['items'][0])
        self.assertEqual(self.request('GET', base+'?id='+key)[1]['pet'], pet)
        self.assertEqual(self.request('GET', base+'?id='+key)[1]['expressions'], [])
        self.assertEqual(self.request('GET', base+'/expression?id='+key+'&expression=../bad')[0], 400)
        self.assertEqual(self.request('POST', base, {'autoExpressions': 'no'})[0], 400)
        self.assertFalse(self.request('POST', base, {'autoExpressions': False})[1]['settings']['autoExpressions'])
        self.assertEqual(self.request('POST', base, {'autoExpressions': True})[1], state)
        for bad in [{'x':True}, {'y':1.01}, {'size':-100}, {'enabled':'no'}, {'scope':'bad'},
                    {'remove':key}, {'scope':'claude', 'pet':dict(pet, images={'idle':'file:///test'})}]:
            self.assertEqual(self.request('POST', base, bad)[0], 400)
            self.assertEqual(self.request('GET', base)[1], state)
        code, extra = self.request('POST', base, {'scope':'claude','id':key})
        self.assertEqual(extra['settings']['bindings'], {'default':key, 'claude':key})
        self.request('POST', base, {'scope':'default','id':''})
        self.assertEqual(self.request('POST', base, {'remove':key})[0], 400)
        self.request('POST', base, {'scope':'claude', 'id':'', 'enabled':False})
        self.assertEqual(self.request('POST', base, {'remove':key})[1], original)
        self.assertEqual(self.request('GET', base+'?id='+key)[0], 400)

    def test_auth_preview_save_remove(self):
        for method, path in [('GET', '/api/theme/catalog'), ('POST', '/api/theme/preview'), ('POST', '/api/theme/remove')]:
            self.assertEqual(self.request(method, path, auth=False)[0], 401)
        original = self.request('GET', '/api/theme')[1]['preference']
        self.assertEqual(self.request('POST', '/api/theme/preview', {'text': '{bad'})[0], 400)
        code, response = self.request('POST', '/api/theme/preview', {'text': json.dumps(DSH)})
        self.assertEqual(code, 200)
        self.assertEqual(original, self.request('GET', '/api/theme')[1]['preference'])
        profile, = response['items']
        code, data = self.request('POST', '/api/theme', {'mode': 'custom', 'new_profile': profile})
        self.assertEqual(code, 200)
        pref = data['preference']
        key = pref['profile']['id']
        self.assertEqual(self.request('GET', '/api/theme/catalog?id='+key)[1]['profile'], pref['profile'])
        self.assertEqual(self.request('GET', '/api/theme/catalog?id=../abc')[0], 400)
        self.assertEqual(self.request('POST', '/api/theme/remove', {'id': key})[0], 400)
        self.assertEqual(self.request('POST', '/api/theme/remove', {'id': 'night'})[0], 400)
        self.assertEqual(self.request('POST', '/api/theme', {'mode': 'custom', 'new_profile': dict(profile, wallpaper='bad')})[0], 400)
        self.assertEqual(self.request('GET', '/api/theme')[1]['preference'], pref)
        self.assertEqual(self.request('POST', '/api/theme', original)[0], 200)
        self.assertEqual(self.request('POST', '/api/theme/remove', {'id': key})[0], 200)
        self.assertEqual(self.request('GET', '/api/theme/catalog?id='+key)[0], 400)


class CliTests(unittest.TestCase):
    setUpClass = classmethod(test_mw_cli.MwCliTests.setUpClass.__func__)
    tearDownClass = classmethod(test_mw_cli.MwCliTests.tearDownClass.__func__)
    mw = test_mw_cli.MwCliTests.mw

    def test_interactive_theme_without_sending_a_message(self):
        path = self.project_dir / 'mint leaves.json'
        path.write_text(json.dumps(dict(DSH, tokens={'--dsw-alias-bg-base': {'light': '#fef', 'dark': '#121'}})), encoding='utf-8')
        def prompt(script):
            code, out, err = self.mw('chat', '-p', self.project['id'], '--provider', 'fixture', '-m', 'fixture-model',
                                     stdin=script + '\n/exit\n')
            self.assertEqual(code, 0, err)
            self.assertNotIn('\x1b', out)
            return out
        out = prompt('/theme\n/theme 3\n/theme import "mint leaves.json"\n/theme import 2 "mint leaves.json"')
        self.assertIn('终端配色 · 星夜', out)
        self.assertIn('请选择其中一套', out)
        self.assertIn('终端配色 · 薄荷 · 深色', out)
        self.assertEqual(ui_theme.terminal(self.data)['colors']['background'], '#112211')
        self.assertEqual(ui_theme.load(self.data), ui_theme.DEFAULT)
        self.assertIn('终端配色 · 默认', prompt('/theme\n/theme default'))
        self.assertEqual(ui_theme.terminal(self.data), {})
        self.assertEqual(self.app.store.chats(self.project['id']), [])


if __name__ == '__main__':
    unittest.main()
