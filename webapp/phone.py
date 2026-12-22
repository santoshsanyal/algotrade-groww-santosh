"""📱 The dashboard on a phone.

The dashboard itself listens only on this computer (localhost). Switching phone access on (📱 Phone in the dashboard)
starts a second listener on the network, and everything that comes through it needs a connected phone:

- a code shown on the computer (or its QR code) connects a phone; it lasts 10 minutes and dies after 10 wrong tries
- a connected phone keeps a long random key in a cookie; only the key's SHA-256 is stored, in data/phone.json
- phones can be removed one by one, and phone access itself is managed only on the computer, never from a phone

Nothing is put on the internet: the phone must be on the same Wi-Fi, or in the user's own Tailscale network.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from http.cookies import CookieError, SimpleCookie
from pathlib import Path

from algotrade import config

PORT = 8580                  # the first free port from here; kept in phone.json so the phone's icon keeps working
PORTS_TO_TRY = 20
CODE_SECONDS = 600
CODE_TRIES = 10
COOKIE = "algotrade_phone"
COOKIE_SECONDS = 365 * 86400
SEEN_SAVE_SECONDS = 600
PAGE = Path(__file__).parent / "static" / "phone" / "connect.html"
OPEN_PATHS = "/static/phone/"        # the connect page's icons and manifest: no data in there

_lock = threading.RLock()
_run: dict = {"server": None, "thread": None, "port": None, "error": None}
_code: dict = {}
_seen: dict = {}


# ---- saved state (data/phone.json) ------------------------------------------------------------
def _file() -> Path:
    return config.ROOT / "data" / "phone.json"


def _load() -> dict:
    try:
        d = json.loads(_file().read_text())
    except (OSError, ValueError):
        d = {}
    d = d if isinstance(d, dict) else {}
    return {"on": bool(d.get("on")), "port": d.get("port"), "devices": [x for x in d.get("devices") or [] if x.get("key")]}


def _save(d: dict) -> None:
    f = _file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as out:
        json.dump(d, out, indent=1)
    os.replace(tmp, f)


# ---- codes and connected phones ------------------------------------------------------------------
def new_code() -> dict:
    with _lock:
        _code.clear()
        _code.update(code=f"{secrets.randbelow(10 ** 8):08d}", until=time.time() + CODE_SECONDS, wrong=0)
        return dict(_code)


def current_code() -> dict | None:
    with _lock:
        if not _code or time.time() >= _code["until"]:
            _code.clear()
            return None
        return dict(_code)


def _name(agent: str) -> str:
    for word, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android phone"), ("Macintosh", "Mac"),
                       ("Windows", "Windows computer")):
        if word in agent:
            return name
    return "Phone"


def connect(code: str, agent: str = "") -> str | None:
    """The new phone's key if the code is right, else None. Too many wrong tries end the code."""
    given = re.sub(r"\D", "", str(code))
    with _lock:
        cur = current_code()
        if cur is None:
            return None
        if not hmac.compare_digest(given.encode(), cur["code"].encode()):
            _code["wrong"] += 1
            if _code["wrong"] >= CODE_TRIES:
                _code.clear()
            return None
        key = secrets.token_urlsafe(32)
        d = _load()
        d["devices"].append({"id": secrets.token_hex(4), "name": _name(agent), "key": _hash(key),
                             "added": int(time.time()), "seen": int(time.time())})
        _save(d)
        return key


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def device_for(key: str | None) -> dict | None:
    if not key:
        return None
    h = _hash(key)
    with _lock:
        d = _load()
        dev = next((x for x in d["devices"] if hmac.compare_digest(str(x["key"]), h)), None)
        if dev is None:
            return None
        now = int(time.time())
        _seen[dev["id"]] = now
        if now - int(dev.get("seen") or 0) >= SEEN_SAVE_SECONDS:
            dev["seen"] = now
            _save(d)
        return dev


def remove(device_id: str) -> bool:
    with _lock:
        d = _load()
        keep = [x for x in d["devices"] if x.get("id") != device_id]
        gone = len(keep) < len(d["devices"])
        if gone:
            _save({**d, "devices": keep})
        return gone


# ---- this computer's addresses ---------------------------------------------------------------------
_NOT_WIFI = re.compile(r"^(lo|utun|tun|tap|tailscale|bridge|docker|br-|veth|vmnet|vmenet|virbr|awdl|llw|ap\d)")
_TAILNET = ipaddress.ip_network("100.64.0.0/10")


def _output(*cmd: str) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def parse_interfaces(text: str) -> list[tuple[str, str]]:
    """(interface, IPv4 address) pairs from `ifconfig` or `ip -4 -o addr`."""
    out, name = [], ""
    for line in text.splitlines():
        m = re.match(r"^\d+:\s+(\S+)\s", line) or re.match(r"^([^\s:]+):?\s", line)
        if m:
            name = m.group(1)
        for ip in re.findall(r"\binet (?:addr:)?(\d+\.\d+\.\d+\.\d+)", line):
            out.append((name, ip))
    return out


def _main_ip() -> str | None:
    """The address this computer uses to reach the network (connecting a UDP socket sends nothing)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError:
            return None


def addresses() -> dict:
    pairs = parse_interfaces(_output("ip", "-4", "-o", "addr") if sys.platform.startswith("linux") else _output("ifconfig"))
    main = _main_ip()
    if not pairs and main:
        pairs = [("main", main)]
    wifi = [ip for name, ip in pairs if not _NOT_WIFI.match(name) and ipaddress.ip_address(ip).is_private
            and not ipaddress.ip_address(ip).is_loopback and not ipaddress.ip_address(ip).is_link_local]
    wifi.sort(key=lambda ip: ip != main)
    away = [ip for name, ip in pairs if re.match(r"^(utun|tailscale)", name) and ipaddress.ip_address(ip) in _TAILNET]
    name = _output("scutil", "--get", "LocalHostName").strip() if sys.platform == "darwin" else ""
    return {"wifi": wifi[0] if wifi else None, "away": away[0] if away else None, "name": f"{name}.local" if name else None}


def _qr(text: str) -> str | None:
    try:
        import segno
    except ImportError:          # installed by the next ./start.sh; until then the address and the code are enough
        return None
    return segno.make(text, error="m").svg_inline(border=2, omitsize=True)


# ---- the listener on the network ------------------------------------------------------------------------
async def _reply(send, status: int, body: bytes, kind: str, extra: list | None = None) -> None:
    headers = [(b"content-type", kind.encode()), (b"content-length", str(len(body)).encode()),
               (b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff"), *(extra or [])]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


async def _json(send, status: int, obj: dict, extra: list | None = None) -> None:
    await _reply(send, status, json.dumps(obj).encode(), "application/json", extra)


async def _body(receive, limit: int = 1000) -> bytes:
    data = b""
    while len(data) <= limit:
        m = await receive()
        data += m.get("body", b"")
        if m["type"] != "http.request" or not m.get("more_body"):
            break
    return data[:limit]


def _cookie(header: str) -> str | None:
    try:
        c = SimpleCookie(header).get(COOKIE)
    except CookieError:
        return None
    return c.value if c else None


_PAGE_HEADERS = [(b"content-security-policy", b"default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                  b"connect-src 'self'; img-src 'self'; manifest-src 'self'; form-action 'none'; base-uri 'none'; "
                  b"frame-ancestors 'none'")]


def gate(app):
    """Wrap the dashboard for the network: only connected phones get past the connect page."""
    async def guarded(scope, receive, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            return
        path, method = scope["path"], scope["method"]
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        scope = {**scope, "phone": True}               # /api/phone (managing phones) refuses these
        if path.startswith(OPEN_PATHS) and ".." not in path and method in ("GET", "HEAD"):
            return await app(scope, receive, send)
        if path == "/connect" and method == "POST":
            try:
                code = str(json.loads(await _body(receive))["code"])
            except (ValueError, KeyError, TypeError):
                code = ""
            key = connect(code, headers.get("user-agent", ""))
            if key is None:
                await asyncio.sleep(0.5)
                return await _json(send, 403, {"detail": "That code is wrong or too old. On your computer, open 📱 Phone in "
                                                         "AlgoTrade and use the code shown there now."})
            cookie = f"{COOKIE}={key}; Max-Age={COOKIE_SECONDS}; Path=/; HttpOnly; SameSite=Lax"
            return await _json(send, 200, {"connected": True}, [(b"set-cookie", cookie.encode())])
        if device_for(_cookie(headers.get("cookie", ""))) is None:
            if path.startswith(("/api/", "/static/")) or method not in ("GET", "HEAD"):
                return await _json(send, 401, {"detail": "This phone isn't connected."})
            return await _reply(send, 401, PAGE.read_bytes(), "text/html; charset=utf-8", _PAGE_HEADERS)
        await app(scope, receive, send)
    return guarded


def _bind(saved) -> socket.socket:
    first = int(saved) if saved else PORT
    err: OSError | None = None
    for port in [first, *(p for p in range(PORT, PORT + PORTS_TO_TRY) if p != first)]:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", port))
            return s
        except OSError as e:
            s.close()
            err = e
    raise err or OSError("no free port")


def running() -> bool:
    t = _run["thread"]
    return bool(t and t.is_alive() and _run["server"].started)


def start(app) -> bool:
    """Start listening on the network (in a background thread next to the dashboard's own server)."""
    import uvicorn
    from starlette.middleware.gzip import GZipMiddleware

    with _lock:
        if running():
            return True
        d = _load()
        try:
            sock = _bind(d["port"])
        except OSError as e:
            _run["error"] = f"No free port for the phone: {e}"
            return False
        port = sock.getsockname()[1]
        if not d["port"]:
            _save({**d, "port": port})
        server = uvicorn.Server(uvicorn.Config(GZipMiddleware(gate(app), minimum_size=1000), lifespan="off",
                                               log_level="warning", proxy_headers=False, server_header=False,
                                               timeout_graceful_shutdown=2))
        t = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True, name="phone")
        _run.update(server=server, thread=t, port=port, error=None)
        t.start()
    for _ in range(100):
        if server.started or not t.is_alive():
            break
        time.sleep(0.05)
    return running()


def stop() -> None:
    with _lock:
        server, t = _run["server"], _run["thread"]
        _run.update(server=None, thread=None, port=None)
    if server:
        server.should_exit = True
        t.join(5)


def start_if_on(app) -> None:
    if _load()["on"]:
        start(app)


def switch(app, on: bool) -> dict:
    with _lock:
        _save({**_load(), "on": bool(on)})
        _code.clear()
    if on:
        start(app)
        if running():
            new_code()
    else:
        stop()
    return view()


def view() -> dict:
    """What the 📱 Phone window shows (on the computer only)."""
    d, live = _load(), running()
    out = {"on": d["on"], "running": live, "error": _run["error"], "code": None, "links": [], "name_url": None,
           "tailscale": False,
           "devices": [{"id": x["id"], "name": x.get("name") or "Phone", "added": x.get("added"),
                        "seen": max(int(x.get("seen") or 0), _seen.get(x["id"], 0))} for x in d["devices"]]}
    if not live:
        return out
    a, c, port = addresses(), current_code(), _run["port"]
    if c:
        out["code"] = {"code": c["code"], "seconds_left": max(0, int(c["until"] - time.time()))}
    for where in ("wifi", "away"):
        if a[where]:
            url = f"http://{a[where]}:{port}"
            out["links"].append({"where": where, "url": url, "qr": _qr(f"{url}/#code={c['code']}") if c else None})
    out["tailscale"] = bool(a["away"])
    out["name_url"] = f"http://{a['name']}:{port}" if a["name"] else None
    return out
