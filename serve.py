#!/usr/bin/env python3
"""Serve this folder (index.html) and launch games with your own hulusport token.

Usage:
  python3 serve.py [port]       # Windows: py serve.py      then open http://localhost:8765

At startup it asks for your hulusport token (hidden input) and checks it with
hulusport, asking again until it is accepted. You can also pass it in the
HULU_TOKEN environment variable; it is only asked for if that one is rejected.

GET /launch/<slug> asks hulusport for a fresh launcher_url for that game and
returns {"slug": ..., "url": ...}. The token stays in this process; the page
never sees it. Without a valid token the page still loads, but launching fails.
"""
import csv
import functools
import getpass
import http.server
import json
import os
import sys
import urllib.error
import urllib.parse

import hulu_virtual as hv

HERE = os.path.dirname(os.path.abspath(__file__))
CSV_PATH = os.path.join(HERE, "data", "virtual_games.csv")
TOKEN = ""  # set by main()

HOW_TO = """\
hulusport only opens games for a logged-in player, so serve.py needs your own login token.
To copy it:
  1. Log in at https://hulusport.com in Chrome or Edge and press F12.
  2. Open the Application tab. On the left, under Storage > Local storage,
     click https://hulusport.com.
  3. Click the row mulasport_session, double-click its Value, press Ctrl+A, Ctrl+C,
     then Esc (so nothing is changed).
  4. Paste it below and press Enter. It stays hidden; the token is taken out of it.
"""


def known_slugs():
    with open(CSV_PATH, encoding="utf-8") as f:
        return {g["slug"] for g in csv.DictReader(f)}


def clean_token(raw):
    """The bare token from what was copied out of DevTools: the token itself, "Token <token>",
    "Authorization: Token <token>", or the site's whole mulasport_session value {"token": ...}."""
    t = raw.strip()
    if t.startswith("{"):
        try:
            t = str(json.loads(t).get("token") or "")
        except (ValueError, AttributeError):
            pass
    t = t.strip().strip("\"'").strip()
    for prefix in ("authorization:", "token "):
        if t.lower().startswith(prefix):
            t = t[len(prefix):].strip()
    return t


def rejection(err):
    """hulusport's reason for an HTTPError, e.g. 'Invalid token.'."""
    body = err.read().decode("utf-8", "replace")
    try:
        return json.loads(body).get("detail") or body[:200]
    except ValueError:
        return body[:200] or err.reason


def check_token(token):
    """Ask hulusport (read-only unread-count call) whether the token is valid.

    Returns (ok, message): ok is True if accepted, False if missing or rejected,
    None if hulusport could not be asked.
    """
    if not token:
        return False, "No token: games will not open."
    try:
        hv.get("/notifications/inbox/unread-count/", token=token)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return False, f"hulusport rejected the token ({rejection(e)})."
        return None, f"Could not check the token (hulusport said {e.code}); games may still open."
    except Exception as e:
        return None, f"Could not check the token ({e}); games may still open."
    return True, "Token accepted by hulusport: games will open."


def interactive():
    """True when someone can type at a prompt. On Windows, NUL claims to be a tty, so ask the console."""
    if not (sys.stdin and sys.stdin.isatty()):
        return False
    if os.name != "nt":
        return True
    import ctypes
    import msvcrt
    mode = ctypes.c_uint32()
    handle = msvcrt.get_osfhandle(sys.stdin.fileno())
    return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))


def ask_token():
    """Ask for the token until hulusport accepts it. Returns it, or "" if skipped."""
    print(HOW_TO)
    while True:
        prompt = "Token (or just Enter to skip): "
        try:
            try:
                raw = getpass.getpass(prompt, echo_char="*")
            except TypeError:  # Python before 3.14 has no echo_char
                raw = getpass.getpass(prompt)
        except EOFError:
            print()
            return ""
        if not raw.strip():
            return ""
        token = clean_token(raw)
        if not token:
            print("No token in that. Are you logged in at hulusport.com? Copy it again.")
            continue
        ok, message = check_token(token)
        print(message)
        if ok is not False:
            return token


class Handler(http.server.SimpleHTTPRequestHandler):
    slugs = known_slugs()

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path.startswith("/launch/"):
            self.launch(urllib.parse.unquote(path[len("/launch/"):]))
        else:
            super().do_GET()

    def launch(self, slug):
        if slug not in self.slugs:
            return self.send_json(404, {"slug": slug, "error": "unknown game"})
        if not TOKEN:
            return self.send_json(401, {"slug": slug, "error": "No token: stop serve.py (Ctrl+C), "
                                                               "run it again and paste your token."})
        try:
            url = hv.launch(slug, TOKEN).get("launcher_url")
        except urllib.error.HTTPError as e:
            reason = rejection(e)
            if e.code in (401, 403):
                return self.send_json(401, {"slug": slug, "error": f"hulusport rejected the token ({reason}). "
                                                                   "Stop serve.py (Ctrl+C), run it again "
                                                                   "and paste a fresh token."})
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
    global TOKEN
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    TOKEN = clean_token(os.environ.get("HULU_TOKEN", ""))
    ok = False
    if TOKEN:
        ok, message = check_token(TOKEN)
        print("HULU_TOKEN:", message)
    if ok is False and interactive():
        TOKEN = ask_token()
        ok = bool(TOKEN)
    if ok is False:
        print("No valid token: the page will load, but games will not open.")

    handler = functools.partial(Handler, directory=HERE)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    print(f"\nOpen http://localhost:{port} in your browser. Press Ctrl+C here to stop.", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped.")
