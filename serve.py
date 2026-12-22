#!/usr/bin/env python3
"""Serve this folder (index.html) and launch games as your own hulusport player.

Usage:
  python3 serve.py [port]       # Windows: py serve.py      then open http://localhost:8765

At startup it logs in to hulusport with your phone number and password, the
way the website's login form does (POST /member.login/, then the SMS code if
hulusport asks for one). Both are typed hidden and sent only to hulusport; only
the resulting token is kept, in memory. Instead of the phone number you can
paste a token copied from the browser (DevTools > Application > Local storage >
mulasport_session), or pass one in the HULU_TOKEN environment variable.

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
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

import hulu_virtual as hv

HERE = os.path.dirname(os.path.abspath(__file__))
CSV_PATH = os.path.join(HERE, "data", "virtual_games.csv")
TOKEN = ""  # set by main()
PHONE = re.compile(r"\+?[0-9][0-9 -]{5,16}")

SIGN_IN = """\
hulusport only opens games for a logged-in player. Log in with the phone number and
password you use on hulusport.com. They are sent only to hulusport's own login (the
one the website uses) and are not saved. Both show as *** while you type.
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
    """hulusport's reason for an HTTPError: its JSON detail ('Invalid token.') or HTML page title."""
    body = err.read().decode("utf-8", "replace")
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    if isinstance(data, dict) and data.get("detail"):
        return str(data["detail"])
    title = re.search(r"<title>\s*(.*?)\s*</title>", body, re.S | re.I)
    if title:
        return title.group(1)
    return " ".join(body.split())[:200] or str(err.reason)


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


def hidden(prompt):
    """Read a line without showing it (as *** on Python 3.14+)."""
    try:
        return getpass.getpass(prompt, echo_char="*")
    except TypeError:  # Python before 3.14 has no echo_char
        return getpass.getpass(prompt)


def post(path, body):
    """POST JSON to the player API without a token. Returns (status, JSON object or {})."""
    req = urllib.request.Request(f"{hv.BASE}{path}", data=json.dumps(body).encode(), method="POST",
                                 headers={**hv.HEADERS, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        data = {}
    return status, data if isinstance(data, dict) else {}


def first(value):
    """First item of a list, or the value itself unless it is an object (the site's In())."""
    if isinstance(value, list):
        value = value[0] if value else None
    return None if value is None or isinstance(value, dict) else str(value)


def login(phone, password):
    """Log in like the site's form, asking for the SMS code if hulusport wants one.

    Returns (token, message); token is "" if the login failed.
    """
    status, body = post("/member.login/", {"username": phone, "password": password})
    if status == 200 and body.get("token"):
        return body["token"], "Logged in."
    errors = body.get("non_field_errors")
    info = errors[0] if isinstance(errors, list) and errors and isinstance(errors[0], dict) else body
    message = (first(info.get("error_message")) or first(errors) or first(body.get("detail"))
               or f"Login failed (hulusport said {status}).")
    if first(info.get("result")) != "verify":
        return "", message
    print(first(info.get("error_message")) or "hulusport sent a code to your phone.")
    code = input("Code hulusport sent to your phone: ").strip()
    verify_id = first(info.get("verify-id") or info.get("verify_id")) or ""
    status, body = post("/register-verify/", {"user": int(verify_id) if verify_id.isdigit() else verify_id,
                                              "code": code})
    if status == 200 and body.get("token"):
        return body["token"], "Logged in."
    return "", first(body.get("non_field_errors")) or first(body.get("code")) or "Invalid code."


def sign_in():
    """Log in (or take a pasted token) until hulusport accepts it. Returns the token, or "" if skipped."""
    print(SIGN_IN)
    while True:
        try:
            who = hidden("Phone number (or just Enter to skip): ").strip()
            if not who:
                return ""
            if PHONE.fullmatch(who):
                password = hidden("Password: ")
                if not password:
                    continue
                token, message = login(re.sub(r"[ -]", "", who), password)
                print(message)
            else:  # a token copied from the browser
                token = clean_token(who)
                if not token:
                    print("No token in that. Are you logged in at hulusport.com? Try again.")
        except EOFError:
            print()
            return ""
        if not token:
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
            return self.send_json(401, {"slug": slug, "error": "Not logged in: stop serve.py (Ctrl+C), "
                                                               "run it again and log in."})
        try:
            url = hv.launch(slug, TOKEN).get("launcher_url")
        except urllib.error.HTTPError as e:
            reason = rejection(e)
            if e.code in (401, 403):
                return self.send_json(401, {"slug": slug, "error": f"hulusport rejected the token ({reason}). "
                                                                   "Stop serve.py (Ctrl+C), run it again "
                                                                   "and log in again."})
            if e.code >= 500:  # the website shows this as "Game temporarily unavailable"
                return self.send_json(502, {"slug": slug, "error": f"game unavailable (hulusport said {e.code}: {reason})"})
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
        TOKEN = sign_in()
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
