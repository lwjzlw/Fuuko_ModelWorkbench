"""Independent CLI entry with a real subprocess, synthetic inputs and no live backend."""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import mw_toolbox


class StandaloneToolboxTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='mw-tool-entry-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.workspace = self.root / '项目'
        self.workspace.mkdir()
        self.data = self.root / 'isolated-data'
        self.env = dict(os.environ, MW_DATA_DIR=str(self.data), PYTHONDONTWRITEBYTECODE='1')
        self.env.pop(mw_toolbox.ENV, None)

    def invoke(self, *arguments, stdin=None, context=None, success=True):
        env = self.env.copy()
        if context is not None:
            env[mw_toolbox.ENV] = context
        run = subprocess.run([sys.executable, '-B', '-X', 'utf8', str(ROOT/'mw.py'),
                              'tool', *arguments, '--json', '--no-start'], cwd=self.workspace, env=env,
                             input=stdin, capture_output=True, timeout=30)
        output = run.stdout.decode('utf-8')
        if success:
            self.assertEqual(run.returncode, 0, output + run.stderr.decode('utf-8', 'replace'))
        else:
            self.assertNotEqual(run.returncode, 0, output)
        return json.loads(output)

    def test_discovery_and_unicode_stdin_without_creating_backend_db(self):
        (self.workspace/'样例.csv').write_text('姓名,说明\n苹果,含有空格 A\n', encoding='utf-8')
        match = self.invoke('search', '表格')
        self.assertIn('table_read', [row['tool'] for row in match['matches']])
        description = self.invoke('describe', 'table_read')
        self.assertIn('path', description['parameters']['properties'])
        self.assertIn('table_read', description['call']['argv'])
        args = json.dumps({'path': '样例.csv'}, ensure_ascii=False).encode('utf-8-sig')
        reply = self.invoke('call', 'table_read', '--input', '-', stdin=args)
        self.assertEqual((reply['pack'], reply['tool']), ('spreadsheet', 'table_read'))
        self.assertIn('含有空格 A', json.dumps(reply['result'], ensure_ascii=False))
        self.assertFalse((self.data/'workbench.sqlite3').exists())
        self.assertFalse((self.data/'session.json').exists())

    def test_switch_is_checked_on_the_next_standalone_process(self):
        self.assertIn('table_read', [item['name'] for item in self.invoke('list', 'spreadsheet')['tools']])
        self.data.mkdir(exist_ok=True)
        (self.data/'plugins.json').write_text(json.dumps({'version':1,'enabled':{'spreadsheet':False}}), encoding='utf-8')
        diagnostic = self.invoke('doctor', 'spreadsheet')
        self.assertFalse(diagnostic['packs'][0]['enabled'])
        denied = self.invoke('call', 'table_read', '--args', '{"path":"not-touched.csv"}', success=False)
        self.assertEqual(denied['code'], 'toolbox_unknown')

    def test_cli_can_open_a_discovered_project_skill_and_its_reference(self):
        skill = self.workspace / '.agents/skills/receipt-example'
        (skill/'references').mkdir(parents=True)
        (skill/'SKILL.md').write_text('---\nname: receipt-example\ndescription: FlamingoFixture\n---\n'
                                     'Read references/check.md', encoding='utf8')
        (skill/'references/check.md').write_text('reference-only-answer', encoding='utf8')
        hit, = self.invoke('search', 'FlamingoFixture')['skills']
        step = hit['read']
        self.assertEqual(step['argv'][:2], ['mw','tool'])
        self.assertEqual(step['argv'][-1], '--json')
        def read(arguments):
            return self.invoke(*step['argv'][2:-1], stdin=json.dumps(arguments).encode())['result']
        self.assertIn('references/check.md', read(step['stdin'])['content'])
        self.assertEqual(read({**step['stdin'], 'reference':'references/check.md'})['content'], 'reference-only-answer')

    def test_hosted_modes_bind_workspace_and_restrict_reads_including_parameter_files(self):
        request = {'data_dir': str(self.data), 'workspace': str(self.workspace), 'mode': 'full'}
        context = mw_toolbox.context_value(request, {'full_mode':'plan'})
        denied = self.invoke('describe','web_read',context=context,success=False)
        self.assertEqual(denied['code'], 'toolbox_unknown')
        self.invoke('list','--mode','full',context=context,success=False)
        self.invoke('list','--workspace',str(self.root),context=context,success=False)
        self.invoke('list',context=mw_toolbox.context_value({**request,'mode':'chat'}),success=False)
        (self.workspace/'local.csv').write_text('a,b\n1,2',encoding='utf-8')
        outside = self.root/'outside.json'
        outside.write_text('{"path":"local.csv"}',encoding='utf-8')
        denied = self.invoke('call','table_read','--input',str(outside),context=context,success=False)
        self.assertEqual(denied['code'], 'scope')

    def test_plan_reads_from_development_copy(self):
        original = self.root / 'original'
        original.mkdir()
        (original / 'numbers.csv').write_text('value\noriginal_only\n', encoding='utf-8')
        (self.workspace / 'numbers.csv').write_text('value\ncopy_only\n', encoding='utf-8')
        request = {'data_dir': str(self.data), 'workspace': str(self.workspace), 'mode': 'full',
                   'dev_copy': {'origins': [str(original)], 'copy': str(self.workspace), 'shared_root': str(self.root)}}
        context = mw_toolbox.context_value(request, {'full_mode': 'plan'})
        self.invoke('search', 'table_read', context=context)
        reply = self.invoke('call', 'table_read', '--args', '{"path":"numbers.csv"}', context=context)
        self.assertIn('copy_only', json.dumps(reply['result']))
        self.assertNotIn('original_only', json.dumps(reply['result']))
        self.invoke('list', '--workspace', str(original), context=context, success=False)
        self.invoke('list', '--mode', 'full', context=context, success=False)

    def test_unsaved_image_returns_usable_bytes_and_saved_image_returns_file(self):
        png = bytes.fromhex('89504e470d0a1a0a0000000d4948445200000001000000010806000000'
                            '1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082')
        (self.workspace/'dot.png').write_bytes(png)
        response = self.invoke('call','view_image','--args','{"path":"dot.png"}')
        image = response['images'][0]
        self.assertEqual(image['mime'], 'image/png')
        self.assertEqual(base64.b64decode(image['data'],validate=True), png)
        saved = self.invoke('call','view_image','--args','{"path":"dot.png","save_to":"copy.png"}')
        self.assertNotIn('images',saved)
        self.assertEqual(Path(saved['result']['saved']).read_bytes(), png)

    def test_rule_acknowledgement_is_bound_to_the_actual_version(self):
        score = self.invoke('call','music_score_example')['result']
        dest = self.workspace/'out'
        dest.mkdir()
        rules = dest/'AGENTS.md'
        rules.write_text('fixture v1',encoding='utf-8')
        old_digest = hashlib.sha256(rules.read_bytes()).hexdigest()
        arguments = json.dumps({'score':score,'out_dir':'out/bundle','reaper':False},ensure_ascii=False)
        params = self.workspace/'score.json'
        params.write_text(arguments,encoding='utf-8-sig')
        call = ('call','music_score_build','--input',str(params))
        self.assertEqual(self.invoke(*call,success=False)['code'],'rules_unseen')
        rules.write_text('fixture v2',encoding='utf-8')
        self.assertEqual(self.invoke(*call,'--seen-rule',str(rules),old_digest,success=False)['code'],'rules_unseen')
        self.assertFalse((dest/'bundle').exists())
        self.invoke(*call,'--seen-rule',str(rules),hashlib.sha256(rules.read_bytes()).hexdigest())
        self.assertTrue((dest/'bundle/song.mid').read_bytes().startswith(b'MThd'))


if __name__ == '__main__':
    unittest.main()
