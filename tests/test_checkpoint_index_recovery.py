"""Long checkpoint indexes recover persisted receipts in an isolated SQLite store."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from context_checkpoint import build_checkpoint
from context_state import native_receipts
from store import Store
from tests.test_harness_checkpoint import text_of, trace_for


class CheckpointIndexRecoveryTests(unittest.TestCase):
    def test_all_400_long_ids_are_paged_and_original_results_are_source_bound(self):
        with tempfile.TemporaryDirectory(prefix='checkpoint-index-synthetic-') as folder:
            root = Path(folder)
            directory = root / 'project'
            directory.mkdir()
            store = Store(root / 'data')
            project = store.add_project('Synthetic checkpoint recovery', directory)
            chat = store.create_chat(project['id'], 'fixture', 'model')['id']
            answer = store.add_message(chat, 'assistant', 'Persisted operation receipts', 'fixture', 'model')
            prefix = 'call_' + 'x' * 270 + '_'
            trace = trace_for('chat_completions', count=400, include_notes=False,
                              call_prefix=prefix, message_id=answer['id'])
            original = native_receipts({'trace': trace, 'protocol': 'chat_completions'})
            store.save_tools(answer['id'], original)
            checkpoint = build_checkpoint([], trace, 'chat_completions')[0]
            material = json.loads(text_of(checkpoint))
            index, = material['receipt_indexes']
            self.assertEqual(index['tool_count'], 400)
            arguments = dict(index['read_arguments'])
            chunks = []
            pages = 0
            while True:
                page = store.get_history_evidence(chat, 'fixture', 'model', **arguments)
                self.assertEqual(page['tool_count'], 400)
                self.assertIs(page['tool_index_truncated'], True)
                self.assertEqual(len(page['tools']), 50)
                chunks.append(page['content'])
                pages += 1
                if page['next_offset'] is None:
                    break
                arguments.update(offset=page['next_offset'], expected_sha256=page['source_sha256'])
            self.assertGreater(pages, 1)
            marker = '\n\n[可见工具回执索引；使用 call_id 分页读取具体结果]\n'
            restored = json.loads(''.join(chunks).split(marker, 1)[1])
            self.assertEqual([item['call_id'] for item in restored], [item['call_id'] for item in original])
            self.assertEqual([item['status'] for item in restored], [item['status'] for item in original])
            # Includes old omitted calls, a failed call, a middle call and the
            # latest explicit packet; none require executing the tool again.
            for position in (0, 1, 199, 398, 399):
                call_id = restored[position]['call_id']
                receipt = store.get_history_evidence(chat, 'fixture', 'model', answer['id'], call_id)
                self.assertEqual(receipt['content'], original[position]['result'])
                self.assertIsNone(receipt['next_offset'])
                with self.assertRaises(ValueError):
                    store.get_history_evidence(chat, 'fixture', 'different-model', answer['id'], call_id)
            other = store.create_chat(project['id'], 'fixture', 'model')['id']
            with self.assertRaises(ValueError):
                store.get_history_evidence(other, 'fixture', 'model', **index['read_arguments'])


if __name__ == '__main__':
    unittest.main()
