import http.client
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

from wa_sender import server
from wa_sender.config import load_config
from wa_sender.server import DevicePool, make_handler


class HttpTests(unittest.TestCase):
    def start(self, origins=(), token=None):
        cfg = load_config()
        cfg["cors_origins"] = list(origins)
        cfg["token"] = token
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cfg, DevicePool(cfg)))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.port = httpd.server_address[1]

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp, data

    def test_no_origin_works_as_before(self):
        self.start()
        resp, data = self.request("GET", "/health")
        self.assertEqual(resp.status, 200)
        self.assertIsNone(resp.getheader("Access-Control-Allow-Origin"))

    def test_preflight_allowed_origin(self):
        self.start(["http://localhost:3000"])
        resp, _ = self.request("OPTIONS", "/send", headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
            "Access-Control-Request-Private-Network": "true"})
        self.assertEqual(resp.status, 204)
        self.assertEqual(resp.getheader("Access-Control-Allow-Origin"), "http://localhost:3000")
        self.assertIn("POST", resp.getheader("Access-Control-Allow-Methods"))
        self.assertEqual(resp.getheader("Access-Control-Allow-Headers"), "content-type")
        self.assertEqual(resp.getheader("Access-Control-Allow-Private-Network"), "true")

    def test_actual_request_gets_cors_header(self):
        self.start(["http://localhost:3000"])
        resp, data = self.request("GET", "/health", headers={"Origin": "http://localhost:3000"})
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.getheader("Access-Control-Allow-Origin"), "http://localhost:3000")

    def test_other_origin_rejected_even_without_preflight(self):
        self.start(["http://localhost:3000"])
        with mock.patch.object(server, "handle_send") as send:
            resp, data = self.request("POST", "/send", body=json.dumps(
                {"number": "+972501234567", "message": "hi"}),
                headers={"Origin": "https://evil.example", "Content-Type": "text/plain"})
            send.assert_not_called()
        self.assertEqual(resp.status, 403)
        resp, _ = self.request("OPTIONS", "/send", headers={"Origin": "https://evil.example"})
        self.assertEqual(resp.status, 403)

    def test_wildcard(self):
        self.start(["*"])
        resp, _ = self.request("GET", "/health", headers={"Origin": "safari-web-extension://abc"})
        self.assertEqual(resp.getheader("Access-Control-Allow-Origin"), "safari-web-extension://abc")

    def test_extension_scheme_wildcard(self):
        self.start(["safari-web-extension://*"])
        resp, _ = self.request("OPTIONS", "/devices",
                               headers={"Origin": "safari-web-extension://d87d2b52-241a"})
        self.assertEqual(resp.status, 204)
        resp, _ = self.request("OPTIONS", "/devices", headers={"Origin": "https://evil.example"})
        self.assertEqual(resp.status, 403)

    def test_preflight_needs_no_token_but_requests_do(self):
        self.start(["http://localhost:3000"], token="secret")
        resp, _ = self.request("OPTIONS", "/devices", headers={"Origin": "http://localhost:3000"})
        self.assertEqual(resp.status, 204)
        resp, _ = self.request("GET", "/health", headers={"Origin": "http://localhost:3000"})
        self.assertEqual(resp.status, 401)
        self.assertEqual(resp.getheader("Access-Control-Allow-Origin"), "http://localhost:3000")


if __name__ == "__main__":
    unittest.main()
