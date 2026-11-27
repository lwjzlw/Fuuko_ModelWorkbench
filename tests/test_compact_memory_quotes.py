"""Real shared-memory citation compatibility with compact tool rendering."""
from pathlib import Path
import json
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import memory_settings
import local_settings
import providers
from store import Store
import worker

import native_tools as native
compact = lambda value: json.dumps(value, ensure_ascii=False, separators=(',', ':'))
raw = lambda value: json.dumps(value, ensure_ascii=False)
USER = '{"format": "alpha  beta", "count": 7}'
ENTRYPOINTS = ('memory_write', 'memory_note_write')


class MemoryCompatibility(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mw-compact-memory-')
        self.root = Path(self.temp.name).resolve()
        self.addCleanup(self.temp.cleanup)
        self.workspace = self.root/'project'; self.workspace.mkdir()
        self.data = self.root/'data'
        self.store = Store(self.data)
        memory_settings.update(self.data, {'auto_enabled':False,'semantic_enabled':False})
        (self.data/'plugins.json').write_text(json.dumps({'version':1,'enabled':{
            name:False for name in ('document','spreadsheet','git','web','research')}}),encoding='utf-8')
        for target, name, value in (
            (local_settings, 'tool_services_dir', lambda *a, **k:self.root/'tool-services'),
            (providers, 'get_key', None), (socket, 'create_connection', None), (socket.socket, 'connect', None)):
            guard = patch.object(target, name, side_effect=value if value else AssertionError('Network/credential access prohibited'))
            guard.start(); self.addCleanup(guard.stop)
        project = self.store.add_project('Synthetic receipt memory compatibility', self.workspace)
        chat = self.store.create_chat(project['id'],'fixture','model')
        user = self.store.add_message(chat['id'],'user',USER,provider='fixture',model='model')
        request = {'provider':'fixture','model':'model','workspace':str(self.workspace),
            'data_dir':str(self.data),'run_id':'memory-compact-test','project_id':project['id'],
            'chat_id':chat['id'],'source_message_id':user['id'],'mode':'full',
            'messages':[{'role':'user','content':USER}]}
        self.tools = native.NativeTools(request)
        self.addCleanup(self.tools.close)
        (self.workspace/'fact.txt').write_text('alpha  beta\nconfirmed data',encoding='utf-8')

    def save(self, entry, evidence, *, basis='confirmed_project_fact'):
        args = {'scope':'project','content':'A confirmed synthetic project fact.',
                'reason':'Offline citation compatibility check.','shared_basis':basis,'evidence':evidence}
        if entry == 'memory_note_write':
            args['title'] = 'Synthetic project fact'
        return self.tools.call(entry,args)

    def rejected(self, entry, evidence, *, basis='confirmed_project_fact'):
        with self.assertRaises(native.ToolError) as caught:
            self.save(entry,evidence,basis=basis)
        self.assertEqual(caught.exception.code,'shared_memory_evidence')

    def test_compact_real_read_receipt_saves_both_entries(self):
        result = self.tools.call('read_file',{'path':'fact.txt'})
        evidence = compact({'content':result['content']})[1:-1]
        self.assertIn(evidence,worker.render_tool_payload({'ok':True,'result':result}))
        self.assertNotIn(evidence,self.tools.receipts[-1])
        for entry in ENTRYPOINTS:
            with self.subTest(entry=entry):
                saved=self.save(entry,evidence)
                self.assertEqual(saved['scope'],'project')
                if entry == 'memory_write':
                    self.assertIn('confirmed synthetic project fact',self.store.memories(self.tools.project_id,'fixture','model')['project'])

    def test_old_real_read_receipt_saves_both_entries(self):
        result = self.tools.call('read_file',{'path':'fact.txt'})
        evidence = raw({'content':result['content']})[1:-1]
        for entry in ENTRYPOINTS:
            with self.subTest(entry=entry):
                self.assertEqual(self.save(entry,evidence)['scope'],'project')

    def test_model_view_quote_spanning_omitted_read_metadata_is_supported(self):
        result = self.tools.call('read_file',{'path':'fact.txt'})
        from tool_model_view import result_view
        view = result_view('read_file', result)
        evidence = compact(view)
        self.assertNotEqual(evidence, compact(result))
        for entry in ENTRYPOINTS:
            with self.subTest(entry=entry):
                self.assertEqual(self.save(entry,evidence)['scope'],'project')
        self.assertEqual(self.tools.receipts[-1], raw(result))

    def test_content_whitespace_is_not_normalized(self):
        self.tools.call('read_file',{'path':'fact.txt'})
        evidence = compact({'content':'alpha beta\nconfirmed data'})[1:-1]
        for entry in ENTRYPOINTS:
            with self.subTest(entry=entry): self.rejected(entry,evidence)

    def test_user_request_quote_stays_exact_for_both_entries(self):
        normalized = compact(json.loads(USER))
        for entry in ENTRYPOINTS:
            with self.subTest(entry=entry):
                self.rejected(entry,normalized,basis='explicit_user_request')
                self.assertEqual(self.save(entry,USER,basis='explicit_user_request')['scope'],'project')

    def test_full_100000_character_dict_can_be_compactly_quoted(self):
        value={'marker':'complete boundary','padding':''}
        value['padding']='x'*(100000-len(raw(value)))
        self.assertEqual(len(raw(value)),100000)
        self.tools.remember_receipt('search_text',value)
        self.assertEqual(len(self.tools.receipts[-1]),100000)
        for entry in ENTRYPOINTS:
            with self.subTest(entry=entry):
                self.assertEqual(self.save(entry,'"marker":"complete boundary"')['scope'],'project')

    def test_over_100000_truncated_dict_does_not_gain_compact_citations(self):
        value={'marker':'complete boundary','padding':''}
        value['padding']='x'*(100001-len(raw(value)))
        self.tools.remember_receipt('search_text',value)
        self.assertEqual(len(self.tools.receipts[-1]),100000)
        with self.assertRaises(ValueError): json.loads(self.tools.receipts[-1])
        for entry in ENTRYPOINTS:
            with self.subTest(entry=entry):
                self.rejected(entry,'"marker":"complete boundary"')
                self.assertEqual(self.save(entry,'"marker": "complete boundary"')['scope'],'project')

    def test_non_dict_receipt_does_not_gain_compact_citations(self):
        value=[{'marker':'list-only fact','padding':'a  b'}]
        self.tools.remember_receipt('run_command',value)
        for entry in ENTRYPOINTS:
            with self.subTest(entry=entry): self.rejected(entry,compact(value))

    def test_duplicate_json_keys_do_not_gain_derived_citations(self):
        value={1:'earlier value','1':'later value','marker':'ambiguous source'}
        self.tools.remember_receipt('run_command',value)
        for entry in ENTRYPOINTS:
            with self.subTest(entry=entry): self.rejected(entry,compact(json.loads(raw(value))))

    def test_existing_codec_nonfinite_neighbor_does_not_hide_a_literal_field(self):
        value={'marker':'nonfinite neighbor fact','future':float('nan')}
        self.tools.remember_receipt('run_command',value)
        evidence='"marker":"nonfinite neighbor fact"'
        self.assertIn(evidence,worker.render_tool_payload({'ok':True,'result':value}))
        for entry in ENTRYPOINTS:
            with self.subTest(entry=entry):
                self.assertEqual(self.save(entry,evidence)['scope'],'project')
        self.assertIn('NaN',self.tools.receipts[-1])

    def test_receipt_limit_and_allowed_native_sources_do_not_expand(self):
        for index in range(15): self.tools.remember_receipt('search_text',{'index':index})
        self.assertEqual(len(self.tools.receipts),12)
        self.assertEqual([json.loads(s)['index'] for s in self.tools.receipts],list(range(3,15)))
        before=list(self.tools.receipts)
        for name in ('write_file','edit_file','fetch_url','task_state_read','memory_read'):
            self.tools.remember_receipt(name,{'marker':'not eligible local evidence'})
        self.assertEqual(self.tools.receipts,before)
        self.rejected('memory_write','"marker":"not eligible local evidence"')

    def test_local_document_plugin_compact_receipt_matches_without_double_storage(self):
        spec={'name':'synthetic_document','parameters':{'type':'object','properties':{},'required':[]}}
        self.tools.plugins.bindings={'synthetic_document':('document',None,spec)}
        value={'marker':'local document fact','body':'keep  these spaces'}
        with patch.object(self.tools.plugins,'call',return_value=value):
            self.assertEqual(self.tools.call('synthetic_document',{}),value)
        before=list(self.tools.receipts)
        for entry in ENTRYPOINTS:
            with self.subTest(entry=entry): self.assertEqual(self.save(entry,compact(value))['scope'],'project')
        self.assertEqual(self.tools.receipts,before)

    def test_nonlocal_plugin_does_not_gain_receipt_eligibility(self):
        spec={'name':'synthetic_web','parameters':{'type':'object','properties':{},'required':[]}}
        self.tools.plugins.bindings={'synthetic_web':('web',None,spec)}
        value={'marker':'web plugin fact'}
        with patch.object(self.tools.plugins,'call',return_value=value): self.tools.call('synthetic_web',{})
        self.assertEqual(self.tools.receipts,[])
        for entry in ENTRYPOINTS:
            with self.subTest(entry=entry): self.rejected(entry,compact(value))


if __name__ == '__main__':
    unittest.main()
