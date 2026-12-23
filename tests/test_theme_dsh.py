"""Offline examples for the DSH theme importer. No plugins or network required."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401
import theme_dsh as dsh


def read(obj):
    return dsh.parse(obj, '', 'example.json')


class DshThemeTests(unittest.TestCase):
    def test_dsh_theme_center_and_snapshot(self):
        theme = {
            'format': 'dsh-theme', 'version': 1, 'id': 'dusk', 'name': '傍晚', 'colorScheme': 'dark',
            'tokens': {
                '--dsw-alias-bg-base': '#170f28', '--dsw-alias-label-primary': '#e5e0e9',
                '--dsw-alias-brand-primary': '#cba8eb', '--dsw-alias-border-l2': 'rgba(50,20,60,.1)',
                '--dsw-specific-bubble': 'var(--dsw-alias-bg-base)',
                '--dsw-specific-sidebar-fill': '#25163f',
            },
            'wallpaper': 'https://example.invalid/wall.jpg',
            'icons': {'send': '<svg onload="alert(1)" />'},
        }
        expected = [{'name': '傍晚', 'source': 'DSH', 'light': False, 'colors': {
            'background': '#170f28', 'foreground': '#e5e0e9', 'accent': '#cba8eb',
            'border': 'rgba(50,20,60,.1)', 'userBackground': '#170f28', 'sidebar': '#25163f'}}]
        self.assertEqual(read(theme), expected)
        self.assertEqual(read({'active': theme, 'themes': []}), expected)

    def test_appearance_gallery_and_raw_overrides(self):
        tokens = {
            '--dsw-alias-bg-base': {'light': '#fff', 'dark': '#111'},
            '--dsw-alias-brand-primary': {'light': '#267545', 'dark': '#60c467'},
        }
        for data in (tokens, {'id': 'mint', 'label': '薄荷', 'tokens': tokens}):
            light, dark = read(data)
            self.assertTrue(light['light'])
            self.assertFalse(dark['light'])
            self.assertEqual(light['colors'], {'background': '#fff', 'accent': '#267545'})
            self.assertEqual(dark['colors'], {'background': '#111', 'accent': '#60c467'})
        self.assertEqual(light['name'], '薄荷 · 浅色')

    def test_civitasv_roles_and_token_priority(self):
        data = {'colorScheme': 'light', 'roles': {
            'bg': '#fff', 'fg': '#222', 'accent': '#57f', 'bgSidebar': '#ddd',
            'bgCode': '#efe', 'warn': '#da1', 'onAccent': '#eee',
        }, 'tokens': {'--dsw-alias-brand-primary': '#68f'}}
        theme, = read(data)
        self.assertEqual(theme['colors'], {
            'background': '#fff', 'foreground': '#222', 'accent': '#68f',
            'sidebar': '#ddd', 'codeBackground': '#efe', 'warning': '#da1', 'accentText': '#eee',
        })

    def test_tui_badge_and_ansi(self):
        data = {'displayName': '杏色', 'base': 'dark-ansi', 'colors': {
            'inputBackground': '#012', 'background': '#999', 'promptBorder': 'ansi256(45)',
            'text': 'ansi:whiteBright', 'accent': 'ansi:redBright', 'selectionBg': '#6789',
        }}
        theme, = read(data)
        self.assertEqual(theme['name'], '杏色')
        self.assertEqual(theme['colors'], {
            'background': '#012', 'foreground': 'ansi:whiteBright', 'border': 'ansi256(45)',
            'accent': 'ansi:redBright', 'selection': '#6789',
        })
        old, = read({'base': 'light', 'colors': {'claude': '#079', 'background': '#048'}})
        self.assertEqual(old['colors'], {'accent': '#079'})
        self.assertTrue(old['light'])

    def test_community_css_modes_aliases_and_untrusted_values(self):
        text = '''
        :root { --ink: #273147 }
        body[data-dsh-theme="sky"] {
            --dsw-alias-label-primary: var(--ink) !important;
            --dsw-alias-bg-base: #f2f6fc;
            --dsw-specific-bubble: url(https://example.invalid/file);
            --dsw-alias-brand-primary: var(--loop); --loop: var(--loop);
        }
        /* body[data-ds-dark-theme] { --dsw-alias-link: #777; } */
        body[data-dsh-theme="sky"][data-ds-dark-theme] {
            --ink: #a2a9c6; --dsw-alias-bg-base: #0c111a;
            --dsw-alias-link: var(--missing, #69f);
        }
        '''
        light, dark = dsh.parse(None, text, 'test.css')
        self.assertEqual(light['name'], 'sky · 浅色')
        self.assertEqual(light['colors'], {'background': '#f2f6fc', 'foreground': '#273147'})
        self.assertEqual(dark['colors'], {'background': '#0c111a', 'foreground': '#a2a9c6', 'link': '#69f'})

    def test_media_and_explicit_light(self):
        text = '''
        body:not([data-ds-dark-theme]) { --dsw-alias-bg-base: #fff }
        @media (prefers-color-scheme: dark) { body { --dsw-alias-bg-base: #000 } }
        '''
        themes = dsh.parse(None, text, 'system.css')
        self.assertEqual([t['light'] for t in themes], [True, False])
        single, = dsh.parse(None, '--dsw-alias-bg-base: #204; --dsw-alias-link: #478;', '')
        self.assertEqual(single['colors'], {'background': '#204', 'link': '#478'})

    def test_theme_packs(self):
        custom = {'light': {'bg': '#fef', 'label': '#323'}, 'dark': {'bg': '#323', 'warn': '#fe4'},
                  'accent': '#eee', 'warn': '#960'}
        theme = {'name': '紫', 'custom': custom}
        pack = {'format': 'dsh-theme-pack', 'themes': [theme]}
        a, b = read(pack)
        self.assertEqual(a['colors']['warning'], '#960')
        self.assertEqual(b['colors']['warning'], '#fe4')
        self.assertEqual(read(theme | {'format': 'dsh-theme-custom'}), [a, b])
        legacy = {'custom': {'lightBg': '#fed', 'darkBg': '#321', 'accent': '#ed7'}}
        self.assertEqual([p['colors']['background'] for p in read(legacy)], ['#fed', '#321'])
        variants = {'nameZh': '灰', 'light': {'bg': '#fff', 'text2': '#767'},
                    'dark': {'bg': '#222', 'text2': '#aaa'}}
        self.assertEqual(len(read({'themes': [variants] * 48})), 96)
        with self.assertRaisesRegex(ValueError, '96'):
            read({'themes': [variants] * 49})

    def test_broken(self):
        for data in (
            {'format': 'dsh-theme', 'version': 2},
            {'colorScheme': 'dark', 'tokens': []},
            {'tokens': {'--dsw-alias-bg-base': {'dark': '#123'}}},
            {'colorScheme': 'night', 'roles': {'bg': '#ddd'}},
            {'tokens': {'--dsw-alias-bg-base': 'url(file:///anything)'}},
            {'base': 'other', 'colors': {'inputBackground': '#000'}},
        ):
            with self.subTest(data=data), self.assertRaises(ValueError):
                read(data)
        with self.assertRaises(ValueError):
            dsh.parse(None, 'body { --dsw-alias-bg-base: #fff;', 'x.css')

    def test_other_formats_are_not_claimed(self):
        for data in (
            {'base': 'dark', 'colors': {'accent': '#111'}},
            {'base': 'light', 'colors': {'userFg': '#111', 'inactive': '#222'}},
            {'colors': {'claude': '#190'}}, {'tokens': {'accent': '#123'}},
            {'id': 'empty', 'overrides': {}}, {'themes': [{'name': 'other'}]},
        ):
            self.assertEqual(read(data), [])
        self.assertEqual(dsh.parse(None, 'const label = "--dsw-alias-bg-base";', 'plugin.js'), [])


if __name__ == '__main__':
    unittest.main()
