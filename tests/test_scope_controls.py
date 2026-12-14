"""Scope input contracts: no model, no real provider, isolated service store."""
import tempfile
import unittest
from unittest.mock import Mock, patch

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from delegation import DelegationError, DelegationService, checked_arguments, task_package


class ScopeControlTests(unittest.TestCase):
    def test_all_ascii_controls_refused_before_whitespace_normalization(self):
        for code in (*range(32),127):
            for text in ('part'+chr(code)+'file.py',chr(code)+'file.py','file.py'+chr(code),chr(code)):
                with self.subTest(code=code,position=repr(text)):
                    with self.assertRaises(DelegationError) as caught:
                        checked_arguments({'task':'Synthetic task','scope':[text]})
                    self.assertEqual(caught.exception.code,'arguments')
                    self.assertIn('控制字符',str(caught.exception))
                    self.assertIn('项目相对路径和正斜线',str(caught.exception))
                    self.assertNotIn(text,str(caught.exception))

    def test_service_rejects_control_before_reservation_or_child_start(self):
        parent={'run_id':'parent','chat_id':'chat','project_id':'project','message_id':'message',
                'provider':'synthetic','model':'fixed','mode':'full','depth':0,
                'max_steps':100,'current_step':1,'endpoint_fingerprint':'fixture'}
        with tempfile.TemporaryDirectory(prefix='mwb-scope-control-') as directory:
            service=DelegationService(directory)
            start,wait,cancel=Mock(),Mock(),Mock()
            with patch.object(service.store,'prepare',wraps=service.store.prepare) as reserve:
                for code in (*range(32),127):
                    with self.subTest(code=code),self.assertRaises(DelegationError):
                        service.run(parent,'scope-'+str(code),{'task':'Synthetic task','scope':['part'+chr(code)+'file.py']},
                                    start_child=start,wait_child=wait,cancel_child=cancel)
                reserve.assert_not_called()
            start.assert_not_called();wait.assert_not_called();cancel.assert_not_called()
            self.assertEqual(service.list_for_chat('chat'),[])

    def test_valid_chinese_spaces_and_both_separator_styles_are_unchanged(self):
        values=['模块/数据 文件.py',r'模块\数据 文件.py','C:/Synthetic Project/模块.py',
                r'C:\Synthetic Project\模块.py',r'\\synthetic-host\share\模块.py',
                '../sibling/module.py','  leading and trailing spaces.py  ']
        result=checked_arguments({'task':'Synthetic task','scope':values})
        self.assertEqual(result['scope'],[value.strip() for value in values])
        package=task_package({'request':result})
        for value in values:self.assertIn('- '+value.strip(),package)

    def test_omitted_empty_and_invalid_shapes_keep_existing_contract(self):
        self.assertNotIn('scope',checked_arguments({'task':'Synthetic task'}))
        self.assertNotIn('scope',checked_arguments({'task':'Synthetic task','scope':None}))
        self.assertEqual(checked_arguments({'task':'Synthetic task','scope':[]})['scope'],[])
        for invalid in ('file.py',[None],[''],['   '],['x'*401],['x']*33):
            with self.subTest(value=invalid),self.assertRaises(DelegationError):
                checked_arguments({'task':'Synthetic task','scope':invalid})


if __name__=='__main__':unittest.main()
