"""Internal, keyless HTTP adapter for the fixed synthetic fixture transformations."""
import json
import signal
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

from fixture_gateway import transform

MAX_FIXTURE = 32768


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def reply(self, status, body):
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        self.reply(200 if self.path == "/health" else 404, {"service": "fixture-gateway"})

    def do_POST(self):
        if self.path != "/fixtures":
            self.reply(404, {"error": "Unknown endpoint"})
            return
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= MAX_FIXTURE:
                raise ValueError
            results = transform(json.loads(self.rfile.read(size)))
        except (ValueError, KeyError, TypeError, IndexError, AttributeError, TimeoutError):
            self.reply(400, {"error": "Invalid synthetic fixture"})
            return
        self.reply(200, results)


def main():
    with HTTPServer(("0.0.0.0", 8090), Handler) as server:
        signal.signal(signal.SIGTERM, lambda *_: Thread(target=server.shutdown, daemon=True).start())
        server.serve_forever()


if __name__ == "__main__":
    main()
