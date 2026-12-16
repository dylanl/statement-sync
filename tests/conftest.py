import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

PDF = lambda n: b"%PDF-1.4\n% fake statement " + n.encode() + b"\n%%EOF"

BANK_HTML = """<html><body>
<h1>Statements</h1>
<table>
 <tr><td>Brokerage ...1234</td><td>January 31, 2026</td><td><a href="/files/jan.pdf">PDF</a></td></tr>
 <tr><td>Brokerage ...1234</td><td>02/28/2026</td><td><a href="/dl?id=feb">Download</a></td></tr>
 <tr><td>Brokerage ...1234</td><td>Mar 2026</td><td><button onclick="window.open('/view/mar')">View statement</button></td></tr>
 <tr><td>2025 Form 1099-B Tax document</td><td>Feb 14, 2026</td><td><a href="/files/tax.pdf">PDF</a></td></tr>
 <tr><td>Annual privacy notice</td><td>Dec 1, 2025</td><td><a href="/files/privacy-notice.pdf">PDF</a></td></tr>
</table>
<a href="/privacy">Privacy policy</a>
<a href="/help">Help with statements</a>
<a href="/notice-of-changes">Notice of changes to your account</a>
</body></html>"""


class FakeServer:
    """One HTTP server that plays both a bank website and Paperless-ngx."""

    def __init__(self):
        self.objects = {"correspondents": [], "tags": [], "document_types": []}
        self.documents = []  # list of dicts with fields + checksum
        self.require_cookie = True
        srv = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body, ct="application/json", extra=None):
                if isinstance(body, (dict, list)):
                    body = json.dumps(body).encode()
                elif isinstance(body, str):
                    body = body.encode()
                self.send_response(code)
                self.send_header("Content-Type", ct)
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _logged_in(self):
                return "session=ok" in (self.headers.get("Cookie") or "")

            def do_GET(self):
                p = self.path
                if p.startswith("/api/"):
                    return srv.api_get(self)
                if p == "/login":
                    return self._send(200, '<form><input type=password></form>', "text/html",
                                      {"Set-Cookie": "session=ok; Path=/; Max-Age=3600"})
                if not self._logged_in() and srv.require_cookie:
                    self.send_response(302); self.send_header("Location", "/login"); self.end_headers(); return
                if p == "/statements":
                    return self._send(200, BANK_HTML, "text/html")
                if p == "/files/jan.pdf":
                    return self._send(200, PDF("jan"), "application/pdf")
                if p == "/files/privacy-notice.pdf":
                    return self._send(200, PDF("privacy"), "application/pdf")
                if p in ("/privacy", "/notice-of-changes"):
                    return self._send(200, "<html>our privacy policy</html>", "text/html")
                if p == "/files/tax.pdf":
                    return self._send(200, PDF("tax"), "application/pdf")
                if p == "/dl?id=feb":
                    return self._send(200, PDF("feb"), "application/pdf",
                                      {"Content-Disposition": 'attachment; filename="feb.pdf"'})
                if p == "/view/mar":
                    return self._send(200, PDF("mar"), "application/pdf")
                return self._send(404, "nope", "text/plain")

            def do_POST(self):
                return srv.api_post(self)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    # --- fake Paperless --------------------------------------------------
    def api_get(self, h):
        if h.headers.get("Authorization") != "Token testtoken":
            return h._send(401, {"detail": "auth"})
        path, _, qs = h.path.partition("?")
        params = dict(kv.split("=", 1) for kv in qs.split("&") if "=" in kv)
        kind = path.strip("/").split("/")[1]
        if kind == "documents":
            docs = self.documents
            if "checksum__iexact" in params:
                docs = [d for d in docs if d["checksum"] == params["checksum__iexact"]]
            return h._send(200, {"count": len(docs), "results": docs})
        name = params.get("name__iexact", "").replace("+", " ").replace("%20", " ").lower()
        res = [o for o in self.objects[kind] if o["name"].lower() == name]
        return h._send(200, {"count": len(res), "results": res})

    def api_post(self, h):
        import hashlib
        length = int(h.headers.get("Content-Length", 0))
        body = h.rfile.read(length)
        kind = h.path.strip("/").split("/")[1]
        if kind == "documents":
            pdf = body[body.index(b"%PDF"): body.index(b"%%EOF") + 5]
            fields = dict(re.findall(rb'name="(\w+)"\r\n\r\n([^\r]*)', body))
            tags = re.findall(rb'name="tags"\r\n\r\n([^\r]*)', body)
            doc = {k.decode(): v.decode() for k, v in fields.items()}
            doc["tags"] = [t.decode() for t in tags]
            doc["checksum"] = hashlib.md5(pdf).hexdigest()
            self.documents.append(doc)
            return h._send(200, '"task-%d"' % len(self.documents))
        obj = json.loads(body)
        obj["id"] = len(self.objects[kind]) + 1
        self.objects[kind].append(obj)
        return h._send(201, obj)


@pytest.fixture
def server():
    s = FakeServer()
    yield s
    s.httpd.shutdown()
