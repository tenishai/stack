"""cabal over HTTP: the two calls `cbl` made for the installer, made by the
installer itself. A stranger no longer builds a cabal venv to get a binary
that was called twice (the stranger run, 2026-11-30)."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from stack.clients import HttpCabal, ToolError


class _Cabal(BaseHTTPRequestHandler):
    seen: list[tuple[str, dict, str]] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0")) or "{}"))
        self.seen.append((self.path, body, self.headers.get("Authorization", "")))
        if self.path == "/auth/bootstrap":
            if body.get("code") != "ABC123":
                return self._send(401, {"detail": "unknown or expired bootstrap code"})
            return self._send(200, {"access_token": "op.tok.en", "persona": None})
        if self.path == "/admin/token/mint-service":
            if self.headers.get("Authorization") != "Bearer op.tok.en":
                return self._send(401, {"detail": "not an operator"})
            return self._send(200, {"access_token": "h.svc.s", "sub": body["sub"], "scope": body["scope"],
                                    "aud": body["aud"], "expires_at": "later"})
        return self._send(404, {"detail": "no"})

    def _send(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):  # quiet
        pass


@pytest.fixture
def cabal():
    _Cabal.seen = []
    srv = HTTPServer(("127.0.0.1", 0), _Cabal)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield HttpCabal(f"http://127.0.0.1:{srv.server_port}")
    srv.shutdown()


def test_login_trades_the_code_and_mint_uses_the_token(cabal):
    cabal.login(" abc123 ")                                  # as cbl does: stripped, upper-cased
    assert cabal.mint("service:liminal", "secrets-fetch", 90) == "h.svc.s"
    assert _Cabal.seen[0] == ("/auth/bootstrap", {"code": "ABC123"}, "")
    path, body, auth = _Cabal.seen[1]
    assert path == "/admin/token/mint-service" and auth == "Bearer op.tok.en"
    assert body == {"sub": "service:liminal", "scope": ["secrets-fetch"], "aud": "cabal-core", "ttl_days": 90}


def test_a_refused_code_and_a_mint_without_login_are_sentences(cabal):
    with pytest.raises(ToolError, match="cabal login failed: unknown or expired bootstrap code"):
        cabal.login("NOPE00")
    with pytest.raises(ToolError, match="not logged in"):
        cabal.mint("service:kobo", "operator", 90)
