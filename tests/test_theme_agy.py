"""Synthetic palettes only, with no user settings or terminal required."""
import json
from pathlib import Path
import plistlib
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401
import theme_agy
import theme_import


def native(obj):
    return theme_agy.parse(obj, json.dumps(obj), 'Cloud.json')


class NativeTests(unittest.TestCase):
    def test_app_seeds(self):
        item, = native({'id': 'snow', 'label': '雪', 'mode': 'Light', 'seeds': {
            'background': '#fff', 'foreground': '#234', 'primary': '#457',
            'primaryForeground': '#fed', 'sidebar': '#f0f0f0', 'card': '#abc',
            'border': '#12345678', 'cardBorder': '#123', 'link': '#456',
            'success': '#360', 'warning': '#640', 'error': '#a30', 'codeForeground': '#000',
            'ignored': 'unused'}})
        self.assertEqual(item['name'], '雪')
        self.assertTrue(item['light'])
        self.assertEqual(item['colors'], {
            'background': '#fff', 'foreground': '#234', 'accent': '#457',
            'accentText': '#fed', 'sidebar': '#f0f0f0', 'surface': '#abc',
            'border': '#12345678', 'link': '#456', 'success': '#360',
            'warning': '#640', 'error': '#a30', 'codeForeground': '#000'})

    def test_wallpaper_is_only_a_basename_hint(self):
        item, = native({'seeds': {'primary': '#b9c'}, 'wallpapers': {
            'chat': {'src': 'assets/雨夜.webp', 'opacity': .18},
            'home': {'src': 'assets/home.png'}}})
        self.assertEqual(item['wallpaperHint'], '雨夜.webp')
        self.assertEqual(item['opacity'], .18)
        self.assertNotIn('wallpaper', item)
        for path in ('https://example.test/no.png', '/out.png', '../out.png', 'C:/out.png',
                     'assets/../out.jpg', r'\\example\share\file.png', 'bad.html'):
            with self.subTest(path=path):
                item, = native({'seeds': {'primary': '#123'}, 'wallpapers': {'chat': {'src': path}}})
                self.assertNotIn('wallpaperHint', item)

    def test_cli_sparse_base_and_clear(self):
        item, = native({'name': 'Night', 'base': 'Tokyo Night', 'paintScreen': False,
                        'colors': {'accent': '#ffeeaa', 'userFg': '#ff9', 'fg': 'none'},
                        'code': {'variable': '#dda', 'comment': '#bbc'}})
        self.assertFalse(item['light'])
        self.assertEqual(item['source'], 'Antigravity CLI')
        self.assertEqual(item['colors'], {'background': '#1a1b26', 'accent': '#ffeeaa',
                                          'userForeground': '#ff9', 'codeForeground': '#dda'})
        light, = native({'base': 'solarized light'})
        self.assertTrue(light['light'])
        self.assertEqual(light['name'], 'Cloud')

    def test_cli_role_aliases_preserve_raw_values(self):
        item, = native({'overrides': {
            'Background': '#dca', 'te-xt': '#456', 'PRIMARY': 'ansi:green',
            'Border': '#321', 'agent': 'ansi256(123)', 'warning': '200',
            'error_FG': '#903', 'link fg': 'rgb(1,2,3)', 'mutedFg': '#579',
            'user': '#34a', 'hover-bg': '#7af'}})
        self.assertEqual(item['colors'], {
            'background': '#dca', 'foreground': '#456', 'accent': 'ansi:green',
            'border': '#321', 'success': 'ansi256(123)', 'warning': '200',
            'error': '#903', 'link': 'rgb(1,2,3)', 'muted': '#579',
            'userForeground': '#34a', 'selection': '#7af'})

    def test_shared_preview_does_not_confuse_native_formats(self):
        for label, raw in (
                ('Antigravity CLI', '{"base":"dark","colors":{"accent":"#fc6"}}'),
                ('Antigravity CLI', '{"base":"light","overrides":{"user_fg":"ansi256(14)"}}'),
                ('Antigravity App', '{"mode":"light",/*custom*/"seeds":{"primary":"#23a",},}'),
                ('Claude Code', '{"base":"dark","overrides":{"claude":"#fc6"}}')):
            with self.subTest(label=label):
                item, = theme_import.preview(raw)
                self.assertEqual(item['source'], label)
                for value in item['colors'].values():
                    self.assertRegex(value, '^#[a-f0-9]{6}$')

    def test_terminal_input_normalized_without_loading_assets(self):
        item, = theme_import.preview(json.dumps({
            'light': False, 'base': 'terminal',
            'colors': {'user-FG': 'ansi256(14)', 'errorFg': 'ansi:red',
                       'bg': 'rgb(17, 17, 17)', 'linkFg': 'url(unused)'}}))
        self.assertEqual(item['colors']['userForeground'], '#00ffff')
        self.assertEqual(item['colors']['background'], '#111111')
        self.assertEqual(item['colors']['error'], '#800000')
        self.assertNotIn('link', item['colors'])

    def test_not_an_antigravity_theme(self):
        for obj in ([], {'theme': 'dark'}, {'base': {}}, {'name': 'Claude', 'base': 'dark',
                   'overrides': {'claude': '#000', 'text': '#fff'}}, {'overrides': {'text': '#000'}},
                   {'colors': {'editor.background': '#ccc'}}, {'base': 'dark',
                   'colors': {'inputBackground': '#ccc', 'accent': '#34f'}}):
            with self.subTest(obj=obj):
                self.assertEqual(native(obj), [])

    def test_invalid_native_structures(self):
        for obj in ({'seeds': []}, {'seeds': {}}, {'base': 'absent', 'colors': {'accent': '#eee'}},
                    {'colors': 'bad'}, {'colors': {'bg': ['#999']}},
                    {'colors': {'bg': '#fff'}, 'light': 0}, {'base': 'dark', 'code': 5}):
            with self.subTest(obj=obj), self.assertRaises(ValueError):
                native(obj)


class SharedFormatsTests(unittest.TestCase):
    def test_base16_classic_and_tinted_schemes(self):
        palette = {f'base{i:02X}': f'{i:06x}' for i in range(24)}
        item, = native({'scheme': 'Early', **dict(list(palette.items())[:16])})
        self.assertEqual((item['source'], item['name']), ('Base16', 'Early'))
        text = 'name: "Sea"\nvariant: dark\npalette:\n' + ''.join(
            f'  {key}: "#{v}" # comment\n' for key, v in palette.items())
        item, = theme_agy.parse(None, text, 'sky.yaml')
        self.assertEqual((item['source'], item['name']), ('Base24', 'Sea'))
        self.assertFalse(item['light'])
        self.assertEqual(item['colors']['foreground'], '#000005')
        self.assertEqual(item['colors']['accent'], '#00000d')
        with self.assertRaises(ValueError):
            theme_agy.parse(None, 'base00: abcdef', 'bad.yml')
        with self.assertRaises(ValueError):
            native({'palette': dict(palette, base0F='!include')})

    def test_ghostty(self):
        text = ('background = #212121\nforeground = ffffff\npalette = 4=#5555ff\n'
                'palette = 1=#ffaa66\nselection-background = 123456\ncommand = unused')
        item, = theme_agy.parse(None, text, 'Mist')
        self.assertEqual(item['name'], 'Mist')
        self.assertEqual(item['colors'], {'background': '#212121', 'foreground': '#ffffff', 'link': '#5555ff',
                                          'accent': '#5555ff', 'selection': '#123456', 'error': '#ffaa66'})
        with self.assertRaises(ValueError):
            theme_agy.parse(None, 'palette = 300=abc123', 'bad.conf')
        self.assertEqual(theme_agy.parse(None, 'font-size = 18', 'other.conf'), [])

    def test_windows_terminal(self):
        spec = {'name': 'Ice', 'background': '#223344', 'foreground': '#eeeeee', 'blue': '#328fea'}
        item, = native(spec)
        self.assertEqual(item['source'], 'Windows Terminal')
        self.assertEqual(item['colors']['accent'], '#328fea')
        self.assertEqual(native({'schemes': [spec, dict(spec, name='Sky')]})[1]['name'], 'Sky')

    def test_iterm_xml(self):
        rgb = {'Red Component': 1, 'Green Component': .5, 'Blue Component': 0}
        text = plistlib.dumps({'Background Color': rgb, 'Ansi 4 Color': rgb}).decode()
        item, = theme_agy.parse(None, text, 'Peach.itermcolors')
        self.assertEqual(item['colors'], {'background': '#ff8000', 'accent': '#ff8000', 'link': '#ff8000'})
        self.assertEqual(theme_agy.parse(None, text, '')[0]['source'], 'iTerm2')
        with self.assertRaises(ValueError):
            theme_agy.parse(None, text.replace('0.5', 'nan'), 'bad.itermcolors')

    def test_plist_rejects_xml_declarations_and_bad_structures(self):
        for text in ('<!DOCTYPE plist SYSTEM "file:///example"><plist/>',
                     '<!DOCTYPE plist [<!ENTITY x "example">]><plist/>',
                     '<plist><dict>', '<plist><array/></plist>', 'bplist00', '\0'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                theme_agy.parse(None, text, 'bad.itermcolors')
        self.assertEqual(theme_agy.parse(None, '<plist version="1.0"><dict/></plist>', 'tm.tmTheme'), [])


if __name__ == '__main__':
    unittest.main()
