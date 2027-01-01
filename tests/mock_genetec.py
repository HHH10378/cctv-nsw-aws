"""Standalone Mock Genetec Security Center Web SDK server for local testing."""

from __future__ import annotations

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class MockGenetecState:
    def __init__(self) -> None:
        self.expected_user = "sdk_user"
        self.expected_pass = "sdk_pass"
        self.valid_tokens: set[str] = set()
        self.token_seq = 0
        self.custom_events: list[dict[str, Any]] = []
        self.alarms: list[dict[str, Any]] = []
        self.bookmarks: list[dict[str, Any]] = []


def make_handler(state: MockGenetecState) -> type[BaseHTTPRequestHandler]:
    class MockGenetecHandler(BaseHTTPRequestHandler):
        def _send_json(self, payload: Any, status: int = 200) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            n = int(self.headers.get("Content-Length") or "0")
            if n <= 0:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))

        def _is_authorized(self) -> bool:
            auth = self.headers.get("Authorization") or ""
            if not auth.startswith("Bearer "):
                return False
            token = auth.split(" ", 1)[1].strip()
            return token in state.valid_tokens

        def do_POST(self) -> None:
            if self.path == "/api/webtoken":
                auth = self.headers.get("Authorization") or ""
                if not auth.startswith("Basic "):
                    self._send_json({"error": "missing basic auth"}, status=401)
                    return
                decoded = base64.b64decode(auth.split(" ", 1)[1]).decode("utf-8")
                user, _, pwd = decoded.partition(":")
                if user != state.expected_user or pwd != state.expected_pass:
                    self._send_json({"error": "invalid credentials"}, status=401)
                    return
                state.token_seq += 1
                tok = f"mock-genetec-token-{state.token_seq}"
                state.valid_tokens.add(tok)
                self._send_json({"token": tok, "expires_in": 300})
                return

            if not self._is_authorized():
                self._send_json({"error": "invalid or expired bearer token"}, status=401)
                return

            payload = self._read_json()
            if self.path == "/api/events/custom":
                state.custom_events.append(payload)
                self._send_json({"ok": True, "id": len(state.custom_events)}, status=202)
                return

            if self.path == "/api/alarms/trigger":
                state.alarms.append(payload)
                self._send_json({"ok": True, "id": len(state.alarms)}, status=202)
                return

            if self.path == "/api/bookmarks":
                state.bookmarks.append(payload)
                self._send_json({"ok": True, "id": len(state.bookmarks)}, status=201)
                return

            self._send_json({"error": "not found"}, status=404)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    return MockGenetecHandler


def start_mock_server(
    host: str = "127.0.0.1", port: int = 0
) -> tuple[ThreadingHTTPServer, MockGenetecState, threading.Thread]:
    state = MockGenetecState()
    server = ThreadingHTTPServer((host, port), make_handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, state, thread


if __name__ == "__main__":
    srv, _st, _th = start_mock_server("127.0.0.1", 4590)
    print("Mock Genetec Web SDK listening on http://127.0.0.1:4590")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.server_close()
