#!/usr/bin/env python3
"""Serve this folder (index.html) and launch games with your own hulusport token.

Usage:
  HULU_TOKEN=... python3 serve.py [port]      # then open http://localhost:8765
  Windows PowerShell:  $env:HULU_TOKEN = "..."; py serve.py

At startup it asks hulusport whether the token is valid and says so.
GET /launch/<slug> asks hulusport for a fresh launcher_url for that game and
returns {"slug": ..., "url": ...}. The token stays in this process; the page
never sees it. Without a valid token the page still loads, but launching fails.
"""
import csv
import functools
import http.server
import json
import os
import sys
import urllib.error
import urllib.parse

import hulu_virtual as hv

HERE = os.path.dirname(os.path.abspath(__file__))
CSV_PATH = os.path.join(HERE, "data", "virtual_games.csv")


def known_slugs():
    with open(CSV_PATH, encoding="utf-8") as f:
        return {g["slug"] for g in csv.DictReader(f)}


def hulu_token():
    """HULU_TOKEN without stray spaces or quotes or a "Token " prefix copied from DevTools."""
    t = os.environ.get("HULU_TOKEN", "").strip().strip('"').strip("'").strip()
    return t[len("token "):].strip() if t.lower().startswith("token ") else t


def rejection(err):
    """hulusport's reason for an HTTPError, e.g. 'Invalid token.'."""
    body = err.read().decode("utf-8", "replace")
    try:
        return json.loads(body).get("detail") or body[:200]
    except ValueError:
        return body[:200] or err.reason


def check_token(token):
    """Ask hulusport (read-only unread-count call) whether the token is valid."""
    if not token:
        return "HULU_TOKEN is not set: games will not open."
    try:
        hv.get("/notifications/inbox/unread-count/", token=token)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return (f"hulusport rejected HULU_TOKEN ({rejection(e)}): games will not open.\n"
                    "Copy your real token from DevTools and restart serve.py.")
        return f"could not check HULU_TOKEN (hulusport said {e.code}); games may still open."
    except Exception as e:
        return f"could not check HULU_TOKEN ({e}); games may still open."
    return "HULU_TOKEN accepted by hulusport: games will open."


class Handler(http.server.SimpleHTTPRequestHandler):
    slugs = known_slugs()

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path.startswith("/launch/"):
            self.launch(urllib.parse.unquote(path[len("/launch/"):]))
        else:
            super().do_GET()

    def launch(self, slug):
        token = hulu_token()
        if slug not in self.slugs:
            return self.send_json(404, {"slug": slug, "error": "unknown game"})
        if not token:
            return self.send_json(401, {"slug": slug, "error": "Start serve.py with HULU_TOKEN set to your own token."})
        try:
            url = hv.launch(slug, token).get("launcher_url")
        except urllib.error.HTTPError as e:
            reason = rejection(e)
            if e.code in (401, 403):
                return self.send_json(401, {"slug": slug, "error": f"hulusport rejected HULU_TOKEN ({reason}). "
                                                                   "Restart serve.py with your real token."})
            return self.send_json(502, {"slug": slug, "error": f"hulusport said {e.code}: {reason}"})
        except Exception as e:
            return self.send_json(502, {"slug": slug, "error": str(e)})
        if not url:
            return self.send_json(502, {"slug": slug, "error": "no launcher_url returned"})
        self.send_json(200, {"slug": slug, "url": url})

    def send_json(self, status, obj):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    handler = functools.partial(Handler, directory=HERE)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    print(f"http://localhost:{port}")
    print(check_token(hulu_token()), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
