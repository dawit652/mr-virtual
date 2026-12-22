#!/usr/bin/env python3
"""Cache the launcher page and static files of every game in data/working_games.json.

For each slug it asks serve.py for a launcher URL (GET /launch/<slug>), then either

  (default)  downloads that page and follows what it references: scripts, stylesheets,
             images, fonts, media, iframes (two levels deep) and url(...)/@import in CSS.
             Nothing downloaded is run, so files the games' JavaScript loads are missed.
  --browser  opens it in a headless Edge or Chrome (fresh profile, see cdp.py) and saves
             every static file the page, its frames and its workers fetch while the game
             loads: pages, scripts, styles, images, fonts, media and data files. API and
             session requests are listed in the manifest but their responses not saved.

Files are saved once in local_mirror/cache/files/<host>/<path>, however many games share
them, with local_mirror/cache/<slug>.json listing what each game used.

Launcher URLs carry a session token, so query values that look like credentials are
replaced with *** in the manifests and the output, and --browser also replaces session
values found in saved text files (HTML, JS, JSON, CSS) with ***.

Usage (serve.py must be running and logged in):
  python3 serve.py                        # in another terminal; log in at the prompt
  python3 cache_games.py                  # every working game
  python3 cache_games.py glr-keno-glr     # only these slugs
  python3 cache_games.py --browser        # run each game in a browser and save what it loads
Options: --server http://localhost:8765  -j 4 (games at a time; 3 with --browser)
         --out local_mirror/cache  --wait 60  --settle 8  --max-mb 300  --browser-path <exe>
"""
import argparse
import base64
import hashlib
import html.parser
import json
import os
import queue
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import cdp

HERE = os.path.dirname(os.path.abspath(__file__))
WORKING_PATH = os.path.join(HERE, "data", "working_games.json")
CACHE = os.path.join(HERE, "local_mirror", "cache")
FILES = os.path.join(CACHE, "files")
MAX_BYTES = 50 * 1048576
IFRAME_DEPTH = 2
SECRET = re.compile(r"token|session|sid|auth|key|ticket|jwt|sign|hash|uid|user|player|login", re.I)
CSS_URL = re.compile(r"""url\(\s*['"]?([^'")]+)['"]?\s*\)|@import\s+['"]([^'"]+)['"]""", re.I)
BAD_CHARS = re.compile(r'[<>:"|?*\\\x00-\x1f]')

lock = threading.Lock()
fetched = {}  # url -> entry, shared by every game so each file is downloaded once
PRIVATE = ("_done", "_final", "_text")  # entry keys kept out of the manifests


def redact(url):
    """The URL with credential-looking query values (and any fragment) replaced by ***."""
    parts = urllib.parse.urlsplit(url)
    query = [(k, "***" if SECRET.search(k) or len(v) >= 24 else v)
             for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query, safe="*"), fragment=""))


def local_path(url, ctype):
    """files/<host>/<path>, with index.html for directories and a hash of the query if there is one."""
    parts = urllib.parse.urlsplit(url)
    segments = [BAD_CHARS.sub("_", s)[:120] for s in parts.path.split("/") if s not in ("", ".", "..")]
    if not segments or parts.path.endswith("/"):
        segments.append("index.html" if "html" in ctype else "index")
    if parts.query:
        stem, ext = os.path.splitext(segments[-1])
        segments[-1] = f"{stem}@{hashlib.sha1(parts.query.encode()).hexdigest()[:10]}{ext}"
    return os.path.join(BAD_CHARS.sub("_", parts.netloc), *segments)


class Refs(html.parser.HTMLParser):
    """Collects the URLs an HTML page loads, split into iframes (pages) and everything else."""
    ATTRS = {"src", "data-src", "poster", "data"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.assets, self.frames, self.styles, self.base = [], [], [], None
        self._in_style = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "base" and a.get("href"):
            self.base = a["href"]
        elif tag in ("iframe", "frame") and a.get("src"):
            self.frames.append(a["src"])
        elif tag == "link" and a.get("href") and not re.search(r"\b(canonical|alternate|dns-prefetch|preconnect)\b",
                                                               a.get("rel") or "", re.I):
            self.assets.append(a["href"])
        elif tag == "meta" and (a.get("http-equiv") or "").lower() == "refresh":
            m = re.search(r"url\s*=\s*['\"]?([^'\"]+)", a.get("content") or "", re.I)
            if m:
                self.frames.append(m.group(1))
        else:
            self.assets += [v for k, v in attrs if k in self.ATTRS and v]
        for srcset in (a.get("srcset"), a.get("data-srcset")):
            if srcset:
                self.assets += [c.strip().split()[0] for c in srcset.split(",") if c.strip()]
        if a.get("style"):
            self.styles.append(a["style"])
        self._in_style = tag == "style"

    def handle_endtag(self, tag):
        if tag == "style":
            self._in_style = False

    def handle_data(self, data):
        if self._in_style:
            self.styles.append(data)


def css_refs(text):
    return [m.group(1) or m.group(2) for m in CSS_URL.finditer(text)]


def absolute(base, ref):
    """ref resolved against base, or None if it is not something to download (data:, javascript:, ...)."""
    ref = ref.strip()
    url = urllib.parse.urljoin(base, ref)
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        return None
    return urllib.parse.urldefrag(url)[0]


def download(url, referer):
    """Fetch url once per run and save it. Returns its entry {url, status, type, file, bytes, error}.

    A game asking for a file another game is still downloading waits for it. HTML and CSS
    keep their text (in _text) so every game that uses them can follow their references.
    """
    with lock:
        entry = fetched.get(url)
        if entry is None:
            fetched[url] = entry = {"url": redact(url), "_done": threading.Event()}
            mine = True
        else:
            mine = False
    if mine:
        try:
            fetch(entry, url, referer)
        finally:
            entry["_done"].set()
    else:
        entry["_done"].wait()
    return entry


def fetch(entry, url, referer):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": referer})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            body = r.read(MAX_BYTES + 1)
            entry.update(status=r.status, type=r.headers.get_content_type(), _final=r.geturl())
    except urllib.error.HTTPError as e:
        entry.update(status=e.code, error=f"HTTP {e.code}")
        return
    except Exception as e:
        entry.update(error=str(e))
        return
    if len(body) > MAX_BYTES:
        entry.update(error=f"over {MAX_BYTES // 1048576} MB, not saved")
        return
    rel = local_path(entry["_final"], entry["type"])
    path = os.path.join(FILES, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(body)
    entry.update(file="files/" + rel.replace(os.sep, "/"), bytes=len(body))
    if "html" in entry["type"] or entry["type"] == "text/css":
        entry["_text"] = body.decode("utf-8", "replace")


def crawl(url, referer, depth, used):
    """Save a page and the files it references, recursing into iframes and CSS.

    used maps url -> entry for this game; a URL already in it is not followed again,
    which also stops stylesheets that import each other.
    """
    if url in used:
        return
    used[url] = entry = download(url, referer)
    text = entry.get("_text")
    if text is None:
        return
    page = entry.get("_final", url)
    if "html" in entry["type"]:
        refs = Refs()
        refs.feed(text)
        base = absolute(page, refs.base) if refs.base else page
        for ref in refs.assets + [r for s in refs.styles for r in css_refs(s)]:
            child = absolute(base, ref)
            if child:
                crawl(child, page, 0, used)  # depth 0: a stylesheet is still read, an HTML asset is not
        if depth > 0:
            for ref in refs.frames:
                child = absolute(base, ref)
                if child:
                    crawl(child, page, depth - 1, used)
    else:
        for ref in css_refs(text):
            child = absolute(page, ref)
            if child:
                crawl(child, page, 0, used)


def launch_url(server, slug):
    """Ask serve.py for a fresh launcher URL. Raises RuntimeError with serve.py's message."""
    try:
        with urllib.request.urlopen(f"{server}/launch/{urllib.parse.quote(slug)}", timeout=90) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            data = json.load(e)
        except ValueError:
            data = {}
        raise RuntimeError(data.get("error") or f"HTTP {e.code}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"serve.py not reachable at {server} ({e.reason})") from None
    if not data.get("url"):
        raise RuntimeError("no url returned")
    return data["url"]


def cache_game(server, slug):
    """Launch one game, crawl its launcher page and write cache/<slug>.json. Returns a one-line summary."""
    started = time.time()
    manifest = {"slug": slug, "cached": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    try:
        url = launch_url(server, slug)
    except RuntimeError as e:
        manifest["error"] = str(e)
        summary = f"{slug}: launch failed: {e}"
    else:
        used = {}
        # The fragment never reaches the server, so every game shares one cached launcher page.
        crawl(urllib.parse.urldefrag(url)[0], "https://hulusport.com/", IFRAME_DEPTH, used)
        files = [{k: v for k, v in e.items() if k not in PRIVATE} for e in used.values()]
        manifest.update(launcher=redact(url), files=files)
        saved = [f for f in files if f.get("file")]
        failed = len(files) - len(saved)
        summary = (f"{slug}: {len(saved)} files, {sum(f['bytes'] for f in saved) / 1048576:.1f} MB"
                   + (f", {failed} failed" if failed else "") + f" ({time.time() - started:.0f} s)")
    write_manifest(manifest)
    return manifest, summary


# ------------------------------------------------------------------ --browser

API_TYPES = {"XHR", "Fetch", "EventSource", "WebSocket", "Ping", "Preflight", "CSPViolationReport"}
API_EXT = {".php", ".asp", ".aspx", ".ashx", ".jsp", ".do", ".cgi"}  # a request for one is an API call
TEXT_MIME = re.compile(r"html|javascript|ecmascript|json|css|xml|^text/", re.I)
MIN_WAIT = 15  # seconds every game is watched, however quiet it is
ROUTED = {"Target.attachedToTarget", "Target.detachedFromTarget", "Network.requestWillBeSent",
          "Network.responseReceived", "Network.dataReceived", "Network.loadingFinished",
          "Network.loadingFailed", "Network.webSocketCreated"}
saved = {}  # final url -> {file, bytes} or {error}, shared by every game so each file is saved once


def secret_values(url):
    """Values in url's query and fragment that look like credentials (16+ characters),
    which are replaced with *** in saved text files."""
    parts = urllib.parse.urlsplit(url)
    found = set()
    for piece in (parts.query, parts.fragment):
        if not piece:
            continue
        pairs = urllib.parse.parse_qsl(piece.lstrip("#!/?"), keep_blank_values=True)
        found.update(v for k, v in pairs if SECRET.search(k) or len(v) >= 24)
        found.update(s for s in re.split(r"[/?#&=;,]", piece) if len(s) >= 24 and re.search(r"\d", s))
        if "=" not in piece:
            found.add(piece)
    return {s for s in found if len(s) >= 16}


def is_file(url, rtype, auth=False):
    """Whether a request is for a file rather than an API: anything but XHR/fetch-style requests,
    and those only for a path with a file extension, no credentials and no Authorization header."""
    if rtype not in API_TYPES:
        return True
    parts = urllib.parse.urlsplit(url)
    ext = os.path.splitext(parts.path)[1].lower()
    return bool(ext and ext not in API_EXT and not auth
                and not any(SECRET.search(k) for k, _ in urllib.parse.parse_qsl(parts.query)))


def skip_reason(rec):
    """Why a finished browser request is not saved, or None to save it."""
    if rec.get("method") != "GET":
        return f"{rec.get('method')} request"
    if rec.get("status") not in (200, 203, 304):
        return f"HTTP {rec['status']}" if rec.get("status") else "no response"
    if not is_file(rec["final"], rec.get("type"), rec.get("auth")):
        return "API or session request"
    return None


def write_file(rel, body):
    path = os.path.join(FILES, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(body)


def fetch_bytes(url):
    """Download url directly, for a response whose body the browser no longer has."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read(MAX_BYTES + 1)


class Capture:
    """What one game's tab, its frames and its workers fetched, saved as each response finishes."""

    def __init__(self, browser, slug, url, max_bytes):
        self.browser, self.slug, self.max_bytes = browser, slug, max_bytes
        self.events = queue.Queue()  # filled by route() on the DevTools reader thread
        # requestId -> record, in the order they were made. Keyed by id alone: a worker's script
        # request starts in the page's session and finishes in the worker's.
        self.requests = {}
        self.sessions = set()        # the tab and every frame and worker attached under it
        self.seen = set()            # request URLs, to tell when the game stops asking for new ones
        self.last_active = time.time()  # last new URL, or data arriving for a file
        self.secrets = secret_values(url)
        self.texts = []              # (path, body): written at the end, once every session value is known
        self.new_bytes = 0

    def watch(self, session):
        """Record a tab, frame or worker's traffic, and attach to the frames and workers it starts."""
        self.sessions.add(session)
        for method, params in (("Network.enable", {"maxTotalBufferSize": 256 << 20,
                                                   "maxResourceBufferSize": 64 << 20}),
                               ("Network.setBypassServiceWorker", {"bypass": True}),
                               ("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True,
                                                         "flatten": True})):
            try:
                self.browser.call(method, session=session, **params)
            except cdp.CDPError:
                pass  # not every kind of target has every domain

    def run(self, wait, settle):
        """Handle events until, for `settle` seconds, the game asks for no new URL and no file is still
        arriving (at most `wait` seconds). Polling an API the same way again does not count."""
        start = time.time()
        while True:
            now = time.time()
            if now - start >= wait or (now - start >= MIN_WAIT and now - self.last_active >= settle):
                break
            try:
                self.handle(*self.events.get(timeout=0.25))
            except queue.Empty:
                pass
        while True:  # responses that finished in the meantime still get saved
            try:
                self.handle(*self.events.get_nowait())
            except queue.Empty:
                return

    def handle(self, method, params, session):
        rid = params.get("requestId")
        rec = self.requests.get(rid)
        if method == "Target.attachedToTarget":
            child = params["sessionId"]
            self.watch(child)
            self.browser.send("Runtime.runIfWaitingForDebugger", session=child)
        elif method == "Target.detachedFromTarget":
            for r in self.requests.values():
                if r.get("session") == params.get("sessionId") and not r["done"]:
                    r.update(done=True, error="frame or worker closed")
        elif method == "Network.requestWillBeSent":
            request = params["request"]
            url = request["url"]
            if not url.startswith(("http:", "https:")):
                return
            if rec is None:
                rec = self.requests[rid] = {"done": False}
            auth = any(h.lower() == "authorization" for h in request.get("headers", {}))
            rec.update(url=url, method=request.get("method"), type=params.get("type"), auth=auth,
                       session=session, static=is_file(url, params.get("type"), auth))
            self.secrets |= secret_values(url)
            if url not in self.seen:
                self.seen.add(url)
                self.last_active = time.time()
        elif method == "Network.webSocketCreated":
            self.requests[rid] = {"url": params["url"], "type": "WebSocket", "done": True, "skipped": "WebSocket"}
            self.secrets |= secret_values(params["url"])
        elif method == "Network.responseReceived":
            response = params["response"]
            if rec is None:  # a request this capture only sees from its response (some worker scripts)
                url = response.get("url") or ""
                if not url.startswith(("http:", "https:")):
                    return
                rec = self.requests[rid] = {"done": False, "url": url, "method": "GET", "type": params.get("type"),
                                            "static": is_file(url, params.get("type"))}
            if not rec["done"]:
                rec.update(status=response.get("status"), mime=response.get("mimeType") or "",
                           final=response.get("url") or rec["url"], session=session)
        elif rec is None or rec["done"]:
            return
        elif method == "Network.dataReceived":
            if rec.get("static"):
                self.last_active = time.time()
        elif method == "Network.loadingFinished":
            rec["done"] = True
            if rec.get("static"):
                self.last_active = time.time()
            self.save(rec, session, rid)
        elif method == "Network.loadingFailed":
            rec.update(done=True, error=params.get("errorText") or "failed")

    def save(self, rec, session, request_id):
        url = rec["final"] = urllib.parse.urldefrag(rec.get("final") or rec["url"])[0]
        reason = skip_reason(rec)
        if reason:
            rec["skipped"] = reason
            return
        rel = local_path(url, rec.get("mime", ""))
        with lock:
            if url in saved and "error" not in saved[url]:
                return  # another game, or an earlier request of this one, has it
            saved[url] = {"file": "files/" + rel.replace(os.sep, "/")}
        body = error = None
        try:
            r = self.browser.call("Network.getResponseBody", session=session, requestId=request_id, timeout=120)
            body = base64.b64decode(r["body"]) if r.get("base64Encoded") else r["body"].encode("utf-8")
        except Exception as e:
            error = f"browser no longer had the body ({e})"
            if rec.get("type") not in API_TYPES:
                try:
                    body = fetch_bytes(url)
                except Exception as e2:
                    error += f"; downloading it again failed ({e2})"
        if body is not None and len(body) > MAX_BYTES:
            body, error = None, f"over {MAX_BYTES // 1048576} MB, not saved"
        if body is not None and self.new_bytes + len(body) > self.max_bytes:
            body, error = None, f"over the {self.max_bytes // 1048576} MB limit for one game, not saved"
        with lock:
            if body is None:
                saved[url] = {"error": error}
                return
            saved[url] = {"file": "files/" + rel.replace(os.sep, "/"), "bytes": len(body)}
        self.new_bytes += len(body)
        if TEXT_MIME.search(rec.get("mime", "")):
            self.texts.append((rel, body))
        else:
            write_file(rel, body)

    def write_texts(self):
        """Write the text files, with every session value seen in this game replaced by ***."""
        variants = {v.encode() for s in self.secrets
                    for v in (s, urllib.parse.quote(s, safe=""), urllib.parse.quote_plus(s))}
        for rel, body in self.texts:
            for v in sorted(variants, key=len, reverse=True):
                body = body.replace(v, b"***")
            write_file(rel, body)

    def entries(self):
        """One manifest entry per URL, in the order the game first asked for it."""
        out = {}
        for rec in self.requests.values():
            url = rec.get("final") or rec["url"]
            shown = redact(url)
            if shown in out:
                out[shown]["count"] = out[shown].get("count", 1) + 1
                continue
            e = {"url": shown, "type": rec.get("type"), "status": rec.get("status"), "mime": rec.get("mime")}
            if rec.get("skipped"):
                e["skipped"] = rec["skipped"]
            elif rec.get("error"):
                e["error"] = rec["error"]
            elif not rec["done"]:
                e["error"] = "still loading when the capture ended"
            else:
                e.update(saved.get(urllib.parse.urldefrag(url)[0], {"error": "not saved"}))
            out[shown] = {k: v for k, v in e.items() if v is not None}
        return list(out.values())


def capture_game(browser, owners, server, slug, opts):
    """Launch one game in its own browser tab, save what it loads and write cache/<slug>.json."""
    started = time.time()
    manifest = {"slug": slug, "method": "browser", "cached": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    try:
        url = launch_url(server, slug)
    except RuntimeError as e:
        manifest["error"] = str(e)
        write_manifest(manifest)
        return manifest, f"{slug}: launch failed: {e}"
    cap = Capture(browser, slug, url, opts.max_mb << 20)
    target = None
    try:
        target = browser.call("Target.createTarget", url="about:blank", newWindow=True)["targetId"]
        session = browser.call("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
        owners[session] = cap
        cap.watch(session)
        nav = browser.call("Page.navigate", session=session, url=url)
        if nav.get("errorText"):
            manifest["error"] = f"launcher did not open: {nav['errorText']}"
        cap.run(opts.wait, opts.settle)
    except Exception as e:
        manifest["error"] = f"browser: {e}"
    finally:
        if target:
            try:
                browser.call("Target.closeTarget", targetId=target, timeout=10)
            except Exception:
                pass
        for s in cap.sessions:
            owners.pop(s, None)
    cap.write_texts()
    files = cap.entries()
    manifest.update(launcher=redact(url), frames_and_workers=len(cap.sessions) - 1, files=files)
    write_manifest(manifest)
    stored = [f for f in files if f.get("file")]
    skipped = sum(1 for f in files if f.get("skipped"))
    failed = sum(1 for f in files if f.get("error"))
    summary = (f"{slug}: {len(stored)} files ({cap.new_bytes / 1048576:.1f} MB new), {skipped} not saved"
               + (f", {failed} failed" if failed else "")
               + (f", {manifest['error']}" if manifest.get("error") else "")
               + f" ({time.time() - started:.0f} s)")
    return manifest, summary


def write_manifest(manifest):
    with open(os.path.join(CACHE, f"{manifest['slug']}.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=1, ensure_ascii=False)
        f.write("\n")


def main():
    global CACHE, FILES
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("slugs", nargs="*", help="only these slugs (default: all of data/working_games.json)")
    p.add_argument("--server", default="http://localhost:8765", help="where serve.py is running")
    p.add_argument("-j", "--jobs", type=int, help="games cached at a time (default 4, or 3 with --browser)")
    p.add_argument("--out", default=CACHE, help="cache folder (default: local_mirror/cache)")
    p.add_argument("--browser", action="store_true", help="run each game in a headless browser and save what it loads")
    p.add_argument("--browser-path", help="--browser: Edge or Chrome to use (default: the first one found)")
    p.add_argument("--wait", type=float, default=60, help="--browser: longest time to watch one game, in seconds")
    p.add_argument("--settle", type=float, default=8,
                   help="--browser: a game is done once it asks for nothing new for this many seconds")
    p.add_argument("--max-mb", type=int, default=300, help="--browser: most new data to save for one game")
    args = p.parse_args()
    CACHE, FILES = os.path.abspath(args.out), os.path.join(os.path.abspath(args.out), "files")
    with open(WORKING_PATH, encoding="utf-8") as f:
        slugs = args.slugs or json.load(f)["slugs"]
    os.makedirs(FILES, exist_ok=True)
    server = args.server.rstrip("/")

    # Fail early (and launch nothing) if serve.py is down or not logged in.
    try:
        urllib.request.urlopen(f"{server}/launch/", timeout=10)
    except urllib.error.HTTPError:
        pass  # 404 "unknown game": serve.py is up
    except urllib.error.URLError as e:
        sys.exit(f"serve.py not reachable at {server} ({e.reason}). Start it with: python3 serve.py")

    results = []

    def run_all(cache_one, jobs):
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            for manifest, summary in pool.map(cache_one, slugs):
                print(summary, flush=True)
                results.append(manifest)
                if "Not logged in" in manifest.get("error", "") or "rejected the token" in manifest.get("error", ""):
                    pool.shutdown(cancel_futures=True)
                    sys.exit("serve.py has no valid hulusport login: restart it and log in, then run this again.")

    if args.browser:
        owners = {}  # DevTools session -> the Capture it belongs to

        def route(method, params, session):  # on the DevTools reader thread: must not block
            cap = owners.get(session)
            if cap is None or method not in ROUTED:
                return
            if method == "Target.attachedToTarget":
                owners[params["sessionId"]] = cap
            cap.events.put((method, params, session))

        with cdp.Browser(on_event=route, path=args.browser_path) as browser:
            run_all(lambda slug: capture_game(browser, owners, server, slug, args), args.jobs or 3)
        stored = saved
    else:
        run_all(lambda slug: cache_game(server, slug), args.jobs or 4)
        stored = fetched

    index_path = os.path.join(CACHE, "index.json")
    try:
        with open(index_path, encoding="utf-8") as f:
            games = json.load(f).get("games", {})
    except (OSError, ValueError):
        games = {}
    games.update({m["slug"]: m.get("error") or f"{m['slug']}.json" for m in results})
    with open(index_path, "w", encoding="utf-8") as f:
        json.dump({"cached": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "server": server,
                   "games": games}, f, indent=1)
        f.write("\n")
    ok = [m for m in results if "files" in m]
    files = [e for e in stored.values() if e.get("file") and "bytes" in e]
    print(f"\n{len(ok)}/{len(results)} games cached, {len(files)} distinct files, "
          f"{sum(e['bytes'] for e in files) / 1048576:.1f} MB in {CACHE}")


if __name__ == "__main__":
    main()
