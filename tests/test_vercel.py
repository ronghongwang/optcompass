"""Vercel 進入點測試：用空的暫存資料夾啟動，不連外部網路。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CODE = """
import json, os, sys, threading, urllib.error, urllib.request
sys.path.insert(0, os.path.join(sys.argv[1], "api"))
import index, server
from http.server import HTTPServer
def off(*a, **k): raise RuntimeError("離線")
server.http = off
sent = []
index.tracker.notify.send = sent.append
web = HTTPServer(("127.0.0.1", 0), index.handler)
threading.Thread(target=web.serve_forever, daemon=True).start()
out = {}
for p in ("/healthz", "/api/playbook", "/api/playbook", "/api/review", "/api/history", "/server.py", "/.env"):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{web.server_port}{p}") as r: out[p] = [r.status, json.load(r)]
    except urllib.error.HTTPError as e: out[p] = [e.code, None]
print(json.dumps({"out": out, "threads": threading.active_count(), "sent": sent, "tg": index.tracker.live.note.enabled(), "data": server.DATA}))
"""


class Entry(unittest.TestCase):
    def test_serves_without_background_threads(self):
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ, DATA_DIR=d, TELEGRAM_BOT_TOKEN="x", TELEGRAM_CHAT_ID="1")
            r = subprocess.run([sys.executable, "-c", CODE, ROOT], env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            j = json.loads(r.stdout)
            self.assertEqual(j["data"], d)
        code = {k: v[0] for k, v in j["out"].items()}
        self.assertEqual(code, {"/healthz": 200, "/api/playbook": 200, "/api/review": 200, "/api/history": 200,
                                "/server.py": 404, "/.env": 404})
        self.assertEqual(j["threads"], 2)     # 主執行緒與測試用的網站，沒有背景工作
        self.assertEqual((j["sent"], j["tg"]), ([], False))

    def test_upload_excludes_secrets(self):
        with open(os.path.join(ROOT, ".vercelignore"), encoding="utf-8") as f:
            rules = [x.strip() for x in f if x.strip() and not x.startswith("#")]
        self.assertEqual(rules[0], "/*")
        self.assertIn(".env*", rules)
        self.assertFalse({"!/data", "!/.env"} & set(rules))


if __name__ == "__main__":
    unittest.main()
