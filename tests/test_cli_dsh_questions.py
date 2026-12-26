"""Check the actual MW stdin plug-in against the optional pinned local DSH runtime."""
from pathlib import Path
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401
import cli_dsh


# process.argv[1] selects DSH's module root for the bridge. The harness only
# emits its local question and approval events, never starting an agent or API.
HARNESS = r"""
const bridge = await import(process.argv[2]);
const handlers = {}, agent = {};
await bridge.apply({on: (name, fn) => handlers[name] = fn, provide: () => {}});
handlers['agent/created']({agent});
const result = await handlers['user-questions/request']({agent, questions: [
  {id: 'q1', question: 'Colors?', multiSelect: true, options: [
    {label: 'Red, gold', description: 'a.png'}, {label: 'Blue'}, {label: 'Green'}]},
  {id: 'q2', question: 'Format?', options: [{label: 'PDF'}, {label: 'PNG'}]}
]});
const approval = await handlers['approval/request']({agent, toolName: 'fixture'});
console.log(JSON.stringify({result, approval}));
handlers.dispose();
"""


class DshQuestionTests(unittest.TestCase):
    @unittest.skipUnless(cli_dsh.interactive_available(), 'Requires the optional DSH headless runtime')
    def test_real_plugin_preserves_exact_selections_and_custom_text(self):
        node, entry = cli_dsh.find_dsh()
        proc = cli_dsh.common.JsonProcess([node, '--input-type=module', '-e', HARNESS, entry,
                                          cli_dsh.INPUT_PLUGIN.as_uri()], ROOT, cli_dsh.common.isolated_environment())
        self.addCleanup(proc.close)
        proc.send({'kind': 'start', 'prompt': 'fixture'})

        def receive():
            end = time.monotonic() + 8
            while time.monotonic() < end:
                note = proc.receive(timeout=1)
                self.assertIsNotNone(note)
                if '_idle' not in note:
                    return note
            self.fail('No reply from DSH question plug-in')

        texts = ['Red, gold, Blue, Line1\nLine2', 'PDF', '拒绝']
        for index, text in enumerate(texts):
            prompt = receive()
            self.assertEqual(prompt['type'], 'mw_ask')
            reply = {'kind': 'answer', 'question_id': prompt['id'], 'id': f'a{index}', 'text': text}
            if index == 0:
                self.assertTrue(prompt['multiSelect'])
                self.assertEqual(prompt['rows'][0]['description'], 'a.png')
                reply.update(selections=['Red, gold', 'Blue'], custom='Line1\nLine2')
            elif index == 1:
                self.assertFalse(prompt['multiSelect'])
            else:
                self.assertTrue(prompt['permission'])
            proc.send(reply)
            proc.send(reply)  # A replay must not advance the next question.
            self.assertEqual(receive()['inputId'], reply['id'])
        self.assertEqual(receive(), {'result': {'answers': [
            {'id': 'q1', 'selected': ['Red, gold', 'Blue'], 'custom': 'Line1\nLine2'},
            {'id': 'q2', 'selected': ['PDF']}]}, 'approval': 'rejected'})
