"""Offline packaging and serving checks for the synthetic browser SDK."""

import hashlib
import importlib.util
import json
from pathlib import Path
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / "k8s/otel-demo/files"
spec = importlib.util.spec_from_file_location("rum_server", FILES / "rum_server.py")
rum = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rum)


class RumAssetTests(unittest.TestCase):
    def test_dashboard_describes_mixed_historical_and_new_values(self):
        dashboard = json.loads((ROOT / "fabric/dashboards/rum.json").read_text(encoding="utf-8"))
        tiles = {tile.get("title"): tile for tile in dashboard["tiles"]}
        self.assertIn("historical", tiles["Interaction latency (mixed INP methods)"]["description"])
        self.assertIn("mix", tiles["Browser performance (ms)"]["description"])
        self.assertIn("mix", dashboard["tiles"][0]["markdownText"])

    def test_vendored_bundle_is_served_and_in_chart_checksum(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), rum.make_handler("http://gateway:8080", "", FILES))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/web-vitals.js") as response:
                self.assertEqual(response.headers.get_content_type(), "text/javascript")
                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(response.read(), (FILES / "web-vitals.js").read_bytes())
        finally:
            server.shutdown()
            server.server_close()
        template = (ROOT / "k8s/otel-demo/templates/rum.yaml").read_text()
        self.assertEqual(hashlib.sha256((FILES / "web-vitals.js").read_bytes()).hexdigest(),
                         "8890ec954757ea8e4801f49958afb76e2b8837c47fec5b16598fc20cbd49c220")
        self.assertIn('(.Files.Get "files/web-vitals.js")', template.splitlines()[1])
        self.assertIn('    {{- .Files.Get "files/web-vitals.js" | nindent 4 }}', template)
        html = (FILES / "rum.html").read_text()
        self.assertLess(html.index('src="/web-vitals.js"'), html.index('src="/rum.js"'))
        self.assertTrue((FILES / "web-vitals.LICENSE").read_text().lstrip().startswith("Apache License"))


if __name__ == "__main__":
    unittest.main()
