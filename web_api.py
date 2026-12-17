"""Tiny public HTTP API so the LeakFinder web page can run the same audit.

POST /api/audit  {"text": "Audit https://site.com"}  -> JSON audit result
GET  /health                                          -> {"ok": true}

Runs in a background thread next to the uAgent (Railway sets PORT).
Standard library only; CORS open so a static page on any domain can call it.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from leakfinder import run_audit

MAX_BODY = 4096
_RATE: dict[str, deque] = {}
RATE_LIMIT = 20  # requests per IP per 10 minutes


def _allowed(ip: str) -> bool:
    now = time.time()
    q = _RATE.setdefault(ip, deque())
    while q and now - q[0] > 600:
        q.popleft()
    if len(q) >= RATE_LIMIT:
        return False
    q.append(now)
    return True


class Handler(BaseHTTPRequestHandler):
    server_version = "LeakFinder/2"

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send(204, {})

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/health"):
            self._send(200, {"ok": True, "service": "leakfinder"})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if not self.path.startswith("/api/audit"):
            self._send(404, {"error": "not found"})
            return
        ip = (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[0].strip()
        if not _allowed(ip):
            self._send(429, {"error": "Too many audits. Try again in a few minutes."})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            self._send(400, {"error": "Send JSON like {\"text\": \"Audit https://site.com\"}"})
            return
        try:
            data = json.loads(self.rfile.read(length))
            text = str(data.get("text", ""))[:500]
        except Exception:
            self._send(400, {"error": "Invalid JSON"})
            return
        try:
            self._send(200, run_audit(text))
        except Exception as exc:
            self._send(500, {"error": f"Audit failed ({type(exc).__name__})"})

    def log_message(self, fmt: str, *args) -> None:  # keep logs quiet, no URLs/IPs
        return


def start_in_background() -> int | None:
    port = os.getenv("PORT")
    if not port:
        return None
    server = ThreadingHTTPServer(("0.0.0.0", int(port)), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return int(port)
