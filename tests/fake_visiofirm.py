"""A VisioFirm in a few lines, for what the real one is not made to do."""

from __future__ import annotations

import contextlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class _Answers(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _send(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _answer(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        path = self.path.removeprefix("/api/v1")
        self.server.asked.append(path)
        if path == "/agent/tools/slow":
            self.server.started.release()
            self.server.finish.wait(10)
        if not self.headers.get("Authorization", "").startswith("Bearer vfp_") or self.server.revoked:
            self._send(401, {"detail": "Not signed in"})
        elif path in self.server.answers:
            self._send(200, self.server.answers[path])
        else:
            self._send(404, {"detail": "No such tool"})

    do_GET = do_POST = _answer


@contextlib.contextmanager
def fake_visiofirm(**answers):
    """Its address, and the server, which has the paths ``asked`` for. A token is good when it starts with vfp_."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Answers)
    server.daemon_threads = True
    server.asked = []
    server.revoked = False
    # A call of the tool "slow" says it has started, and ends when told to.
    server.started, server.finish = threading.Semaphore(0), threading.Event()
    server.answers = {
        "/health": {"version": "2.0.0"},
        "/me": {"username": "someone"},
        "/agent/tools": [],
        "/agent/sessions": {"id": "s1"},
        "/agent/tools/ok": {"content": [{"type": "text", "text": "done"}]},
        "/agent/tools/slow": {"content": [{"type": "text", "text": "done"}]},
        **{f"/{name.replace('__', '/')}": answer for name, answer in answers.items()},
    }
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", server
    finally:
        server.finish.set()
        server.shutdown()
        server.server_close()
