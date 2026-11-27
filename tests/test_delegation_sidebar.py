"""Delegated child chats stay inside the parent conversation, not the sidebar list."""
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode
import http.client
import json
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import server
from delegation import checked_arguments


class DelegationSidebarTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='mw-delegation-sidebar-')
        root = Path(self.temporary.name)
        project_dir = root/'project'; project_dir.mkdir()
        self.app = server.Workbench(root/'data', worker=Path(__file__))
        self.project = self.app.store.add_project('Synthetic', project_dir)
        self.parent = self.app.store.create_chat(self.project['id'], 'fixture', 'model-a', title='父对话')
        reply = self.app.store.add_message(self.parent['id'], 'assistant', '父回复', 'fixture', 'model-a')
        record, _ = self.app.delegations.store.prepare(
            {'run_id':'synthetic-parent','chat_id':self.parent['id'],'project_id':self.project['id'],
             'message_id':reply['id'],'provider':'fixture','model':'model-a','mode':'full','depth':0,
             'max_steps':40,'current_step':1,'endpoint_fingerprint':'synthetic'},
            'call-1', checked_arguments({'task':'检查材料','context':'X','max_steps':3}))
        self.child = self.app.store.create_chat(self.project['id'], 'fixture', 'model-a', title='子任务 · 检查材料', origin='delegation')
        self.app.store.add_message(self.child['id'], 'user', '父任务委派', 'fixture', 'model-a')
        message = self.app.store.add_message(self.child['id'], 'assistant', '子结果', 'fixture', 'model-a')
        self.app.delegations.store.attach(record['id'], record['generation'],
                                          {'run_id':record['child_run_id'],'chat_id':self.child['id'],'message_id':message['id']})
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.daemon_threads = True; self.httpd.app = self.app; self.app.httpd = self.httpd
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True); self.thread.start()

    def tearDown(self):
        self.httpd.shutdown(); self.httpd.server_close(); self.thread.join(timeout=3)
        self.temporary.cleanup()

    def get(self, path):
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=10)
        try:
            connection.request('GET', path, headers={'X-Workbench-Token': self.app.token})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_sidebar_list_omits_delegated_child_chats(self):
        code, data = self.get('/api/chats?'+urlencode({'project_id':self.project['id']}))
        self.assertEqual(code, 200)
        ids = [chat['id'] for chat in data['chats']]
        self.assertIn(self.parent['id'], ids)
        self.assertNotIn(self.child['id'], ids)
        # The child archive itself is still directly readable and linked to its parent.
        code, data = self.get('/api/chat?'+urlencode({'id':self.child['id']}))
        self.assertEqual(code, 200)
        self.assertEqual(data['chat']['parent_delegation']['parent_chat_id'], self.parent['id'])

    def test_delegations_endpoint_lists_children_for_parent(self):
        code, data = self.get('/api/delegations?'+urlencode({'chat_id':self.parent['id']}))
        self.assertEqual(code, 200)
        self.assertEqual([row['child_chat_id'] for row in data['delegations']], [self.child['id']])
        code, data = self.get('/api/delegations?'+urlencode({'chat_id':self.child['id']}))
        self.assertEqual(code, 200)
        self.assertEqual(data['delegations'], [])


if __name__ == '__main__':
    unittest.main()
