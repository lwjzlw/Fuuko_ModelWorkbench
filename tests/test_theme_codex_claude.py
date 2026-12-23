"""Small, offline examples of Codex and Claude community palette formats."""
import json
from pathlib import Path
import plistlib
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401
from theme_codex_claude import parse


def read(data, filename='sample.json'):
    return parse(data, json.dumps(data), filename)


class CodexThemeTests(unittest.TestCase):
    def test_share_string_and_decoded_formats(self):
        # miniLV/Anthropic-codex-theme, share/claude-desktop-dark.txt
        values = {'accent': '#CA7554', 'ink': '#E8E4DC', 'surface': '#1E1D1B',
                  'fonts': {'ui': 'unused'}, 'contrast': 55, 'opaqueWindows': True,
                  'semanticColors': {'diffAdded': '#7FA84A', 'diffRemoved': '#C37967'}}
        data = {'codeThemeId': 'codex', 'variant': 'dark', 'theme': values}
        text = 'codex-theme-v1:' + json.dumps(data)
        theme, = parse(None, '\ufeff ' + text, 'warm.txt')
        self.assertEqual([theme], parse(data, text, 'warm.txt'))
        self.assertEqual([theme], read(data, 'warm.json'))
        self.assertEqual(theme['name'], 'warm')
        self.assertFalse(theme['light'])
        self.assertEqual(theme['colors'], {'background': '#1E1D1B', 'foreground': '#E8E4DC',
                         'accent': '#CA7554', 'success': '#7FA84A', 'error': '#C37967'})
        self.assertEqual(read(values)[0]['colors'], theme['colors'])

    def test_broken_share(self):
        for text in ('codex-theme-v1:{', 'codex-theme-v1:[]', 'codex-theme-v1:{"theme":null}'):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, 'Codex'):
                parse(None, text, '')

    def test_common_textmate_scopes(self):
        rows = [{'settings': {'background': '#0b0c11', 'foreground': '#ddeeff', 'selection': '#1234'}},
                {'scope': 'keyword, storage.type', 'settings': {'foreground': '#baa'}},
                {'scope': 'comment', 'settings': {'foreground': '#888'}},
                {'scope': 'markup.deleted', 'settings': {'foreground': '#e34'}}]
        xml = plistlib.dumps({'settings': rows, 'name': 'Sky'}).decode()
        theme, = parse(None, xml, '')
        self.assertEqual(theme['name'], 'Sky')
        self.assertEqual(theme['colors']['codeForeground'], '#ddeeff')
        self.assertEqual(theme['colors']['accent'], '#baa')
        self.assertEqual(theme['colors']['muted'], '#888')
        self.assertEqual(theme['colors']['error'], '#e34')
        self.assertEqual([theme], parse(None, xml, 'Sky.tmTheme'))
        self.assertEqual([], parse(None, plistlib.dumps({'Ansi 0 Color': {}}).decode(), 'x.itermcolors'))

    def test_untrusted_or_malformed_plist(self):
        for text in ('<!DOCTYPE plist [<!ENTITY msg SYSTEM "file:///test">]><plist/>',
                     '<!DOCTYPE plist SYSTEM "https://example.org/bad"><plist/>',
                     '<plist><dict>', '<plist><array/></plist>', '<plist><dict/></plist>', 'not XML'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse(None, text, 'sample.tmTheme')

    def test_vscode_and_textmate_defaults(self):
        data = {'name': 'Snow', 'type': 'light', 'include': 'not-followed.json',
                'colors': {'sideBar.background': '#eff', 'editor.background': '#fff',
                           'button.background': '#387490', 'chat.requestBackground': '#fef'},
                'tokenColors': [{'settings': {'background': '#ffa', 'foreground': '#111'}},
                                {'scope': ['comment', 'comment.block'], 'settings': {'foreground': '#666'}}]}
        theme, = read(data)
        self.assertTrue(theme['light'])
        self.assertEqual(theme['colors']['background'], '#fff')
        self.assertEqual(theme['colors']['foreground'], '#111')
        self.assertEqual(theme['colors']['muted'], '#666')
        self.assertEqual(theme['colors']['accent'], '#387490')
        self.assertEqual(theme['colors']['userBackground'], '#fef')

    def test_derived_vscode_theme_uses_name_hint_only(self):
        theme, = read({'name': 'Dark+', 'include': './dark_vs.json', 'tokenColors': [
            {'scope': 'entity.name.function', 'settings': {'foreground': '#dcdcaa'}}]})
        self.assertFalse(theme['light'])
        self.assertEqual(theme['colors'], {'accent': '#dcdcaa'})

    @unittest.skipIf(sys.version_info < (3, 11), 'tomllib requires Python 3.11')
    def test_community_codex_toml(self):
        text = ('name = "Night"\nappearance = "dark"\n[tokens]\nbg_primary = "#101014"\n'
                'fg_primary = "#dedede"\naccent_primary = "#123"\n[targets.codex]\nconfig_patch = "unused"')
        theme, = parse(None, text, 'theme.toml')
        self.assertEqual(theme['colors'], {'background': '#101014', 'foreground': '#dedede', 'accent': '#123'})
        self.assertFalse(theme['light'])
        with self.assertRaises(ValueError):
            parse(None, text + '\n[', '')
        self.assertEqual([], parse(None, '[tokens]\nother = 42', 'theme.toml'))


class ClaudeThemeTests(unittest.TestCase):
    def test_sparse_ansi_and_variants(self):
        theme, = read({'name': 'Summer', 'base': 'light-ansi',
                       'overrides': {'claude': 'ansi:blue', 'text': 'ansi256(225)', 'unknown': 'ignored'}})
        self.assertTrue(theme['light'])
        self.assertEqual(theme['colors'], {'foreground': 'ansi256(225)', 'accent': 'ansi:blue'})
        self.assertFalse(read({'overrides': {'warning': '#fc0'}})[0]['light'])
        with self.assertRaisesRegex(ValueError, 'base'):
            read({'base': 'bad', 'overrides': {'claude': '#abc'}})

    def test_community_cli_and_tweakcc(self):
        # Skynettheone/claude-themes, themes/github/github-dark-default/themes/
        values = {'claude': '#2f81f7', 'text': '#e6edf3', 'inverseText': '#0d1117',
                  'inactive': '#7d8590', 'userMessageBackground': '#171b22', 'composerSidebarBackground': '#010409'}
        theme, = read({'base': 'dark', 'overrides': values})
        self.assertEqual(theme['colors']['background'], '#0d1117')
        self.assertEqual(theme['colors']['sidebar'], '#010409')
        self.assertEqual(theme['colors']['userBackground'], '#171b22')
        tweak, = read({'name': 'Winter', 'colors': {**values, 'background': 'rgb(40,42,54)'}})
        self.assertIn('tweakcc', tweak['source'])
        self.assertEqual(tweak['colors']['background'], 'rgb(40,42,54)')

    def test_legacy_tweakcc_background_badge(self):
        theme, = read({'name': 'Winter', 'colors': {
            'text': 'rgb(255,255,255)', 'inverseText': 'rgb(0,0,0)',
            'background': 'rgb(0,180,200)', 'clawd_background': 'rgb(0,0,0)'}})
        self.assertEqual(theme['colors']['background'], 'rgb(0,0,0)')

    def test_desktop_only_static_palette(self):
        # Skynettheone/claude-themes, themes/github/github-dark-default/hooks/register.ts
        values = {'dark': {'gray-850': '#0d1117', 'gray-900': '#010409', 'gray-50': '#e6edf3',
                           'role-accent-fill': '#2173e9', 'text-git-added': '#3fb950'},
                  'light': {'gray-0': '#fff', 'gray-900': '#1f2328', 'role-accent-fill': '#0073ee'}}
        palette = {'v': 1, 'id': 'github-auto', 'label': 'GitHub', 'inputs': values}
        code = 'const LOOK: ThemeSetArgs = { colors: %s }; throw Error(); $.theme.set(LOOK)'
        results = parse(None, code % json.dumps(palette), 'register.ts')
        self.assertEqual(results, read({'colors': palette}))
        self.assertEqual(results, read(palette))
        dark, light = results
        self.assertEqual([dark['light'], light['light']], [False, True])
        self.assertNotEqual(dark['name'], light['name'])
        self.assertEqual(dark['colors']['sidebar'], '#010409')
        self.assertEqual(light['colors']['foreground'], '#1f2328')
        with self.assertRaises(ValueError):
            parse(None, code % '{ ...computeColors() }', 'register.ts')
        with self.assertRaises(ValueError):
            read({**palette, 'v': 2})
        self.assertEqual([], parse(None, 'const data = {colors: ' + json.dumps(palette) + '}', 'example.ts'))

    def test_other_formats_are_left_to_their_importers(self):
        for data in ({'seeds': {'primary': '#123'}}, {'base': 'dark', 'colors': {'accent': '#222'}},
                     {'base': 'dark', 'overrides': {'bg': '#eee', 'fg': '#222'}},
                     {'light': False, 'overrides': {'text': '#fff'}},
                     {'base': 'dark', 'colors': {'claude': '#123', 'inputBackground': '#333'}},
                     {'tokens': {'--dsw-alias-bg-base': '#fee'}}, {'colors': {'accent': '#222'}}, []):
            with self.subTest(data=data):
                self.assertEqual([], read(data))


if __name__ == '__main__':
    unittest.main()
