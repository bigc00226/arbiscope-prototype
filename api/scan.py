"""Vercel serverless function: POST /api/scan → one scan cycle.

Request JSON : {"settings": {...}, "state": {...}, "command": "halt"|"resume"|"reset_day"|null}
Response JSON: see engine/scanner.py (run_scan)
"""

import json
import os
import sys
import traceback
from http.server import BaseHTTPRequestHandler

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from engine.scanner import run_scan  # noqa: E402

MAX_BODY = 64 * 1024


def handle(body: dict):
    try:
        return 200, run_scan(body)
    except Exception as exc:  # never leak a stack trace to the browser
        traceback.print_exc()
        return 500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}


class handler(BaseHTTPRequestHandler):
    def _send(self, status: int, payload: dict):
        data = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        if length > MAX_BODY:
            return self._send(413, {"ok": False, "error": "request too large"})
        try:
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
        except ValueError:
            return self._send(400, {"ok": False, "error": "invalid JSON"})
        status, payload = handle(body if isinstance(body, dict) else {})
        self._send(status, payload)

    def do_GET(self):
        status, payload = handle({})
        self._send(status, payload)
