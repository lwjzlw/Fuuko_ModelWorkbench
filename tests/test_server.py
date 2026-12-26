"""Loopback-only HTTP and synthetic worker tests; never uses real model APIs."""
import json
import os
from pathlib import Path
import sys
import time


def fake_worker():
    request = json.load(sys.stdin)
    last = request["messages"][-1]["content"]
    if last == "FAKE_EMPTY":
        print(json.dumps({"type": "result", "text": ""}), flush=True)
    elif last == "FAKE_WORKSPACE":
        print(json.dumps({"type": "result", "text": request["workspace"]}), flush=True)
    elif last == "FAKE_LARGE_EVENT":
        print(json.dumps({"type": "status", "text": "x" * (13 * 1024 * 1024) + "完整"}), flush=True)
        print(json.dumps({"type": "result", "text": "large event consumed"}), flush=True)
    elif last == "FAKE_PROTOCOL_ERROR_HANG":
        print(json.dumps({"type": "native_state", "state": {"provider": "wrong-provider"}}), flush=True)
        time.sleep(30)
    elif last == "FAKE_HANG":
        print(json.dumps({"type": "status", "text": "synthetic wait"}), flush=True)
        time.sleep(30)
    elif last == "FAKE_AGENT_HANDSHAKE":
        print(json.dumps({"type": "status", "text": "synthetic handshake pending"}), flush=True)
        time.sleep(0.2)
        print(json.dumps({"type": "process_group", "pid": 1234567, "distro": "Ubuntu-test", "user": "tester"}), flush=True)
        time.sleep(0.15)
        print(json.dumps({"type": "result", "text": "late result must be ignored"}), flush=True)
    elif last == "FAKE_LARGE":
        print(json.dumps({"type": "result", "text": "x" * 1000001}), flush=True)
    elif last == "FAKE_NATIVE":
        print(json.dumps({"type":"native_state","state":{"provider":request["provider"],"model":request["model"],
              "protocol":"chat_completions","base_url":"https://synthetic.invalid/v1",
              "trace":[{"role":"assistant","content":"native completed","reasoning_content":"PRIVATE_SYNTHETIC_REASONING"}]}}),flush=True)
        print(json.dumps({"type":"result","text":"native completed"}),flush=True)
    elif last == "FAKE_NATIVE_FOLLOWUP":
        print(json.dumps({"type":"result","text":"native_turn_count="+str(len(request.get("native_turns",[])))}),flush=True)
    else:
        print(json.dumps({"type": "result", "text": json.dumps({"messages": request["messages"], "system": request["system"]}), "usage": {"output_tokens": 1}}), flush=True)


if os.environ.get("WORKBENCH_SYNTHETIC_WORKER_TEST") == "1" and __name__ == "__main__":
    fake_worker()
    raise SystemExit(0)

import http.client
import importlib.util
from importlib.machinery import SourceFileLoader
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import tempfile
import threading
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
APP = HERE.parent
sys.path.insert(0, str(APP))
import mw_paths  # noqa: E402,F401  (module folders under src/)
import server
import transport


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="server-synthetic-", dir=HERE)
        self.root = Path(self.temporary.name)
        self.project_dir = self.root / "project"
        self.project_dir.mkdir()
        self.other_dir = self.root / "other-project"
        self.other_dir.mkdir()
        self.app = server.Workbench(self.root / "data", worker=Path(__file__))
        self.project = self.app.store.add_project("synthetic", self.project_dir)
        self.other_project = self.app.store.add_project("other synthetic", self.other_dir)
        self.chat = self.app.store.create_chat(self.project["id"], "claude", "exact-test")
        self.provider_patch = patch.object(transport, "providers", return_value=[{"id": "claude"}, {"id": "grok"}])
        self.provider_patch.start()
        self.env_patch = patch.dict(os.environ, {"WORKBENCH_SYNTHETIC_WORKER_TEST": "1"})
        self.env_patch.start()
        # Open requests in tests never touch real desktop windows.
        raise_patch = patch.object(server.foreground, "raise_later")
        self.raise_later = raise_patch.start()
        self.addCleanup(raise_patch.stop)
        # Launch rate limits have their own tests; the remaining cases use deterministic timing.
        self.app.OPEN_REPEAT_SECONDS = 0
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.httpd.daemon_threads = True
        self.httpd.app = self.app
        self.app.httpd = self.httpd
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        # Reap only children created by this synthetic test instance.
        for run in self.app.runs.values():
            process = run.get("process")
            if process and process.poll() is None:
                process.terminate()
                process.wait(timeout=5)
        deadline = time.monotonic() + 3
        while any(run["status"] == "running" for run in self.app.runs.values()) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)
        self.provider_patch.stop()
        self.env_patch.stop()
        # execute() publishes terminal status before its final memory-index
        # transaction, while still holding this lock. Wait for that transaction
        # before deleting the isolated SQLite directory on Windows.
        with self.app.lock:
            pass
        self.temporary.cleanup()

    def request(self, method, path, body=None, *, auth=True, headers=None, send_body=True):
        fields = {"Content-Type": "application/json"}
        if auth:
            fields["X-Workbench-Token"] = self.app.token
        if headers:
            fields.update(headers)
        raw = json.dumps(body).encode() if body is not None else None
        if not send_body and raw is not None:
            # Require rejection from headers before a body is read. Sending an
            # unread body races the server's early close on Windows (10053).
            fields["Content-Length"] = str(len(raw))
            raw = None
        connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        try:
            connection.request(method, path, raw, fields)
            response = connection.getresponse()
            data = response.read()
            return response.status, json.loads(data)
        finally:
            connection.close()

    def send(self, text, mode="chat"):
        code, data = self.request("POST", "/api/send", {"chat_id": self.chat["id"], "provider": "claude", "model": "exact-test", "mode": mode, "text": text})
        self.assertEqual(code, 200, data)
        return self.app.runs[data["run_id"]]

    def wait_done(self, run, timeout=5):
        end = time.monotonic() + timeout
        while run["status"] == "running" and time.monotonic() < end:
            time.sleep(0.02)
        self.assertNotEqual(run["status"], "running", "run must always reach a terminal state")
        return run["status"]


    def test_logo_served_as_png(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        try:
            connection.request("GET", "/logo.png")
            response = connection.getresponse()
            data = response.read()
        finally:
            connection.close()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Content-Type"), "image/png")
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_vendored_katex_whitelist(self):
        def get(path):
            connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
            try:
                connection.request("GET", path)
                response = connection.getresponse()
                return response.status, response.getheader("Content-Type"), response.read()
            finally:
                connection.close()
        status, mime, data = get("/vendor/katex/katex.min.js")
        self.assertEqual((status, mime), (200, "text/javascript; charset=utf-8"))
        self.assertIn(b"katex", data[:2000].lower())
        self.assertEqual(get("/vendor/katex/katex.min.css")[:2], (200, "text/css; charset=utf-8"))
        self.assertEqual(get("/vendor/katex/fonts/KaTeX_Main-Regular.woff2")[:2], (200, "font/woff2"))
        for path in ("/vendor/katex/LICENSE", "/vendor/katex/../server.py", "/vendor/katex/fonts/../katex.min.js",
                     "/vendor/katex/fonts/KaTeX_Missing.woff2", "/vendor/other.js"):
            self.assertEqual(get(path)[0], 404, path)

    def test_theme_requires_token_and_returns_accent(self):
        self.assertEqual(self.request("GET", "/api/theme", auth=False)[0], 401)
        status, data = self.request("GET", "/api/theme")
        self.assertEqual(status, 200)
        self.assertRegex(data["accent"], r"^#[0-9a-f]{6}$")
        self.assertIn("light", data)
        self.assertEqual(data["preference"], {"mode": "mono", "accent": "#1f1f1f", "background": "#ffffff", "invert": False, "read_size": "standard", "read_font": "system"})

    def test_theme_preference_saved_and_validated(self):
        self.assertEqual(self.request("POST", "/api/theme", {"mode": "custom", "accent": "#C42B1C"}, auth=False, send_body=False)[0], 401)
        status, data = self.request("POST", "/api/theme", {"mode": "custom", "accent": "#C42B1C"})
        self.assertEqual(status, 200)
        self.assertEqual(data["preference"], {"mode": "custom", "accent": "#c42b1c", "background": "#ffffff", "invert": False, "read_size": "standard", "read_font": "system"})
        self.assertEqual(self.request("GET", "/api/theme")[1]["preference"]["accent"], "#c42b1c")
        status, data = self.request("POST", "/api/theme", {"mode": "custom", "accent": "#c42b1c", "background": "#F3EFE6", "invert": True})
        self.assertEqual(status, 200)
        self.assertEqual(data["preference"], {"mode": "custom", "accent": "#c42b1c", "background": "#f3efe6", "invert": True, "read_size": "standard", "read_font": "system"})
        self.assertEqual(self.request("GET", "/api/theme")[1]["preference"]["background"], "#f3efe6")
        # Files saved before background/invert existed still load with defaults.
        (self.app.data_dir / "ui_theme.json").write_text('{"mode": "system", "accent": "#005fb8"}', encoding="utf-8")
        self.assertEqual(self.request("GET", "/api/theme")[1]["preference"],
                         {"mode": "system", "accent": "#005fb8", "background": "#ffffff", "invert": False, "read_size": "standard", "read_font": "system"})
        for bad in ({"mode": "neon"}, {"mode": "custom", "accent": "red"}, {"mode": "custom", "accent": "#12345"},
                    {"mode": "mono", "background": "white"}, {"mode": "mono", "invert": "yes"}):
            self.assertEqual(self.request("POST", "/api/theme", bad)[0], 400, bad)
        self.assertEqual(self.request("GET", "/api/theme")[1]["preference"]["mode"], "system")
        (self.app.data_dir / "ui_theme.json").write_text("{broken", encoding="utf-8")
        self.assertEqual(self.request("GET", "/api/theme")[1]["preference"]["mode"], "mono")

    def test_api_auth_host_and_origin(self):
        self.assertEqual(self.request("GET", "/api/ping", auth=False)[0], 401)
        self.assertEqual(self.request("GET", "/api/ping", headers={"X-Workbench-Token": "wrong"})[0], 401)
        self.assertEqual(self.request("GET", "/api/ping", headers={"Host": "attacker.invalid"})[0], 403)
        self.assertEqual(self.request("GET", "/api/ping", headers={"Origin": "https://attacker.invalid"})[0], 403)
        origin = "http://127.0.0.1:" + str(self.httpd.server_port)
        self.assertEqual(self.request("GET", "/api/ping", headers={"Origin": origin})[0], 200)
        self.assertEqual(self.request("POST", "/api/send", {}, auth=False, send_body=False)[0], 401)
        self.assertEqual(self.request("GET", "/../worker.py", auth=False)[0], 404)

    def test_invalid_content_type_and_body_do_not_mutate(self):
        code, _ = self.request("POST", "/api/projects", {"name": "x", "path": str(self.project_dir)}, headers={"Content-Type": "text/plain"})
        self.assertEqual(code, 400)
        self.assertEqual(self.request("POST", "/api/projects", ["not object"])[0], 400)
        self.assertEqual(len(self.app.store.projects()), 2)

    def test_clean_reference_drive_prefixed_links(self):
        cases = {
            '/D:/Projects/report/main.pdf': 'D:/Projects/report/main.pdf',
            '/c:/Work/a%20b/main.tex:12:3': 'c:/Work/a b/main.tex',
            '/D:/Work/组会 (12月)/README.md#L4': 'D:/Work/组会 (12月)/README.md',
            'file:///D:/Work/a%20b/main.pdf': 'D:/Work/a b/main.pdf',
            '`file://localhost/D:/Work/a%20b/main.pdf#L4`': 'D:/Work/a b/main.pdf',
            '<file://D:/Work/main.pdf>': 'D:/Work/main.pdf',
            'file://server/share/main.pdf': r'\\server\share\main.pdf',
            '/mnt/d/Work/main.pdf': 'D:/Work/main.pdf',
            '//server/share/main.pdf': '//server/share/main.pdf',
            '/docs/main.pdf': '/docs/main.pdf',
            '.': '.',
            '..': '..',
            'D:': 'D:',
        }
        for reference, expected in cases.items():
            with self.subTest(reference=reference):
                self.assertEqual(self.app.clean_reference(reference), expected)

    @unittest.skipUnless(os.name == 'nt', 'Windows drive references')
    def test_local_open_drive_prefixed_markdown_reference(self):
        directory = self.project_dir / '组会 (12月)'
        directory.mkdir()
        target = directory / 'report.txt'
        target.write_text('synthetic', encoding='utf-8')
        reference = '/' + target.as_posix()
        body = {'project_id': self.project['id'], 'path': reference + ':12'}
        with patch.object(os, 'startfile', create=True) as start, patch.object(server.subprocess, 'Popen') as popen:
            self.assertEqual(self.request('POST', '/api/open', body)[0], 200)
            start.assert_called_once_with(str(target.resolve()))
            body['action'] = 'folder'
            self.assertEqual(self.request('POST', '/api/open', body)[0], 200)
            self.assertEqual(popen.call_args.args[0], ['explorer.exe', '/select,', str(target.resolve())])

    def test_local_open_scope_and_execution_types(self):
        inside = self.project_dir / "report.txt"
        inside.write_text("synthetic", encoding="utf-8")
        outside = self.other_dir / "outside.txt"
        outside.write_text("synthetic", encoding="utf-8")
        script = self.project_dir / "never-run.cmd"
        script.write_text("synthetic only", encoding="utf-8")
        program = self.project_dir / "never-run.exe"
        program.write_bytes(b"MZ synthetic")
        (self.project_dir / "src").mkdir()
        nested = self.project_dir / "src" / "app.js"
        nested.write_text("synthetic", encoding="utf-8")
        body = lambda path, **extra: {"project_id": self.project["id"], "path": path, **extra}
        with patch.object(os, "startfile", create=True) as start, patch.object(server.subprocess, "Popen") as popen:
            self.assertEqual(self.request("POST", "/api/open", body(str(inside)))[0], 200)
            start.assert_called_with(str(inside))
            # Reply references: absolute paths outside the project, :line suffixes, file URLs and relative paths.
            for path, expected in ((str(outside), outside), (str(inside) + ":12", inside), (str(inside) + ":12:3", inside),
                                   (inside.as_uri(), inside), ("report.txt", inside), ("report.txt#L4", inside)):
                self.assertEqual(self.request("POST", "/api/open", body(path))[0], 200, path)
                start.assert_called_with(str(expected.resolve()))
            # Scripts/code open in an editor instead of being executed.
            self.assertEqual(self.request("POST", "/api/open", body(str(script)))[0], 200)
            self.assertEqual(popen.call_args.args[0][-1], str(script))
            self.assertNotIn("cmd", Path(popen.call_args.args[0][0]).name.lower())
            self.assertEqual(self.request("POST", "/api/open", body("src/app.js:3"))[0], 200)
            self.assertEqual(popen.call_args.args[0][-1], str(nested))
            calls = start.call_count
            self.assertEqual(self.request('POST', '/api/open', body('../other-project/outside.txt'))[0], 200)
            start.assert_called_with(str(outside.resolve()))
            calls = start.call_count
            for path in ("https://attacker.invalid",
                         "missing.txt", str(self.project_dir / "missing.txt")):
                self.assertEqual(self.request("POST", "/api/open", body(path))[0], 400, path)
            self.assertEqual(start.call_count, calls)
            # Explicit clicks pass programs and shortcuts through the system file action.
            for suffix in ('.exe', '.com', '.msc', '.msi', '.msp', '.scr', '.hta', '.lnk', '.url',
                           '.cpl', '.pif', '.appref-ms', '.application'):
                target = self.project_dir / ('explicit-click' + suffix)
                target.write_bytes(b'synthetic')
                self.assertEqual(self.request('POST', '/api/open', body(str(target)))[0], 200, suffix)
                start.assert_called_with(str(target))
            self.assertEqual(self.request("POST", "/api/open", body(str(program), action="folder"))[0], 200)
            self.assertEqual(popen.call_args.args[0], ["explorer.exe", "/select,", str(program)])
            # Every successful launch asks for the opened window to be raised above the workbench.
            self.assertEqual(self.raise_later.call_args.args[1], [self.project_dir.resolve().name])

    def test_open_coalesces_repeats_and_allows_distinct_file_clicks(self):
        """A held-down Enter/Space on an open button must not launch one process per key repeat."""
        target = self.project_dir / "report.txt"
        target.write_text("synthetic", encoding="utf-8")
        body = {"project_id": self.project["id"], "path": str(target)}
        self.app.OPEN_REPEAT_SECONDS = 30.0
        with patch.object(os, "startfile", create=True) as start:
            code, first = self.request("POST", "/api/open", body)
            self.assertEqual((code, first.get("skipped")), (200, None))
            code, again = self.request("POST", "/api/open", body)
            self.assertEqual((code, again.get("skipped")), (200, "repeat"))
            self.assertEqual(start.call_count, 1)
            # Opening different files remains independent from duplicate-click coalescing.
            self.app.OPEN_REPEAT_SECONDS = 0
            codes = []
            for index in range(20):
                other = self.project_dir / ("note-%d.txt" % index)
                other.write_text("synthetic", encoding="utf-8")
                codes.append(self.request("POST", "/api/open", {"project_id": self.project["id"], "path": str(other)})[0])
            self.assertEqual(codes, [200] * 20)
            self.assertEqual(start.call_count, 21)

    def test_open_without_file_association_uses_the_system_file_action(self):
        """An explicit open lets the operating system choose the application for an unknown type."""
        orphan = self.project_dir / "bridge.synthetic-ext"
        orphan.write_text("synthetic", encoding="utf-8")
        extensionless = self.project_dir / 'Makefile'
        extensionless.write_text('synthetic', encoding='utf-8')
        script = self.project_dir / "tool.py"
        script.write_text("synthetic", encoding="utf-8")
        body = lambda path, **extra: {"project_id": self.project["id"], "path": str(path), **extra}
        with patch.object(os, "startfile", create=True) as start, patch.object(server.subprocess, "Popen") as popen:
            code, result = self.request("POST", "/api/open", body(orphan))
            self.assertEqual((code, result['action']), (200, 'open'))
            start.assert_called_once_with(str(orphan))
            self.assertEqual(self.request('POST', '/api/open', body(extensionless))[0], 200)
            start.assert_called_with(str(extensionless))
            # Editor types never reach startfile, and locating the file keeps working.
            self.assertEqual(self.request("POST", "/api/open", body(script))[0], 200)
            self.assertEqual(popen.call_args.args[0][-1], str(script))
            self.assertEqual(self.request("POST", "/api/open", body(orphan, action="folder"))[0], 200)
            self.assertEqual(popen.call_args.args[0], ["explorer.exe", "/select,", str(orphan)])

    def test_open_unassociated_file_uses_system_open_with(self):
        target = self.project_dir / 'unassociated.custom'
        target.write_text('synthetic', encoding='utf-8')
        error = OSError('no association')
        error.winerror = 1155
        with patch.object(os, 'startfile', create=True, side_effect=error), \
                patch.object(server.subprocess, 'Popen') as popen:
            result = self.app.open_path({'path': str(target)})
        self.assertEqual(result['action'], 'open')
        self.assertEqual(popen.call_args.args[0], ['rundll32.exe', 'shell32.dll,OpenAs_RunDLL', str(target)])

    def test_open_attachment_from_another_current_project(self):
        import attachments
        record = attachments.create(self.app.store, self.other_project['id'], 'note.txt', b'synthetic')
        target = attachments.checked_path(self.app.store, self.app.store.get_attachment(record['id']))
        with patch.object(os, 'startfile', create=True) as start:
            result = self.app.open_path({'project_id': self.project['id'], 'attachment_id': record['id']})
        self.assertEqual(result['path'], str(target))
        start.assert_called_once_with(str(target))

    def test_attachment_upload_accepts_empty_and_large_complete_bodies(self):
        from urllib.parse import urlencode
        for name, raw in [('empty.txt', b''), ('large.txt', b'x' * (10 * 1024 * 1024 + 1))]:
            with self.subTest(name=name):
                route = '/api/attachments?' + urlencode({'name': name, 'project_id': self.project['id']})
                connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=15)
                try:
                    connection.request('POST', route, raw, {
                        'Content-Type': 'application/octet-stream', 'X-Workbench-Token': self.app.token,
                    })
                    response = connection.getresponse()
                    result = json.loads(response.read())
                    self.assertEqual(response.status, 200, result)
                    self.assertEqual(result['attachment']['size'], len(raw))
                finally:
                    connection.close()

    def test_attachment_upload_rejects_incomplete_body(self):
        import socket
        from urllib.parse import urlencode
        route = '/api/attachments?' + urlencode({'name': 'partial.txt', 'project_id': self.project['id']})
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=5)
        try:
            connection.request('POST', route, b'partial', {
                'Content-Type': 'application/octet-stream', 'X-Workbench-Token': self.app.token,
                'Content-Length': '20',
            })
            connection.sock.shutdown(socket.SHUT_WR)
            response = connection.getresponse()
            self.assertEqual(response.status, 400)
            self.assertIn('上传不完整', json.loads(response.read())['error'])
        finally:
            connection.close()

    def test_content_length_accepts_nonnegative_decimal_without_digit_limit(self):
        from email.message import Message
        handler = object.__new__(server.Handler)
        for value in ('0', '1', '9' * 40):
            handler.headers = Message()
            handler.headers['Content-Length'] = value
            self.assertEqual(handler._body_length(), int(value))
        for value in ('-1', '+1', '1,1'):
            handler.headers = Message()
            handler.headers['Content-Length'] = value
            with self.assertRaises(ValueError):
                handler._body_length()

    def test_json_api_accepts_attachment_batch_larger_than_one_mib(self):
        body = {'chat_id': self.chat['id'], 'provider': 'claude', 'model': 'exact-test',
                'text': 'Read selected files.', 'attachment_ids': [f'{index:032x}' for index in range(33000)]}
        self.assertGreater(len(json.dumps(body).encode()), 1024 * 1024)
        with patch.object(self.app, 'send', return_value={'run_id': 'synthetic-handler-only'}) as send:
            status, result = self.request('POST', '/api/send', body)
        self.assertEqual((status, result), (200, {'run_id': 'synthetic-handler-only'}))
        send.assert_called_once_with(body)

    def test_attachment_send_and_supplement_accept_full_saved_list(self):
        import attachments
        records = [attachments.create(self.app.store, self.project['id'], f'note-{index}.txt',
                                       b'x' * (3 * 1024 * 1024)) for index in range(9)]
        ids = [record['id'] for record in records]
        blocks = lambda item: [{'type': 'text', 'text': item['name']}]
        with patch.object(attachments, 'load_blocks', side_effect=blocks):
            code, data = self.request('POST', '/api/send', {
                'chat_id': self.chat['id'], 'provider': 'claude', 'model': 'exact-test',
                'mode': 'chat', 'text': 'Read saved attachments.', 'attachment_ids': ids,
            })
            self.assertEqual(code, 200, data)
            run = self.app.runs[data['run_id']]
            self.assertEqual(self.wait_done(run), 'complete')
            with patch.object(self.app, '_is_cli_source', return_value=False), \
                    patch.object(self.app, 'native_supplement_images', True):
                content, metadata = self.app._run_input_blocks(run, ids)
            self.assertEqual(len(content), 9)
            self.assertEqual([item['id'] for item in metadata], ids)
            self.assertGreater(sum(item['size'] for item in metadata), 20 * 1024 * 1024)

    def test_open_search_returns_all_candidates(self):
        expected = set()
        for index in range(25):
            target = self.project_dir / str(index) / 'same.txt'
            target.parent.mkdir()
            target.write_text('synthetic', encoding='utf-8')
            expected.add(str(target.resolve()))
        result = self.app.open_path({'project_id': self.project['id'], 'path': 'same.txt', 'resolve_only': True})
        self.assertEqual(result['action'], 'select')
        self.assertEqual({row['path'] for row in result['candidates']}, expected)

    @unittest.skipUnless(os.name == 'nt', 'Windows UNC references')
    def test_relative_reference_skips_unrelated_network_files(self):
        target = self.other_dir / 'report.txt'
        target.write_text('synthetic', encoding='utf-8')
        message = self.app.store.add_message(self.chat['id'], 'assistant', '查看报告。')
        self.app.store.save_tools(message['id'], [
            {'name': 'read_file', 'arguments': {'path': str(target)}},
            {'name': 'read_file', 'arguments': {
                'path': r'\\unrelated-host\share\other.txt',
                'cwd': r'\\unrelated-host\share',
            }},
        ])
        original_resolve = Path.resolve
        def resolve(path, *args, **kwargs):
            if str(path).startswith('\\\\unrelated-host'):
                raise AssertionError('unrelated network file was probed')
            return original_resolve(path, *args, **kwargs)
        with patch.object(Path, 'resolve', autospec=True, side_effect=resolve):
            result = self.app.open_path({'project_id': self.project['id'], 'chat_id': self.chat['id'],
                                         'message_id': message['id'], 'path': target.name, 'resolve_only': True})
        self.assertEqual(result['path'], str(target.resolve()))

    def test_open_relative_reference_uses_reply_hints_and_project_search(self):
        tool = self.project_dir / "sub" / "tool"
        (tool / "static").mkdir(parents=True)
        (tool / "static" / "app.js").write_text("synthetic", encoding="utf-8")
        own = tool / "server.py"
        own.write_text("synthetic", encoding="utf-8")
        (self.project_dir / "other").mkdir()
        (self.project_dir / "other" / "server.py").write_text("synthetic", encoding="utf-8")
        unique = tool / "only.txt"
        unique.write_text("synthetic", encoding="utf-8")
        outside = self.other_dir / "notes.txt"
        outside.write_text("synthetic", encoding="utf-8")
        body = lambda path, **extra: {"project_id": self.project["id"], "path": path, **extra}
        with patch.object(os, "startfile", create=True) as start, patch.object(server.subprocess, "Popen") as popen:
            # Unique name anywhere in the project is found without hints.
            self.assertEqual(self.request("POST", "/api/open", body("only.txt"))[0], 200)
            start.assert_called_with(str(unique.resolve()))
            self.assertEqual(self.request("POST", "/api/open", body("tool/server.py:12"))[0], 200)
            self.assertEqual(popen.call_args.args[0][-1], str(own.resolve()))
            # Ambiguous names expose choices without launching either file.
            launches = popen.call_count
            status, data = self.request("POST", "/api/open", body("server.py"))
            self.assertEqual((status, data['action'], data['ok']), (200, 'select', False))
            self.assertEqual({row['path'] for row in data['candidates']},
                             {str(own.resolve()), str((self.project_dir / 'other/server.py').resolve())})
            self.assertEqual(popen.call_count, launches)
            # A path mentioned in the same reply (or its parents) disambiguates.
            hints = [str(tool / "static" / "app.js") + ":3"]
            self.assertEqual(self.request("POST", "/api/open", body("server.py", hints=hints))[0], 200)
            self.assertEqual(popen.call_args.args[0][-1], str(own.resolve()))
            # Hints can point outside the project; the file name still has to exist there.
            self.assertEqual(self.request("POST", "/api/open", body("notes.txt", hints=[str(self.other_dir / "gone.md")]))[0], 200)
            start.assert_called_with(str(outside.resolve()))
            calls = start.call_count
            for path, extra in (("notes.txt", {}), ("../x/notes.txt", {"hints": [str(self.other_dir)]}),
                                ("missing.txt", {"hints": ["relative/dir", 5, "x" * 2000]})):
                self.assertEqual(self.request("POST", "/api/open", body(path, **extra))[0], 400, path)
            self.assertEqual(start.call_count, calls)

    def test_open_message_references_and_cwd_resolve_without_launching(self):
        directory = self.project_dir / 'nested'
        directory.mkdir()
        target = directory / 'report.txt'
        target.write_text('synthetic', encoding='utf-8')
        (self.project_dir / 'report.txt').write_text('root report', encoding='utf-8')
        message = self.app.store.add_message(self.chat['id'], 'assistant', '查看报告。')
        self.app.store.save_tools(message['id'], [
            {'name': 'run_command', 'call_id': 'read', 'status': 'complete',
             'arguments': {'cwd': str(directory)}, 'result': {'ok': True}},
            {'name': 'read_file', 'call_id': 'report', 'status': 'complete',
             'arguments': {'path': str(target)}, 'result': {'ok': True}},
        ])
        body = {'project_id': self.project['id'], 'chat_id': self.chat['id'], 'message_id': message['id'],
                'path': 'report.txt:12', 'resolve_only': True}
        with patch.object(os, 'startfile', create=True) as start, patch.object(server.subprocess, 'Popen') as popen:
            status, result = self.request('POST', '/api/open', body)
            self.assertEqual((status, result['path'], result['action']), (200, str(target.resolve()), 'resolve'))
            body['path'] = '.'
            self.assertEqual(self.request('POST', '/api/open', body)[1]['path'], str(directory.resolve()))
            body['path'] = '../report.txt'
            self.assertEqual(self.request('POST', '/api/open', body)[1]['path'], str((self.project_dir / 'report.txt').resolve()))
            body['chat_id'] = self.app.store.create_chat(self.other_project['id'], 'claude', 'model')['id']
            self.assertEqual(self.request('POST', '/api/open', body)[0], 400)
            start.assert_not_called()
            popen.assert_not_called()

    @unittest.skipUnless(os.name == 'nt', 'Windows project-root Markdown references')
    def test_open_project_root_relative_link_and_encoded_network_url(self):
        (self.project_dir / 'docs').mkdir()
        target = self.project_dir / 'docs' / 'report.txt'
        target.write_text('synthetic', encoding='utf-8')
        body = {'project_id': self.project['id'], 'path': '/docs/report.txt', 'resolve_only': True}
        self.assertEqual(self.request('POST', '/api/open', body)[1]['path'], str(target.resolve()))
        body['path'] = 'file://synthetic-host/synthetic-share/report.txt'
        share = Path(r'\\synthetic-host\synthetic-share\report.txt')
        original_resolve = Path.resolve

        def resolve(path, *args, **kwargs):
            return path if str(path).startswith('\\\\synthetic-host\\') else original_resolve(path, *args, **kwargs)

        with patch.object(Path, 'resolve', autospec=True, side_effect=resolve), \
                patch.object(Path, 'is_dir', return_value=False):
            status, result = self.request('POST', '/api/open', body)
            self.assertEqual((status, result['path']), (200, str(share)))

    def test_open_incomplete_search_returns_choices_before_launch(self):
        target = self.project_dir / 'nested' / 'report.txt'
        target.parent.mkdir()
        target.write_text('synthetic', encoding='utf-8')
        with patch.object(self.app, '_search_project', return_value=([target], False)), \
                patch.object(os, 'startfile', create=True) as start:
            status, result = self.request('POST', '/api/open', {'project_id': self.project['id'], 'path': 'report.txt'})
            self.assertEqual((status, result['action'], result['incomplete']), (200, 'select', True))
            start.assert_not_called()

    def test_local_raster_preview_without_project_or_reference_restrictions(self):
        from urllib.parse import urlencode
        raw = b'\x89PNG\r\n\x1a\nsynthetic-image'
        image = self.project_dir / 'view.png'
        image.write_bytes(raw)
        outside = self.other_dir / 'outside.png'
        outside.write_bytes(raw)
        message = self.app.store.add_message(self.chat['id'], 'assistant', '查看图片。')
        self.app.store.save_tools(message['id'], [
            {'name': 'view_image', 'status': 'complete', 'arguments': {'path': str(outside)}, 'result': {'ok': True}}
        ])
        context = {'project_id': self.project['id'], 'chat_id': self.chat['id'], 'message_id': message['id']}

        def preview(path, auth=True, **extra):
            connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_port, timeout=5)
            fields = {'X-Workbench-Token': self.app.token} if auth else {}
            try:
                connection.request('GET', '/api/resource?' + urlencode({**context, 'path': path, **extra}), headers=fields)
                response = connection.getresponse()
                return response.status, response.getheader('Content-Type'), response.read()
            finally:
                connection.close()

        with patch.object(os, 'startfile', create=True) as start, patch.object(server.subprocess, 'Popen') as popen:
            self.assertEqual(preview(str(image)), (200, 'image/png', raw))
            self.assertEqual(preview(str(outside)), (200, 'image/png', raw))
            self.assertEqual(preview(str(image), auth=False)[0], 401)
            unreferenced = self.other_dir / 'unreferenced.png'
            unreferenced.write_bytes(raw)
            self.assertEqual(preview(str(unreferenced)), (200, 'image/png', raw))
            self.assertEqual(preview(str(outside), message_id='missing'), (200, 'image/png', raw))
            bad = self.project_dir / 'invalid.png'
            bad.write_text('synthetic text', encoding='utf-8')
            self.assertEqual(preview(str(bad))[0], 400)
            svg = self.project_dir / 'image.svg'
            svg.write_text('<svg/>', encoding='utf-8')
            self.assertEqual(preview(str(svg)), (200, 'image/svg+xml', b'<svg/>'))
            large = self.project_dir / 'large.png'
            with large.open('wb') as stream:
                stream.write(raw)
                stream.seek(10 * 1024 * 1024)
                stream.write(b'x')
            self.assertEqual(preview(str(large)), (200, 'image/png', large.read_bytes()))
            start.assert_not_called()
            popen.assert_not_called()

    def test_generated_image_saved_path_fields_help_locate_short_names(self):
        raw = b'\x89PNG\r\n\x1a\nsynthetic-generated-image'
        message = self.app.store.add_message(self.chat['id'], 'assistant', '图片已保存。')
        neighbor = self.app.store.add_message(self.chat['id'], 'assistant', '相邻消息。')
        context = {'project_id': self.project['id'], 'chat_id': self.chat['id'], 'message_id': message['id']}
        for field in ('savedPath', 'saved_path', 'output_path', 'absolute_path'):
            image = self.other_dir / (field + '.png')
            image.write_bytes(raw)
            self.app.store.save_tools(message['id'], [
                {'name': 'codex_imageGeneration', 'call_id': field, 'status': 'complete',
                 'arguments': {}, 'result': {'result': {field: str(image)}}}
            ])
            with self.subTest(field=field):
                self.assertEqual(self.app.resource_image({**context, 'path': str(image)}), (raw, 'image/png'))
                self.assertEqual(self.app.resource_image({**context, 'path': image.name}), (raw, 'image/png'))
                self.assertEqual(self.app.resource_image({**context, 'message_id': neighbor['id'], 'path': str(image)}), (raw, 'image/png'))

    def test_public_process_image_reference_helps_locate_short_names(self):
        raw = b'\x89PNG\r\n\x1a\nsynthetic-process-image'
        image = self.other_dir / '公开过程 图.png'
        image.write_bytes(raw)
        message = self.app.store.add_message(self.chat['id'], 'assistant', '', status='pending')
        neighbor = self.app.store.add_message(self.chat['id'], 'assistant', '', status='pending')
        self.app.store.save_process_segment(message['id'], 1, 1, f'已查看 [过程图片](<{image.as_posix()}>).')
        self.app.store.update_message(message['id'], content='检查已完成。', status='complete')
        context = {'project_id': self.project['id'], 'chat_id': self.chat['id'], 'message_id': message['id']}
        self.assertEqual(self.app.resource_image({**context, 'path': str(image)}), (raw, 'image/png'))
        self.assertEqual(self.app.resource_image({**context, 'path': image.name}), (raw, 'image/png'))
        self.assertEqual(self.app.resource_image({**context, 'message_id': neighbor['id'], 'path': str(image)}), (raw, 'image/png'))

    def test_absolute_and_relative_paths_survive_stale_optional_context(self):
        target = self.project_dir / 'report.txt'
        target.write_text('synthetic', encoding='utf-8')
        body = {'project_id': self.project['id'], 'chat_id': 'stale-chat', 'message_id': 'stale-message',
                'path': 'report.txt', 'resolve_only': True}
        self.assertEqual(self.app.open_path(body)['path'], str(target.resolve()))
        with patch.object(self.app, '_reference_context', side_effect=ValueError('stale context')):
            self.assertEqual(self.app.open_path(body)['path'], str(target.resolve()))
            self.assertEqual(self.app.open_path({'path': str(target), 'resolve_only': True})['path'], str(target.resolve()))

    def test_explicit_directory_hints_precede_automatic_search(self):
        target = self.other_dir / 'outside.txt'
        target.write_text('synthetic', encoding='utf-8')
        body = {'project_id': self.project['id'], 'path': target.name,
                'hints': [str(self.other_dir)], 'resolve_only': True}
        with patch.object(self.app, '_search_project', side_effect=AssertionError('explicit hint must resolve first')):
            self.assertEqual(self.app.open_path(body)['path'], str(target.resolve()))
            body.pop('project_id')
            self.assertEqual(self.app.open_path(body)['path'], str(target.resolve()))
        self.assertEqual(self.app.open_path({'project_id': self.project['id'], 'path': '../other-project/outside.txt',
                                            'resolve_only': True})['path'], str(target.resolve()))
        drive_root = Path(self.project_dir.anchor)
        self.assertEqual(self.app._hint_dirs([str(drive_root)], parents=False), [drive_root.resolve()])

    def test_saved_reference_scan_covers_the_complete_stored_ledger(self):
        raw = b'\x89PNG\r\n\x1a\ncomplete-ledger'
        targets = [self.other_dir / name for name in ('old.png', 'deep.png', 'last.png')]
        for target in targets:
            target.write_bytes(raw)
        message = self.app.store.add_message(self.chat['id'], 'assistant', '查看历史工具资源。')
        nested = {**{f'field-{index}': index for index in range(100)}, 'saved_path': str(targets[1])}
        for _ in range(15):
            nested = {'details': nested}
        tools = [{'name': 'view_image', 'call_id': 'old', 'arguments': {'path': str(targets[0])}, 'status': 'complete'}]
        tools.extend({'name': 'fixture', 'call_id': f'filler-{index}', 'arguments': {}} for index in range(300))
        tools.extend([
            {'name': 'fixture', 'call_id': 'deep', 'arguments': {}, 'result': nested},
            {'name': 'fixture', 'call_id': 'last', 'arguments': {'paths': [str(self.other_dir / f'missing-{index}.png')
                                                                      for index in range(260)] + [str(targets[2])]}},
        ])
        self.app.store.save_tools(message['id'], tools)
        context = {'project_id': self.project['id'], 'chat_id': self.chat['id'], 'message_id': message['id']}
        for target in targets:
            with self.subTest(path=target.name):
                self.assertEqual(self.app.resource_image({**context, 'path': target.name}), (raw, 'image/png'))
        cyclic = {'savedPath': str(targets[0])}
        cyclic['self'] = cyclic
        with patch.object(server.json, 'loads', return_value=[{'arguments': cyclic}]):
            self.assertIn(targets[0].resolve(), self.app._reference_context(context, self.project_dir)[1])

    def test_image_preview_uses_actual_headers_for_mislabeled_and_unsuffixed_files(self):
        cases = [
            ('png.jpg', b'\x89PNG\r\n\x1a\nfixture', 'image/png'),
            ('image-without-suffix', b'\xff\xd8\xff\xe0\x00\x10JFIF\x00fixture', 'image/jpeg'),
            ('animation.data', b'GIF89a\x01\x00\x01\x00fixture', 'image/gif'),
            ('webp.png', b'RIFF\x10\x00\x00\x00WEBPfixture', 'image/webp'),
            ('bitmap.png', b'BMfixture', 'image/bmp'),
            ('icon.jpg', b'\x00\x00\x01\x00fixture', 'image/x-icon'),
            ('cursor.bin', b'\x00\x00\x02\x00fixture', 'image/x-icon'),
            ('avif.bin', b'\x00\x00\x00\x18ftypmif1\x00\x00\x00\x00avifmif1', 'image/avif'),
            ('tiff.png', b'II*\x00fixture', 'image/tiff'),
            ('vector.png', b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"/>', 'image/svg+xml'),
        ]
        for name, raw, mime in cases:
            target = self.other_dir / name
            target.write_bytes(raw)
            with self.subTest(name=name):
                self.assertEqual(self.app.resource_image({'path': str(target), 'message_id': 'stale'}), (raw, mime))

    @unittest.skipUnless(os.name == 'nt', 'Windows long local paths')
    def test_path_lengths_follow_the_local_filesystem(self):
        target = self.project_dir / 'target.txt'
        target.write_text('synthetic', encoding='utf-8')
        reference = 'D:/' + ('long-directory/' * 400) + 'target.txt'
        original_resolve = Path.resolve

        def resolve(path, *args, **kwargs):
            return target if str(path) == str(Path(reference)) else original_resolve(path, *args, **kwargs)

        with patch.object(Path, 'resolve', autospec=True, side_effect=resolve):
            self.assertEqual(self.app.open_path({'path': reference, 'resolve_only': True})['path'], str(target))
        directory = self.project_dir
        for index in range(12):
            directory /= str(index) + '-' + 'a' * 90
        try:
            directory.mkdir(parents=True)
        except OSError as error:
            self.skipTest('本机文件系统未接受该长目录路径 ' + str(error))
        self.assertGreater(len(str(directory)), 1024)
        self.assertEqual(self.app._hint_dirs([str(directory)], parents=False), [directory.resolve()])

    def test_project_search_follows_linked_resources_and_stops_directory_cycles(self):
        target = self.other_dir / 'linked-image.png'
        target.write_bytes(b'\x89PNG\r\n\x1a\nfixture')

        def link(source, destination):
            try:
                os.symlink(source, destination, target_is_directory=True)
            except OSError as error:
                if os.name != 'nt':
                    self.skipTest('本机目录链接不可用 ' + str(error))
                result = server.subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', str(destination), str(source)],
                                               capture_output=True, creationflags=server.NO_WINDOW)
                if result.returncode:
                    self.skipTest('本机目录链接不可用 ' + str(error))

        link(self.other_dir, self.project_dir / 'linked')
        link(self.project_dir, self.other_dir / 'loop')
        matches, complete = self.app._search_project(self.project_dir, Path(target.name))
        self.assertTrue(complete)
        self.assertEqual(matches, [target.resolve()])
        self.assertEqual(self.app.open_path({'project_id': self.project['id'], 'path': target.name,
                                            'resolve_only': True})['path'], str(target.resolve()))

    def test_send_persists_user_and_result_without_cross_chat_memory(self):
        other_chat = self.app.store.create_chat(self.other_project["id"], "claude", "exact-test")
        self.app.store.add_message(other_chat["id"], "user", "OTHER_CHAT_MUST_NOT_APPEAR")
        self.app.store.save_memory(self.project["id"], "claude", "exact-test", "model", "CURRENT_MODEL_REFERENCE")
        self.app.store.save_memory(self.project["id"], "grok", "exact-test", "model", "OTHER_PROVIDER_MUST_NOT_APPEAR")
        run = self.send("FAKE_ECHO")
        self.assertEqual(self.wait_done(run), "complete")
        rows = self.app.store.get_chat(self.chat["id"])["messages"]
        self.assertEqual([row["status"] for row in rows], ["complete", "complete"])
        self.assertEqual(rows[0]["content"], "FAKE_ECHO")
        self.assertIn("CURRENT_MODEL_REFERENCE", rows[-1]["content"])
        self.assertNotIn("OTHER_CHAT_MUST_NOT_APPEAR", rows[-1]["content"])
        self.assertNotIn("OTHER_PROVIDER_MUST_NOT_APPEAR", rows[-1]["content"])

    def test_chat_cancellation_and_duplicate_send(self):
        run = self.send("FAKE_HANG")
        self.assertEqual(self.request("POST", "/api/send", {"chat_id": self.chat["id"], "provider": "claude", "model": "exact-test", "text": "must not duplicate"})[0], 400)
        self.assertEqual(self.request("POST", "/api/cancel", {"run_id": run["id"]})[0], 200)
        self.assertEqual(self.wait_done(run), "cancelled")
        self.assertIsNotNone(run["process"].poll())
        self.assertEqual(len(self.app.store.get_chat(self.chat["id"])["messages"]), 2)

    def test_native_full_cancel_reaps_worker(self):
        run = self.send("FAKE_HANG", mode="full")
        deadline = time.monotonic()+3
        while not run.get("process") and time.monotonic()<deadline:
            time.sleep(.01)
        self.app.cancel(run["id"])
        self.assertEqual(self.wait_done(run), "cancelled")
        self.assertIsNotNone(run["process"].poll())

    def test_provider_add_and_blank_key_edit_preserve_auth(self):
        import providers
        code, data = self.request("POST", "/api/providers", {"label":"Synthetic", "vendor":"custom", "base_url":"http://127.0.0.1:1", "protocol":"anthropic", "model":"exact-test", "auth":{"mode":"both"}, "key":""})
        self.assertEqual(code,200,data)
        identity=data["provider"]["id"]
        code,data=self.request("POST", "/api/providers", {"id":identity,"label":"Renamed", "model":"exact-test-2", "key":""})
        self.assertEqual(code,200,data)
        self.assertEqual(providers.get_provider(identity)["auth"]["mode"],"both")
        self.assertEqual(providers.get_provider(identity)["label"],"Renamed")

    def test_default_model_api(self):
        code, data = self.request("GET", "/api/bootstrap")
        self.assertEqual((code, data["default_model_source"]), (200, "auto"))
        code, data = self.request("POST", "/api/default-model", {"provider": "grok", "model": "grok-exact"})
        self.assertEqual(code, 200, data)
        self.assertEqual(data["default"], {"provider": "grok", "model": "grok-exact", "source": "user"})
        code, data = self.request("GET", "/api/bootstrap")
        self.assertEqual((data["default_provider"], data["default_model"], data["default_model_source"]),
                         ("grok", "grok-exact", "user"))
        code, data = self.request("POST", "/api/default-model", {"provider": "missing", "model": "x"})
        self.assertNotEqual(code, 200, data)
        self.assertEqual(self.request("GET", "/api/bootstrap")[1]["default_model"], "grok-exact")
        self.assertEqual(self.request("POST", "/api/default-model", {"provider": "grok", "model": "x"}, auth=False)[0], 401)
        code, data = self.request("POST", "/api/default-model", {"provider": "", "model": ""})
        self.assertEqual((code, data["default"]["source"]), (200, "auto"))

    def test_run_preferences_auth_bootstrap_and_versions(self):
        old = self.request('GET','/api/bootstrap')[1]['run_preferences']
        request = {'parallel_limit':6,'exclude_auto_sources':['grok'],'previous':old}
        self.assertEqual(self.request('POST','/api/run-preferences',request,auth=False)[0],401)
        self.assertEqual(self.request('POST','/api/run-preferences',request)[0],200)
        self.assertEqual(self.request('POST','/api/run-preferences',request)[0],400)
        boot = self.request('GET','/api/bootstrap')[1]
        self.assertEqual(boot['run_preferences']['parallel_limit'],6)
        self.assertNotEqual(boot['default_provider'],'grok')
        self.assertEqual(self.request('POST','/api/default-model',{'provider':'grok','model':'grok-exact'})[0],400)

    def test_default_mode_and_memory_revision_api(self):
        code,data=self.request("GET","/api/bootstrap")
        self.assertEqual(code,200,data)
        self.assertEqual(data["default_mode"],"full")
        args={"project_id":self.project["id"],"provider":"claude","model":"exact-test","scope":"model","text":"one"}
        self.assertEqual(self.request("POST","/api/memory",args)[0],200)
        args["text"]="two"
        self.assertEqual(self.request("POST","/api/memory",args)[0],200)
        q="&".join(k+"="+args[k] for k in ("project_id","provider","model","scope"))
        code,data=self.request("GET","/api/memory/history?"+q)
        self.assertEqual(code,200,data)
        one=next(r for r in data["revisions"] if r["content"]=="one")
        self.assertEqual(self.request("POST","/api/memory/restore",{"revision_id":one["id"]})[0],200)
        self.assertEqual(self.app.store.memories(self.project["id"],"claude","exact-test")["model"],"one")
        self.assertEqual(self.request("POST","/api/project/update",{"id":self.project["id"],"name":"renamed"})[0],200)

    def test_rebind_renamed_directory_uses_new_workspace_in_existing_chat(self):
        store, identity = self.app.store, self.project['id']
        message = store.add_message(self.chat['id'], 'user', 'before rename')
        store.save_memory(identity, 'claude', 'exact-test', 'project', 'still here')
        store.save_draft(identity, self.chat['id'], 'draft')
        drafts = store.drafts()
        target = self.project_dir.rename(self.root / '移动 后')
        code, data = self.request('POST', '/api/send', {'chat_id': self.chat['id'], 'provider': 'claude',
                                  'model': 'exact-test', 'text': 'not accepted', 'mode': 'full'})
        self.assertEqual(code, 400, data)
        self.assertIn('项目设置', data['error'])
        self.assertTrue(self.request('GET', '/api/bootstrap')[1]['project_path_edit'])
        code, data = self.request('POST', '/api/project/update', {
            'id': identity, 'expected_path': self.project['path'], 'path': str(target)})
        self.assertEqual(code, 200, data)
        self.assertEqual(data['project']['path'], str(target.resolve()))
        self.assertEqual(store.add_project('same folder', target)['id'], identity)
        self.assertEqual(store.drafts(), drafts)
        self.assertEqual(store.memories(identity, 'claude', 'exact-test')['project'], 'still here')
        self.assertEqual(self.wait_done(self.send('FAKE_WORKSPACE', mode='full')), 'complete')
        chat = store.get_chat(self.chat['id'])
        self.assertEqual(chat['project_id'], identity)
        self.assertEqual(len(chat['messages']), 3)
        self.assertEqual(chat['messages'][0]['id'], message['id'])
        self.assertEqual(chat['messages'][-1]['content'], str(target.resolve()))
        self.assertFalse(self.project_dir.exists())

    def test_project_invalid_or_conflicting_folder_keeps_all_fields(self):
        store = self.app.store
        store.update_project(self.other_project['id'], archived=True)
        before = store.projects()
        for value in (None, '', 'relative', str(self.root / 'absent'), __file__, str(Path.home()),
                      self.root.anchor, str(self.other_dir), str(self.other_dir / '..' / self.other_dir.name)):
            with self.subTest(path=value):
                code, data = self.request('POST', '/api/project/update', {
                    'id': self.project['id'], 'name': 'should not save', 'archived': True, 'path': value})
                self.assertEqual(code, 400, data)
                self.assertEqual(store.projects(), before)

    def test_project_folder_busy_or_stale_edit(self):
        new = self.root / 'new'
        new.mkdir()
        body = {'id': self.project['id'], 'path': str(new), 'expected_path': self.project['path']}
        run = self.send('FAKE_HANG', mode='full')
        code, data = self.request('POST', '/api/project/update', body)
        self.assertEqual(code, 400, data)
        self.assertIn('任务', data['error'])
        self.app.cancel(run['id'])
        self.assertEqual(self.wait_done(run), 'cancelled')
        self.assertEqual(self.request('POST', '/api/project/update', body)[0], 200)
        code, data = self.request('POST', '/api/project/update', {**body, 'path': str(self.project_dir)})
        self.assertEqual(code, 400, data)
        self.assertIn('其他窗口', data['error'])
        self.assertEqual(self.app.store.add_project('existing', new)['id'], self.project['id'])

    def test_tool_history_failure_still_saves_final(self):
        run = self.send("FAKE_ECHO")
        self.wait_done(run)
        # Repeat an isolated worker with a deliberately failing tool ledger.
        self.app.runs.clear()
        original_emit = self.app.emit
        def with_tool(run,event):
            if event.get("type")=="result":
                run["tools"]=[{"name":"synthetic","arguments":{}}]
            original_emit(run,event)
        with patch.object(self.app,"emit",side_effect=with_tool), patch.object(self.app.store,"save_tools",side_effect=ValueError("synthetic ledger full")):
            run = self.send("FAKE_ECHO")
            self.assertEqual(self.wait_done(run),"complete")
        message=self.app.store.get_chat(self.chat["id"])["messages"][-1]
        self.assertEqual(message["status"],"complete")
        self.assertIn("FAKE_ECHO",message["content"])
        self.assertIn("工具明细未完整",message["content"])

    def test_terminal_run_closes_only_unfinished_tools(self):
        original_emit = self.app.emit
        def with_tools(run, event):
            if event.get('type') == 'result':
                run['tools'] = [
                    {'name': 'agy·run_command', 'arguments': {}, 'call_id': 'pending', 'status': 'running'},
                    {'name': 'agy·read_file', 'arguments': {}, 'call_id': 'done', 'status': 'complete', 'result': {'ok': True}},
                ]
            original_emit(run, event)
        with patch.object(self.app, 'emit', side_effect=with_tools):
            run = self.send('FAKE_ECHO')
            self.assertEqual(self.wait_done(run), 'complete')
        self.assertEqual([row['status'] for row in run['tools']], ['interrupted', 'complete'])
        with self.app.store._connection() as db:
            tools = json.loads(db.execute('SELECT payload FROM message_tools WHERE message_id=?', (run['message_id'],)).fetchone()[0])
        self.assertEqual(tools, run['tools'])

    def _fake_picker_root(self):
        fake_root = self.root / "picker-root"
        picker_dir = fake_root / "desktop" / "bin"
        picker_dir.mkdir(parents=True, exist_ok=True)
        (picker_dir / "ModelWorkbench.Picker.exe").write_bytes(b"")
        return fake_root

    def test_native_picker_no_shell_and_error_visible(self):
        from types import SimpleNamespace
        selected=self.project_dir / "selected.txt"
        selected.write_text("synthetic",encoding="utf-8")
        with patch.object(server, "ROOT", self._fake_picker_root()):
            with patch.object(server.subprocess,"run",return_value=SimpleNamespace(returncode=0,stdout=str(selected))) as execute:
                self.assertEqual(self.app.pick("file")["path"],str(selected))
                self.assertEqual(Path(execute.call_args.args[0][0]).name,"ModelWorkbench.Picker.exe")
                self.assertEqual(execute.call_args.args[0][1],"file")
            with patch.object(server.subprocess,"run",return_value=SimpleNamespace(returncode=1,stdout="")):
                with self.assertRaisesRegex(ValueError,"退出码 1"):
                    self.app.pick("folder")
            # The lock is released on both paths, so a later pick still works.
            with patch.object(server.subprocess,"run",return_value=SimpleNamespace(returncode=0,stdout=str(selected))):
                self.assertEqual(self.app.pick("file")["path"],str(selected))

    def test_native_picker_refuses_a_second_window(self):
        """Each pick blocks a request thread for minutes; stacked modal pickers help nobody."""
        from types import SimpleNamespace
        waiting=threading.Event()
        release=threading.Event()

        def blocking_run(*args,**kwargs):
            waiting.set()
            release.wait(10)
            return SimpleNamespace(returncode=0,stdout="")

        with patch.object(server, "ROOT", self._fake_picker_root()), patch.object(server.subprocess,"run",blocking_run):
            first=threading.Thread(target=lambda:self.app.pick("file"),daemon=True)
            first.start()
            self.assertTrue(waiting.wait(10))
            with self.assertRaisesRegex(ValueError,"已经有一个文件选择窗口"):
                self.app.pick("folder")
            release.set()
            first.join(10)

    def test_native_state_persisted_and_forwarded_without_ui_exposure(self):
        run=self.send("FAKE_NATIVE")
        self.assertEqual(self.wait_done(run),"complete")
        self.assertNotIn("PRIVATE_SYNTHETIC_REASONING",json.dumps(run["events"]))
        self.assertNotIn("native_state",json.dumps(run["events"]))
        chat=self.app.store.get_chat(self.chat["id"])
        self.assertNotIn("PRIVATE_SYNTHETIC_REASONING",json.dumps(chat))
        followup=self.send("FAKE_NATIVE_FOLLOWUP")
        self.assertEqual(self.wait_done(followup),"complete")
        self.assertEqual(followup["text"],"native_turn_count=1")

    def test_native_state_save_failure_marks_error_and_keeps_answer(self):
        with patch.object(self.app.store,"save_native_state",side_effect=OSError("synthetic disk failure")):
            run=self.send("FAKE_NATIVE")
            self.assertEqual(self.wait_done(run),"error")
        last=self.app.store.get_chat(self.chat["id"])["messages"][-1]
        self.assertIn("native completed",last["content"])
        self.assertEqual(last["status"],"error")
        self.assertNotIn("PRIVATE_SYNTHETIC_REASONING",json.dumps(run["events"]))

    def test_empty_result_reaches_error_terminal_state(self):
        run = self.send("FAKE_EMPTY")
        self.assertEqual(self.wait_done(run), "error")
        self.assertEqual(self.app.store.get_chat(self.chat["id"])["messages"][-1]["status"], "error")

    def test_over_store_limit_result_reaches_terminal_state(self):
        run = self.send("FAKE_LARGE")
        self.assertIn(self.wait_done(run), ("error", "complete"))
        self.assertNotEqual(self.app.store.get_chat(self.chat["id"])["messages"][-1]["status"], "pending")

    def test_large_event_and_following_result_are_delivered(self):
        run = self.send("FAKE_LARGE_EVENT")
        self.assertEqual(self.wait_done(run, timeout=15), "complete")
        status = next(e["text"] for e in run["events"] if e["type"] == "status" and e["text"].startswith("x"))
        self.assertEqual(len(status), 13 * 1024 * 1024 + 2)
        self.assertTrue(status.endswith("完整"))
        self.assertEqual(status.count("x"), 13 * 1024 * 1024)
        message = self.app.store.get_chat(self.chat["id"])["messages"][-1]
        self.assertEqual((message["status"], message["content"]), ("complete", "large event consumed"))

    def test_invalid_native_state_does_not_leave_orphan_worker(self):
        run = self.send("FAKE_PROTOCOL_ERROR_HANG")
        self.assertEqual(self.wait_done(run), "error")
        self.assertIn("模型续接记录归属不匹配", self.app.store.get_chat(self.chat["id"])["messages"][-1]["content"])
        self.assertIsNotNone(run["process"].poll(), "a failed parser must reap its own worker")

    def launcher(self):
        loader = SourceFileLoader("synthetic_workbench_launcher", str(APP / "Launch.pyw"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        module.DATA = self.app.data_dir
        return module

    def test_launcher_authenticated_existing_session_probe(self):
        launcher = self.launcher()
        session = {"port": self.httpd.server_port, "token": self.app.token, "version": server.VERSION}
        (self.app.data_dir / "session.json").write_text(json.dumps(session), encoding="utf-8")
        self.assertEqual(launcher.active_session(), session)
        session["token"] = "synthetic-wrong-session-token"
        (self.app.data_dir / "session.json").write_text(json.dumps(session), encoding="utf-8")
        self.assertIsNone(launcher.active_session())

    def test_launcher_refuses_redirect_without_forwarding_session_token(self):
        targets = []
        class RedirectHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                if self.path == "/api/ping":
                    self.send_response(302)
                    self.send_header("Location", "http://127.0.0.1:" + str(self.server.server_port) + "/redirect-target")
                    self.end_headers()
                else:
                    targets.append(self.headers.get("X-Workbench-Token"))
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"ok":true,"version":"fake"}')
        redirect = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
        thread = threading.Thread(target=redirect.serve_forever, daemon=True)
        thread.start()
        try:
            launcher = self.launcher()
            (self.app.data_dir / "session.json").write_text(json.dumps({"port": redirect.server_port, "token": "synthetic-local-session-token"}), encoding="utf-8")
            self.assertIsNone(launcher.active_session())
            self.assertEqual(targets, [])
        finally:
            redirect.shutdown()
            redirect.server_close()
            thread.join(timeout=3)

    def test_ping_reports_outdated_backend_and_busy_state(self):
        code, data = self.request("GET", "/api/ping")
        self.assertEqual(code, 200)
        self.assertEqual((data["stale"], data["busy"], data["pid"]), (False, False, os.getpid()))
        with patch.dict(server.STARTUP_CODE, {"server.py": -1}):
            self.assertTrue(self.request("GET", "/api/ping")[1]["stale"])
        run = self.send("FAKE_HANG", mode="full")
        self.assertTrue(self.request("GET", "/api/ping")[1]["busy"])
        self.request("POST", "/api/cancel", {"run_id": run["id"]})
        self.wait_done(run)

    def test_send_accepts_elevated_mode(self):
        run = self.send("hello", mode="elevated")
        self.wait_done(run)
        self.assertEqual(self.request("POST", "/api/send", {"chat_id": self.chat["id"], "provider": "claude", "model": "exact-test", "mode": "root", "text": "x"})[0], 400)

    def test_launcher_replaces_outdated_server(self):
        launcher = self.launcher()
        session = {"port": 1, "token": "synthetic", "pid": 4242}
        asked = []
        with patch.object(launcher, "_call") as call, patch.object(launcher, "wait_exit", return_value=True) as wait:
            self.assertIs(launcher.replace_outdated(session, {"stale": False, "busy": False}), session)
            call.assert_not_called()
            # Busy (or unknown, as with pre-0.5.4 servers): ask first, keep the old server on "no".
            for status in ({"stale": True, "busy": True}, {"ok": True, "version": "0.5.3"}):
                self.assertIs(launcher.replace_outdated(session, status, confirm=lambda text: asked.append(text) and False), session)
            self.assertEqual(len(asked), 2)
            call.assert_not_called()
            self.assertIsNone(launcher.replace_outdated(session, {"stale": True, "busy": False, "pid": 77}, confirm=lambda text: self.fail("idle server must restart without asking")))
            call.assert_called_once_with(session, "/api/shutdown", {}, timeout=5)
            wait.assert_called_once_with(77, 20)
            wait.return_value = False
            with self.assertRaises(RuntimeError):
                launcher.replace_outdated(session, {"stale": True, "busy": False})

    def test_launcher_shutdown_request_is_accepted(self):
        launcher = self.launcher()
        session = {"port": self.httpd.server_port, "token": self.app.token}
        with patch.object(self.app, "shutdown") as stop:
            self.assertEqual(launcher._call(session, "/api/shutdown", {}, timeout=5), {"ok": True})
        stop.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
