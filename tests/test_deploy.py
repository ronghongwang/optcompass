"""部署設定測試：映像檔要包含 server.py 用到的所有模組。"""
import ast
import fnmatch
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import server


def imports(name, seen):
    """遞迴找出 name.py 用到的專案內模組（包含函式裡的 import）。"""
    if name in seen or not os.path.exists(os.path.join(ROOT, name + ".py")):
        return seen
    seen.add(name)
    with open(os.path.join(ROOT, name + ".py"), encoding="utf-8") as f:
        for n in ast.walk(ast.parse(f.read())):
            for m in [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""] if isinstance(n, ast.ImportFrom) else []:
                imports(m.split(".")[0], seen)
    return seen


class Image(unittest.TestCase):
    def test_all_modules_are_copied(self):
        with open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8") as f:
            pats = [p for line in f if line.startswith("COPY ") for p in line.split()[1:-1]]
        need = imports("server", set())
        self.assertIn("tracker", need)
        self.assertEqual([m for m in sorted(need) if not any(fnmatch.fnmatch(m + ".py", p) for p in pats)], [])


class Secret(unittest.TestCase):
    """urllib 失敗改走 curl 時，標頭與內容要照樣送到，錯誤訊息不能帶出金鑰。"""

    def setUp(self):
        got = self.got = []

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                got.append((self.headers["Authorization"], self.headers["Content-Type"],
                            json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.send_response(200 if self.path == "/ok" else 401)
                self.end_headers()
                self.wfile.write(b"done")

            def log_message(self, *a):
                pass
        self.web = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.web.serve_forever, daemon=True).start()
        self.addCleanup(self.web.server_close)
        self.addCleanup(self.web.shutdown)

    def call(self, path):
        with mock.patch("urllib.request.urlopen", side_effect=OSError):
            return server.http(f"http://127.0.0.1:{self.web.server_port}{path}", {"a": "期權"}, {"Authorization": "Bearer SECRET"}, 5)

    def test_curl_fallback(self):
        self.assertEqual(self.call("/ok"), b"done")
        self.assertEqual(self.got, [("Bearer SECRET", "application/json", {"a": "期權"})])

    def test_error_hides_token(self):
        with self.assertRaises(RuntimeError) as c:
            self.call("/fail")
        self.assertNotIn("SECRET", str(c.exception))
        self.assertIsNone(c.exception.__cause__)

    def test_no_curl_hides_token(self):
        with mock.patch("subprocess.run", side_effect=FileNotFoundError), self.assertRaises(RuntimeError) as c:
            self.call("/ok")
        self.assertEqual(str(c.exception), "連線失敗：127.0.0.1")


if __name__ == "__main__":
    unittest.main()
