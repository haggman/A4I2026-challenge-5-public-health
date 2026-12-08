"""Local dev server for the Health Van Planner UI.

Serves this folder and forwards /agent/* to the deployed ADK agent, so the browser only ever
talks to one origin. The agent rejects browser requests from other origins ("origin not
allowed"); a server-to-server request carries no Origin header, so it goes through.

    python3 serve.py                      # http://localhost:8080
    AGENT_URL=https://... PORT=9000 python3 serve.py
"""
import http.server
import os
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT_URL = os.environ.get("AGENT_URL", "https://clinic-planner-214780842367.us-east1.run.app").rstrip("/")
PORT = int(os.environ.get("PORT", "8080"))
PREFIX = "/agent"


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=HERE, **kw)

    def _proxy(self):
        url = AGENT_URL + (self.path[len(PREFIX):] or "/")
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items()
                   if k.lower() in ("content-type", "accept")}
        req = urllib.request.Request(url, data=body, headers=headers, method=self.command)
        try:
            resp = urllib.request.urlopen(req, timeout=600)
        except urllib.error.HTTPError as e:
            resp = e
        except urllib.error.URLError as e:
            self.send_error(502, f"Agent unreachable: {e.reason}")
            return
        self.send_response(resp.status)
        self.send_header("Content-Type", resp.headers.get("Content-Type", "application/json"))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        # Stream chunk by chunk so server-sent events reach the page as they happen.
        while True:
            chunk = resp.read1(65536) if hasattr(resp, "read1") else resp.read(65536)
            if not chunk:
                break
            self.wfile.write(chunk)
            self.wfile.flush()

    def end_headers(self):
        # Dev server: always serve the latest file, so edits show up on reload.
        if not self.path.startswith(PREFIX + "/"):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def do_GET(self):
        if self.path.startswith(PREFIX + "/"):
            return self._proxy()
        return super().do_GET()

    def do_POST(self):
        if self.path.startswith(PREFIX + "/"):
            return self._proxy()
        self.send_error(405)

    def do_DELETE(self):
        if self.path.startswith(PREFIX + "/"):
            return self._proxy()
        self.send_error(405)


if __name__ == "__main__":
    try:
        server = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError as e:
        if e.errno in (48, 98):  # address already in use (macOS, Linux)
            raise SystemExit(f"Port {PORT} is already in use, probably by another copy of this server.\n"
                             f"Stop it with: pkill -f serve.py   or pick another port: PORT=8081 python3 serve.py")
        raise
    print(f"Health Van Planner on http://localhost:{PORT}  (agent: {AGENT_URL})")
    server.serve_forever()
