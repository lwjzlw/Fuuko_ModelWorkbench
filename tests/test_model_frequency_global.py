import tempfile
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: E402,F401  (module folders under src/)
from store import Store

class GlobalModelFrequencyTests(unittest.TestCase):
    def test_cross_project_and_exclusions(self):
        with tempfile.TemporaryDirectory(prefix='mw-frequency-') as tmp:
            root=Path(tmp); store=Store(root/'data'); chats=[]
            for i in range(2):
                path=root/str(i); path.mkdir()
                project=store.add_project('Synthetic '+str(i), path)
                chats.append(store.create_chat(project['id'],'p','m'))
            for chat in chats:
                store.add_message(chat['id'],'user','x','p','m')
                store.add_message(chat['id'],'assistant','','p','m',status='pending')
            store.add_message(chats[0]['id'],'assistant','','p','m',status='error')
            store.add_message(chats[0]['id'],'assistant','import','p','m',origin='runtime')
            store.add_message(chats[0]['id'],'assistant','','q','m',status='cancelled')
            delegated=store.create_chat(project['id'],'p','m',origin='delegation')
            store.add_message(delegated['id'],'assistant','','p','m',status='pending')
            self.assertEqual(store.model_frequencies(),[['p','m',3],['q','m',1]])
            self.assertEqual(Store(root/'data').model_frequencies(),[['p','m',3],['q','m',1]])

    def test_authenticated_endpoint(self):
        import http.client, json, threading, server
        from http.server import ThreadingHTTPServer
        with tempfile.TemporaryDirectory(prefix='mw-frequency-http-') as tmp:
            root=Path(tmp); project_dir=root/'project'; project_dir.mkdir()
            app=server.Workbench(root/'data',worker=Path(__file__))
            project=app.store.add_project('Synthetic',project_dir)
            chat=app.store.create_chat(project['id'],'p','m')
            app.store.add_message(chat['id'],'assistant','','p','m',status='pending')
            httpd=ThreadingHTTPServer(('127.0.0.1',0),server.Handler); httpd.daemon_threads=True; httpd.app=app; app.httpd=httpd
            thread=threading.Thread(target=httpd.serve_forever,daemon=True); thread.start()
            conn=http.client.HTTPConnection('127.0.0.1',httpd.server_port,timeout=5)
            try:
                conn.request('GET','/api/model-frequencies'); response=conn.getresponse()
                self.assertEqual(response.status,401); response.read()
                conn.request('GET','/api/model-frequencies',headers={'X-Workbench-Token':app.token}); response=conn.getresponse()
                self.assertEqual(response.status,200); self.assertEqual(json.loads(response.read()),{'entries':[['p','m',1]]})
            finally:
                conn.close(); httpd.shutdown(); httpd.server_close(); thread.join(timeout=3)
