#!/usr/bin/env python3
"""BMS smoke check for the v0.3 panel markup. Read-only GET requests only; never prints the password.

Examples (values are placeholders; real ones live outside Git):
  bms-smoke.py --url https://127.0.0.1:8765 --server-name panel.example --cafile /etc/bms/tls/panel.crt \
               --password-file /etc/bms/credentials/panel-password --panel --channels
  bms-smoke.py --url http://127.0.0.1:8799 --password-file ./password --panel      # loopback preview

Exit code 0 when every check passes, 1 otherwise. Standard library only.
"""
import argparse
import base64
import http.client
import json
import re
import socket
import ssl
import sys
from urllib.parse import urlsplit

SECTIONS = ("", "machines", "backups", "services", "sentinel", "automation", "events", "settings")
FONTS = ("inter-400.woff2", "inter-500.woff2", "inter-600.woff2", "inter-700.woff2",
         "jetbrains-mono-500.woff2", "jetbrains-mono-600.woff2")


class Client:
    def __init__(self, url, server_name=None, cafile=None, timeout=10):
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.path not in ("", "/"):
            raise SystemExit("--url must be a bare http(s)://host:port origin")
        self.scheme, self.host = parts.scheme, parts.hostname
        self.port = parts.port or (443 if parts.scheme == "https" else 80)
        self.server_name, self.timeout = server_name or parts.hostname, timeout
        self.context = ssl.create_default_context(cafile=cafile) if self.scheme == "https" else None

    def get(self, path, auth=None):
        if self.scheme == "https":
            client = self

            class Conn(http.client.HTTPSConnection):
                def connect(self):
                    raw = socket.create_connection((client.host, client.port), timeout=client.timeout)
                    self.sock = client.context.wrap_socket(raw, server_hostname=client.server_name)
            conn = Conn(self.server_name, self.port, context=self.context, timeout=self.timeout)
        else:
            conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            conn.request("GET", path, headers={"Authorization": auth} if auth else {})
            response = conn.getresponse()
            return response.status, dict((k.lower(), v) for k, v in response.getheaders()), response.read()
        finally:
            conn.close()


class Report:
    def __init__(self):
        self.failed = 0

    def check(self, name, ok, detail=""):
        print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" — {detail}" if detail else ""))
        self.failed += not ok


def basic(user, password):
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def text_of(fragment):
    return re.sub(r"<[^>]+>", "", fragment).strip()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", default="https://127.0.0.1:8765")
    ap.add_argument("--server-name", help="TLS server name (SNI and certificate check)")
    ap.add_argument("--cafile", help="pinned panel certificate or CA bundle")
    ap.add_argument("--user", default="operator")
    ap.add_argument("--password-file")
    ap.add_argument("--panel", action="store_true", help="auth, all sections, fonts, CSP, dashboard markers")
    ap.add_argument("--channels", action="store_true", help="Telegram and Watchdog state from Ustawienia")
    ap.add_argument("--allow-not-live", action="store_true", help="do not fail when the scheduler is not live (preview)")
    args = ap.parse_args(argv)
    client, report = Client(args.url, args.server_name, args.cafile), Report()

    status, _, body = client.get("/healthz")
    try:
        health = json.loads(body)
    except ValueError:
        health = {}
    report.check("healthz", status == 200 and health.get("ok") is True,
                 f"{status} checks={health.get('configured_checks')}")
    if not (args.panel or args.channels):
        return 1 if report.failed else 0
    if not args.password_file:
        raise SystemExit("--password-file is required for --panel/--channels")
    with open(args.password_file, encoding="utf-8") as stream:
        auth = basic(args.user, stream.read().strip())

    if args.panel:
        report.check("no-auth / -> 401", client.get("/")[0] == 401)
        report.check("wrong-auth / -> 401", client.get("/", basic(args.user, "wrong-password-0123456789"))[0] == 401)
        pages = {}
        for section in SECTIONS:
            status, headers, body = client.get("/" + section, auth)
            pages[section] = body.decode("utf-8", "replace")
            csp = headers.get("content-security-policy", "")
            report.check(f"/{section} 200 + CSP", status == 200 and "font-src 'self'" in csp
                         and "default-src 'none'" in csp and "<script" not in pages[section], str(status))
        for name in FONTS:
            status, headers, body = client.get(f"/static/fonts/{name}")
            report.check(f"font {name}", status == 200 and headers.get("content-type") == "font/woff2" and body[:4] == b"wOF2")
        html = pages[""]
        ring = re.search(r'<svg width="128"[^>]*role="img" aria-label="([^"]+)"', html)
        report.check("dashboard ring", bool(ring), ring.group(1) if ring else "not found")
        live = re.search(r'<span class="live( off)?"[^>]*><i></i>([^<]+)</span>', html)
        is_live = bool(live) and not live.group(1)
        report.check("live marker", bool(live) and (is_live or args.allow_not_live), live.group(2) if live else "not found")
        headline = re.search(r'<h1 class="([A-Z]+)">([^<]+)</h1>', html)
        report.check("headline", bool(headline), f"{headline.group(2)} ({headline.group(1)})" if headline else "not found")
        kpis = re.findall(r'<span class="kn">([^<]+)</span><span class="big[^"]*">(.*?)</span></span>', html)
        report.check("KPI rows", len(kpis) == 4, "; ".join(f"{k}: {text_of(v)}" for k, v in kpis))
        configured = sum("źródło nieskonfigurowane" not in v for _, v in kpis)
        strips = len(re.findall(r'<span class="strip[^"]*" role="img" aria-label="[^"]+ostatnie 24 godziny', html))
        report.check("24 h strips labelled", strips == configured, f"{strips} of {configured} configured sources")

    if args.channels:
        settings = client.get("/settings", auth)[2].decode("utf-8", "replace")
        for name in ("Telegram", "Watchdog"):
            m = re.search(r'<div class="kv"><span>' + name + r'</span><span>([^<]*)</span></div>', settings)
            value = m.group(1) if m else "not found"
            report.check(f"channel {name}", bool(m) and value not in ("Nie skonfigurowano", "Błąd", "Błąd wysyłki",
                                                                         "Błąd kanału", "Brak danych dostępu"), value)
    print("RESULT", "FAIL" if report.failed else "PASS", f"({report.failed} failed)")
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
