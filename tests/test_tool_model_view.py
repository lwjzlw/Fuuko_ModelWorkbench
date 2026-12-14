"""Model views omit bookkeeping while preserving decisions and source quotes."""
import copy
import json
import unittest

import mw_paths
from tool_model_view import model_view, result_view


class ToolModelViewTests(unittest.TestCase):
    def test_read_keeps_exact_content_cursor_version_rules_and_unknown_fields(self):
        payload = {'ok': True, 'result': {'path': '甲.txt', 'content': 'a  b\n\t"\\😀',
            'offset': 0, 'next_offset': 32000, 'truncated': True, 'file_size': 64000,
            'file_sha256': 'a' * 64, 'requested_max_bytes': 262144, 'bytes_read': 32000,
            'replacement_characters': 0, 'page_limited': False,
            'applicable_rules': [{'content': 'rule  unchanged', 'truncated': False}],
            'future': {'requested_max_bytes': 1}},
            'evidence': {'message_id': 'm', 'call_id': 'read'}}
        before = copy.deepcopy(payload)
        view = model_view('read_file', payload)
        self.assertEqual(payload, before)
        self.assertEqual(view['evidence'], payload['evidence'])
        removed = {'requested_max_bytes', 'bytes_read', 'replacement_characters', 'page_limited'}
        self.assertEqual(view['result'], {k:v for k,v in payload['result'].items() if k not in removed})
        self.assertEqual(json.loads(json.dumps(view, ensure_ascii=False)), view)

    def test_read_decoding_loss_and_page_limit_remain_visible(self):
        result = {'replacement_characters': 2, 'page_limited': True, 'offset': 32,
                  'next_offset': None, 'truncated': False}
        self.assertEqual(result_view('read_file', result), result)

    def test_write_failure_keeps_backup_and_recovery_warning(self):
        result = {'path':'a.py', 'sha256':'new', 'previous_sha256':'old', 'backup':'copy',
                  'syntax_check':'failed', 'warning':'restore backup'}
        self.assertEqual(result_view('write_file', result), result)
        result['syntax_check'] = 'passed'
        del result['warning']
        self.assertEqual(result_view('edit_file', result),
                         {'path':'a.py', 'sha256':'new', 'syntax_check':'passed'})

    def test_structured_syntax_failure_and_skip_keep_recovery_backup(self):
        for ok in (False, None):
            result = {'path': 'value.json', 'sha256': 'new', 'backup': 'copy',
                      'syntax_check': {'ok': ok, 'message': 'failure or unavailable'}}
            self.assertEqual(result_view('edit_file', result), result)
        result = {'path': 'value.json', 'sha256': 'new', 'backup': 'copy',
                  'syntax_check': {'ok': True, 'message': 'valid'}}
        self.assertNotIn('backup', result_view('edit_file', result))

    def test_command_failure_or_incomplete_capture_is_not_suppressed(self):
        result = {'stdout':'', 'stderr':'failure', 'exit_code':1, 'timed_out':False,
            'truncated':True, 'cancelled':True, 'running':False,
            'launch_context':{'cwd':'elsewhere'}, 'output_archived':False,
            'output_capture':{'complete':False}, 'output_evidence':{'call_id':'launch'}}
        view = result_view('command_session', result)
        self.assertEqual(view, result)  # failures retain even known default bookkeeping

    def test_unknown_plugins_envelopes_and_errors_remain_unchanged(self):
        for name in ('toolbox_call', 'fetch_url', 'history_evidence', None):
            for payload in ({'ok':False, 'error':{'code':'x','message':'failed'}},
                {'ok':True, 'result':{'bytes_read':12, 'stderr':'', 'backup':None}}):
                self.assertIs(model_view(name, payload), payload)


if __name__ == '__main__':
    unittest.main()
