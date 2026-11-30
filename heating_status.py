import os
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from html import escape
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from ipaddress import IPv4Address, IPv4Network
from threading import Lock, Thread
from time import monotonic


STATUS_PORT = 8080
MAX_CHECK_AGE = 90
PRIVATE_NETWORKS = tuple(IPv4Network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
MESSAGES = {
    "starting": ("Starting", "Waiting for the first thermostat check."),
    "healthy": ("Healthy", "The thermostat confirmed the scheduled target."),
    "unhealthy": ("Needs attention", "The thermostat check failed or control is paused. See the container logs."),
    "stale": ("Needs attention", "The scheduler has not completed a recent check."),
}


@dataclass(frozen=True)
class CheckResult:
    healthy: bool
    checked_at: datetime
    monotonic_time: float
    target: int | None


class HeatingHealth:
    def __init__(self):
        self._lock = Lock()
        self._last_check = None

    def record(self, healthy, checked_at, target=None):
        with self._lock:
            self._last_check = CheckResult(healthy, checked_at, monotonic(), target)

    def snapshot(self):
        with self._lock:
            last_check = self._last_check
        if last_check is None:
            return "starting", None, None
        if monotonic() - last_check.monotonic_time >= MAX_CHECK_AGE:
            return "stale", last_check.checked_at, None
        state = "healthy" if last_check.healthy else "unhealthy"
        return state, last_check.checked_at, last_check.target


class StatusHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Scheduler logs are sufficient for troubleshooting.
        pass

    def do_GET(self):
        if self.path not in ("/", "/healthz"):
            self.respond(HTTPStatus.NOT_FOUND, "text/plain", "Not found\n")
            return

        state, checked_at, target = self.server.health.snapshot()
        if self.path == "/healthz":
            code = HTTPStatus.OK if state == "healthy" else HTTPStatus.SERVICE_UNAVAILABLE
            self.respond(code, "text/plain", f"{state}\n")
            return

        label, detail = MESSAGES[state]
        checked = checked_at.strftime("%H:%M:%S · %d %b %Y %Z") if checked_at else "Pending"
        temperature = f"{target / 10:.1f} °C" if target is not None else "Unavailable"
        active_window = escape(self.server.active_window())
        self.respond(HTTPStatus.OK, "text/html", f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="refresh" content="15">
  <title>Magnum heating status</title>
  <style>
    :root {{ color-scheme: light dark; font: 1rem/1.5 system-ui, sans-serif; }}
    body {{ margin: 0; background: light-dark(#f4f6f7, #181d21); }}
    main {{ max-width: 32rem; margin: 3rem auto; padding: 0 1.25rem; }}
    h1 {{ font-size: 1.75rem; margin: 0 0 1rem; }}
    dl {{ margin: 0; padding: 0 1.25rem; border: 1px solid light-dark(#ccd3d9, #454f56);
          border-radius: .75rem; background: Canvas; }}
    dl div {{ display: flex; justify-content: space-between; gap: .75rem 1rem;
              flex-wrap: wrap; padding: 1rem 0; }}
    dl div + div {{ border-top: 1px solid light-dark(#ccd3d9, #454f56); }}
    dt {{ font-weight: 600; }} dd {{ margin: 0; }}
    .healthy {{ color: light-dark(#176245, #8bd6af); font-weight: 700; }}
    .unhealthy, .stale {{ color: light-dark(#8a401b, #ffbe9d); font-weight: 700; }}
  </style>
</head>
<body>
  <main>
    <h1>Magnum heating status</h1>
    <dl>
      <div><dt>Service</dt><dd>Running</dd></div>
      <div><dt>Scheduler health</dt><dd class="{state}">{label}</dd></div>
      <div><dt>Current set temperature</dt><dd>{temperature}</dd></div>
      <div><dt>Active time range</dt><dd>{active_window}</dd></div>
      <div><dt>Last thermostat check</dt><dd>{checked}</dd></div>
    </dl>
    <p>{detail}</p>
  </main>
</body>
</html>
""")

    def respond(self, code, content_type, content):
        body = content.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
        )
        self.end_headers()
        self.wfile.write(body)


class StatusServer(HTTPServer):
    def __init__(self, address, health, lan, active_window):
        self.health = health
        self.lan = lan
        self.active_window = active_window
        super().__init__(address, StatusHandler)

    def verify_request(self, request, client_address):
        address = IPv4Address(client_address[0])
        return address.is_loopback or self.lan is None or address in self.lan

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(2)
        return connection, address


def allowed_status_network():
    bind_ip = IPv4Address(os.environ.get("STATUS_BIND_IP", "127.0.0.1"))
    cidr = os.environ.get("STATUS_ALLOWED_CIDR")
    lan = IPv4Network(cidr) if cidr else None
    if lan is not None and not any(lan.subnet_of(network) for network in PRIVATE_NETWORKS):
        raise ValueError("Set STATUS_ALLOWED_CIDR to a private IPv4 subnet.")
    if not bind_ip.is_loopback and (lan is None or bind_ip not in lan):
        raise ValueError("Set STATUS_ALLOWED_CIDR to the local subnet containing STATUS_BIND_IP.")
    return lan


@contextmanager
def serve_status(health, active_window):
    with StatusServer(("0.0.0.0", STATUS_PORT), health, allowed_status_network(), active_window) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield
        finally:
            server.shutdown()
            thread.join()
