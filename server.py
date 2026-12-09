"""
Run:  python3 server.py
Then open the address it prints on your iPhone or iPad (same Wi-Fi as this Mac),
or http://localhost:8787 on the Mac itself.
Use --local to keep it reachable from this Mac only.
Optional env vars:
  ANTHROPIC_API_KEY   AI summaries + daily brief (Claude API)
  X_BEARER_TOKEN      X post counts per story (needs a paid X API tier)
  PORT                default 8787
"""

import json
import os
import socket
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import aggregator

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("PORT", "8787"))

_state = {"data": None, "building": False, "error": None}
_lock = threading.Lock()


def refresh():
    with _lock:
        if _state["building"]:
            return
        _state["building"] = True
    try:
        data = aggregator.build(log=lambda m: print("[current]", m, flush=True))
        _state["data"] = data
        _state["error"] = None
    except Exception as e:
        _state["error"] = f"{type(e).__name__}: {e}"
        print("[current] build failed:", _state["error"], flush=True)
    finally:
        _state["building"] = False


def auto_refresh_loop():
    while True:
        refresh()
        mins = (_state["data"] or {}).get("settings", {}).get("refresh_minutes", 10)
        time.sleep(mins * 60)


STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/icon-180.png": ("icon-180.png", "image/png"),
    "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png"),
    "/icon-512.png": ("icon-512.png", "image/png"),
}


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))  # no packet is sent; just picks the Wi-Fi interface
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in STATIC:
            name, ctype = STATIC[path]
            with open(os.path.join(HERE, "static", name), "rb") as f:
                return self._send(200, f.read(), ctype)
        if path in ("/api/news", "/api/news/"):
            if "refresh=1" in self.path and not _state["building"]:
                threading.Thread(target=refresh, daemon=True).start()
                time.sleep(0.05)
            payload = {"building": _state["building"], "error": _state["error"], "data": _state["data"]}
            return self._send(200, json.dumps(payload).encode(), "application/json")
        self._send(404, b"not found", "text/plain")


def main():
    threading.Thread(target=auto_refresh_loop, daemon=True).start()
    local_only = "--local" in sys.argv
    srv = ThreadingHTTPServer(("127.0.0.1" if local_only else "0.0.0.0", PORT), Handler)
    url = f"http://localhost:{PORT}"
    print(f"[current] on this Mac:      {url}", flush=True)
    ip = None if local_only else lan_ip()
    if ip:
        print(f"[current] on iPhone / iPad: http://{ip}:{PORT}   (same Wi-Fi)", flush=True)
        print("[current] in Safari tap Share > Add to Home Screen to install it as an app", flush=True)
    print("[current] Ctrl+C to stop", flush=True)
    if "--no-browser" not in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
