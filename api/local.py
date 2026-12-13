import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

from app import lambda_handler


class Handler(BaseHTTPRequestHandler):
    def respond(self):
        parsed = urlsplit(self.path)
        body = b""
        if self.command == "POST":
            size = int(self.headers.get("content-length", "0"))
            if size > 65536:
                self.send_error(413)
                return
            body = self.rfile.read(size)
        event = {
            "rawPath": parsed.path,
            "queryStringParameters": {key: values[-1] for key, values in parse_qs(parsed.query, keep_blank_values=True).items()},
            "headers": dict(self.headers.items()),
            "body": body.decode("utf-8"),
            "requestContext": {"http": {"method": self.command}},
        }
        response = lambda_handler(event, None)
        result = response.get("body", "")
        encoded = result.encode("utf-8") if isinstance(result, str) else json.dumps(result).encode("utf-8")
        self.send_response(response.get("statusCode", 200))
        for key, value in response.get("headers", {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    do_GET = respond
    do_POST = respond


if __name__ == "__main__":
    os.environ.setdefault("MODE", "demo")
    port = int(os.environ.get("PORT", "8000"))
    print(f"Safe2Pey demo: http://localhost:{port}/safe2pey", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
