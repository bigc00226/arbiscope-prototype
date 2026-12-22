"""Local preview server (no Vercel account needed).

    py dev_server.py            → http://localhost:8000

Serves public/ and routes POST /api/scan to the same handler Vercel runs.
"""

import json
import os
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from api.scan import MAX_BODY, handle  # noqa: E402

PUBLIC = os.path.join(ROOT, "public")


class DevHandler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=PUBLIC, **kw)

    def _json(self, status, payload):
        data = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path.split("?")[0] != "/api/scan":
            return self._json(404, {"ok": False, "error": "not found"})
        length = int(self.headers.get("content-length") or 0)
        if length > MAX_BODY:
            return self._json(413, {"ok": False, "error": "request too large"})
        try:
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
        except ValueError:
            return self._json(400, {"ok": False, "error": "invalid JSON"})
        self._json(*handle(body if isinstance(body, dict) else {}))

    def do_GET(self):
        if self.path.split("?")[0] == "/api/scan":
            return self._json(*handle({}))
        return super().do_GET()

    def log_message(self, fmt, *args):
        if "/api/scan" not in (args[0] if args else ""):
            super().log_message(fmt, *args)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", sys.argv[1] if len(sys.argv) > 1 else 8000))
    print(f"ArbiScope dev server → http://localhost:{port}  (Ctrl+C で終了)")
    ThreadingHTTPServer(("127.0.0.1", port), DevHandler).serve_forever()
