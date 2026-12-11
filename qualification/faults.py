"""Scoped HTTP outage injection. Other requests reach the real remote LLM."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

import requests


@contextmanager
def remote_outage(upstream, request_number):
    """Return HTTP 503 for exactly one request without stopping remote Strata."""
    if request_number < 2:
        raise ValueError("An outage must follow at least one remote request")
    evidence = []
    lock = threading.Lock()
    count = 0

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # Never log request bodies or authorization headers.

        def do_POST(self):
            nonlocal count
            body = self.rfile.read(int(self.headers["Content-Length"]))
            with lock:
                count += 1
                number = count
            injected = number == request_number
            content_type = "application/json"
            if injected:
                status = 503
                content = b'{"error":{"type":"qualification_fault","message":"intentional remote outage"}}'
            else:
                headers = {key: self.headers[key] for key in ("Authorization", "Content-Type")
                           if key in self.headers}
                try:
                    response = requests.post(upstream, data=body, headers=headers,
                                             timeout=600, allow_redirects=False)
                    status, content = response.status_code, response.content
                    content_type = response.headers.get("Content-Type", content_type)
                except requests.RequestException:
                    status, content = 502, b'{"error":"upstream connection failed"}'
            with lock:
                evidence.append({"request": number, "status": status, "injected": injected})
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1/chat/completions", evidence
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
