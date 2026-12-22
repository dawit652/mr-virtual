"""Just enough of the Chrome DevTools Protocol (stdlib only) to drive a headless Edge or Chrome.

  with cdp.Browser(on_event=handler) as browser:
      target = browser.call("Target.createTarget", url="about:blank")["targetId"]
      session = browser.call("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
      browser.call("Network.enable", session=session)

on_event(method, params, session) is called on the reader thread for every event, so it must
not block or wait for a reply to a call; hand the events to another thread instead.

The browser runs with a fresh profile in a temporary folder (none of your cookies or logins),
which is deleted when it closes.
"""
import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import urllib.parse
from concurrent.futures import Future

BROWSERS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/usr/bin/microsoft-edge", "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser",
]


class CDPError(Exception):
    """The browser answered a call with an error."""


class WebSocket:
    """The client side of RFC 6455 that DevTools needs: masked text frames out, ping/pong, close."""

    def __init__(self, url, timeout=30):
        u = urllib.parse.urlsplit(url)
        self.sock = socket.create_connection((u.hostname, u.port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET {u.path} HTTP/1.1\r\nHost: {u.netloc}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                           "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        self.buf = bytearray()
        while b"\r\n\r\n" not in self.buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("DevTools closed the connection during the handshake")
            self.buf += chunk
        end = self.buf.index(b"\r\n\r\n")
        status = bytes(self.buf[:end]).split(b"\r\n", 1)[0].decode("latin-1")
        del self.buf[:end + 4]
        if " 101 " not in status + " ":
            raise ConnectionError(f"DevTools refused the websocket: {status}")
        self.sock.settimeout(None)
        self.send_lock = threading.Lock()

    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(max(1 << 16, n - len(self.buf)))
            if not chunk:
                raise ConnectionError("DevTools connection closed")
            self.buf += chunk
        data = bytes(self.buf[:n])
        del self.buf[:n]
        return data

    def _frame(self, opcode, payload):
        n = len(payload)
        if n < 126:
            head = struct.pack(">BB", 0x80 | opcode, 0x80 | n)
        elif n < 1 << 16:
            head = struct.pack(">BBH", 0x80 | opcode, 0x80 | 126, n)
        else:
            head = struct.pack(">BBQ", 0x80 | opcode, 0x80 | 127, n)
        mask = os.urandom(4)
        if n:
            stream = (mask * (n // 4 + 1))[:n]
            payload = (int.from_bytes(payload, "big") ^ int.from_bytes(stream, "big")).to_bytes(n, "big")
        with self.send_lock:
            self.sock.sendall(head + mask + payload)

    def send(self, text):
        self._frame(0x1, text.encode())

    def recv(self):
        """The next text message, or None once the browser closes the connection."""
        message = bytearray()
        while True:
            b1, b2 = self._read(2)
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            mask = self._read(4) if b2 & 0x80 else None
            data = self._read(n)
            if mask:
                stream = (mask * (n // 4 + 1))[:n]
                data = (int.from_bytes(data, "big") ^ int.from_bytes(stream, "big")).to_bytes(n, "big")
            opcode = b1 & 0x0F
            if opcode == 0x8:
                return None
            if opcode == 0x9:
                self._frame(0xA, data)
            elif opcode in (0x0, 0x1, 0x2):
                message += data
                if b1 & 0x80:
                    return message.decode("utf-8")

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class Browser:
    """A headless Edge or Chrome with a throwaway profile, and one DevTools connection to it."""

    def __init__(self, on_event, path=None, headless=True):
        self.on_event = on_event
        self.path = path or next((p for p in BROWSERS if os.path.exists(p)), None)
        if not self.path:
            raise FileNotFoundError("No Edge or Chrome found: pass its path with --browser-path")
        self.headless = headless
        self.pending, self.next_id, self.lock = {}, 0, threading.Lock()
        self.closed = None  # the exception that ended the connection, once it has ended

    def __enter__(self):
        self.profile = tempfile.mkdtemp(prefix="cache_games_browser_")
        args = [self.path, f"--user-data-dir={self.profile}", "--remote-debugging-port=0",
                "--no-first-run", "--no-default-browser-check", "--disable-extensions", "--mute-audio",
                "--window-size=1280,800", "--disable-background-timer-throttling",
                "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows", "about:blank"]
        if self.headless:
            args.insert(1, "--headless=new")
        self.proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            self.ws = WebSocket(self._devtools_url())
        except BaseException:
            self._stop()
            raise
        threading.Thread(target=self._read_loop, daemon=True).start()
        return self

    def __exit__(self, *exc):
        try:
            self.call("Browser.close", timeout=10)
        except Exception:
            pass
        self._stop()

    def _devtools_url(self):
        """The browser's websocket URL, from the DevToolsActivePort file it writes into the profile."""
        port_file = os.path.join(self.profile, "DevToolsActivePort")
        deadline = time.time() + 30
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"{self.path} exited at startup (code {self.proc.returncode})")
            try:
                with open(port_file, encoding="utf-8") as f:
                    port, path = f.read().split()[:2]
                return f"ws://127.0.0.1:{port}{path}"
            except (OSError, ValueError):
                time.sleep(0.2)
        raise TimeoutError(f"{self.path} did not open DevTools within 30 s")

    def _stop(self):
        if getattr(self, "ws", None):
            self.ws.close()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(10)
        shutil.rmtree(self.profile, ignore_errors=True)

    def send(self, method, session=None, **params):
        """Send a call and return a Future for its result."""
        with self.lock:
            if self.closed:
                raise self.closed
            self.next_id += 1
            call_id = self.next_id
            future = self.pending[call_id] = Future()
        message = {"id": call_id, "method": method, "params": params}
        if session:
            message["sessionId"] = session
        self.ws.send(json.dumps(message))
        return future

    def call(self, method, session=None, timeout=60, **params):
        """Send a call and wait for its result. Raises CDPError if the browser says no."""
        return self.send(method, session, **params).result(timeout)

    def _read_loop(self):
        error = ConnectionError("DevTools connection closed")
        try:
            while (text := self.ws.recv()) is not None:
                message = json.loads(text)
                if "id" in message:
                    future = self.pending.pop(message["id"], None)
                    if future is None:
                        continue
                    if "error" in message:
                        future.set_exception(CDPError(message["error"].get("message", "error")))
                    else:
                        future.set_result(message.get("result", {}))
                else:
                    try:
                        self.on_event(message.get("method"), message.get("params", {}), message.get("sessionId"))
                    except Exception as e:  # a bad handler must not stop every other call
                        print(f"cdp: event handler failed on {message.get('method')}: {e!r}", flush=True)
        except Exception as e:
            error = e
        with self.lock:
            self.closed = error
            waiting, self.pending = list(self.pending.values()), {}
        for future in waiting:
            if not future.done():
                future.set_exception(error)
