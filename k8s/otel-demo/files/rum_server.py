#!/usr/bin/env python3
"""Internal synthetic storefront; browsers send telemetry directly to Azure."""

import json
import os
from pathlib import Path
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.error
import urllib.parse
import urllib.request
import uuid

TRACEPARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-(?:00|01)$")


def request_context(headers):
    value = headers.get("traceparent")
    if value:
        match = TRACEPARENT.fullmatch(value)
        if not match or int(match[1], 16) == 0 or int(match[2], 16) == 0:
            raise ValueError("Invalid trace context.")
        trace_id = match[1]
    else:
        trace_id = uuid.uuid4().hex
        value = f"00-{trace_id}-{uuid.uuid4().hex[:16]}-01"
    run_id = str(uuid.uuid4())
    for item in headers.get("baggage", "").split(","):
        key, _, candidate = item.strip().partition("=")
        if key == "demo.run_id":
            try:
                run_id = str(uuid.UUID(candidate))
            except ValueError:
                raise ValueError("Invalid synthetic run ID.") from None
    return trace_id, {"traceparent": value, "baggage": f"demo.run_id={run_id}"}


def make_handler(gateway_url, connection_string, asset_dir):
    gateway = urllib.parse.urlparse(gateway_url)
    if (gateway.scheme not in ("http", "https") or not gateway.hostname
            or gateway.username or gateway.password or gateway.query or gateway.fragment
            or gateway.path not in ("", "/")):
        raise ValueError("Use a gateway origin without credentials, paths or queries.")
    gateway_url = gateway_url.rstrip("/")
    asset_dir = Path(asset_dir)

    class Handler(BaseHTTPRequestHandler):
        def respond(self, status, body, content_type="application/json"):
            payload = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/healthz":
                return self.respond(200, {"status": "ok", "synthetic": True})
            if parsed.path == "/rum-config.json":
                return self.respond(200, {
                    "connectionString": connection_string,
                    "enabled": bool(connection_string),
                    "serviceName": "aks-rum-demo",
                    "synthetic": True,
                })
            if parsed.path in ("/", "/rum.html", "/rum.js", "/web-vitals.js"):
                filename = "rum.html" if parsed.path == "/" else parsed.path[1:]
                try:
                    body = (asset_dir / filename).read_bytes()
                except OSError:
                    return self.respond(503, {"error": "Demo asset unavailable."})
                content_type = "text/javascript" if filename.endswith(".js") else "text/html"
                return self.respond(200, body, f"{content_type}; charset=utf-8")
            if parsed.path != "/api/demo":
                return self.respond(404, {"error": "Not found."})
            query = urllib.parse.parse_qs(parsed.query)
            scenarios = query.get("scenario", [])
            if set(query) != {"scenario"} or len(scenarios) != 1 or scenarios[0] not in ("browse", "checkout"):
                return self.respond(400, {"error": "Choose the browse or checkout scenario."})
            try:
                trace_id, headers = request_context({k.lower(): v for k, v in self.headers.items()})
            except ValueError:
                return self.respond(400, {"error": "Invalid synthetic trace context."})
            scenario = scenarios[0]
            request = urllib.request.Request(f"{gateway_url}/{scenario}", headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    status = response.status
            except urllib.error.HTTPError as exc:
                status = exc.code
                exc.close()
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                status = 502
            self.respond(status, {
                "synthetic": True,
                "scenario": scenario,
                "outcome": "success" if status < 400 else "error",
                "traceId": trace_id,
            })

        def log_message(self, *_args):
            pass

    return Handler


if __name__ == "__main__":
    handler = make_handler(
        os.environ.get("GATEWAY_URL", "http://gateway:8080"),
        os.environ.get("APPLICATIONINSIGHTS_CONNECTION_STRING", ""),
        Path(__file__).parent,
    )
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), handler).serve_forever()
