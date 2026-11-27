"""Read the shipped video-reading skill through the actual shared tool entry."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401
import local_settings  # noqa: E402
import mw_toolbox  # noqa: E402
from native_tools import NativeTools  # noqa: E402


class BilibiliSkillTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-bilibili-skill-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.data = self.root/'data'
        self.workspace = self.root/'project'
        self.workspace.mkdir()
        self.enterContext(patch.object(local_settings, 'tool_services_dir', return_value=self.root/'services'))

    def test_toolbox_discovers_skill_and_reads_same_versioned_reference_files(self):
        native = NativeTools({'mode':'full', 'workspace':str(self.workspace), 'data_dir':str(self.data),
            'project_id':'', 'run_id':'fixture-skill', 'provider':'fixture', 'model':'fixture', 'messages':[]},
            toolbox_only=True)
        self.addCleanup(native.close)
        before = native.schemas
        skill_id = 'builtin:bilibili-video-reading'
        for query in ('B站', 'B站 视频阅读', 'bilibili', '视频 总结 字幕 抽帧'):
            hits = native.call('toolbox', {'action':'search', 'query':query})['skills']
            self.assertIn(skill_id, {row['skill'] for row in hits}, query)
        skill = native.call('toolbox_call', {'tool':'skill_read', 'arguments':{'id':skill_id}})['result']
        source = ROOT/'skills/bilibili-video-reading/SKILL.md'
        self.assertEqual(skill['content'], source.read_text(encoding='utf-8'))
        self.assertEqual(skill['sha256'], hashlib.sha256(source.read_bytes()).hexdigest())
        self.assertFalse(skill['truncated'])
        for reference in ('references/tool-recipes.md', 'references/community.md'):
            result = native.call('toolbox_call', {'tool':'skill_read',
                'arguments':{'id':skill_id, 'reference':reference}})['result']
            original = ROOT/'skills/bilibili-video-reading'/reference
            self.assertEqual(result['content'], original.read_text(encoding='utf-8'))
            self.assertEqual(result['sha256'], hashlib.sha256(original.read_bytes()).hexdigest())
        self.assertEqual(native.schemas, before)

    def test_independent_cli_finds_and_reads_builtin_without_running_backend(self):
        env = dict(os.environ, MW_DATA_DIR=str(self.data), PYTHONDONTWRITEBYTECODE='1')
        env.pop(mw_toolbox.ENV, None)
        def run(*args, stdin=None):
            reply = subprocess.run([sys.executable, '-B', '-X', 'utf8', str(ROOT/'mw.py'),
                'tool', *args, '--json', '--no-start'], cwd=self.workspace, env=env,
                input=stdin, capture_output=True, timeout=30)
            self.assertEqual(reply.returncode, 0, reply.stdout.decode('utf-8', 'replace') +
                             reply.stderr.decode('utf-8', 'replace'))
            return json.loads(reply.stdout.decode('utf-8'))
        found = run('search', 'B站')
        item = next(row for row in found['skills'] if row['skill']=='builtin:bilibili-video-reading')
        read = run('call', 'skill_read', '--input', '-', stdin=json.dumps(item['read']['stdin']).encode())
        self.assertEqual(read['result']['id'], item['skill'])
        self.assertEqual(read['result']['content'], (ROOT/'skills/bilibili-video-reading/SKILL.md').read_text(encoding='utf-8'))
        self.assertFalse((self.data/'workbench.sqlite3').exists())
        self.assertFalse((self.data/'session.json').exists())


if __name__ == '__main__':
    unittest.main()
