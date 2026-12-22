"""📱 Phone access: a code connects a phone, nothing else gets in, and phones are managed only on the computer."""
import json
import re
import stat
import sys

import httpx
import pytest
from fastapi.testclient import TestClient

from algotrade import config
from webapp import phone, server

IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 Version/18.5 Mobile/15E148 Safari/604.1"
LOCAL = "http://localhost:8501"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT", tmp_path)
    (tmp_path / "config.yaml").write_text((config.CODE / "config.yaml").read_text())
    monkeypatch.setenv("ALGOTRADE_NO_AUTOSTART", "1")
    monkeypatch.setattr(server, "_stores", {})
    phone._code.clear()
    phone._seen.clear()
    yield tmp_path
    phone.stop()


@pytest.fixture
def network(home):
    """What a device on the Wi-Fi reaches: the dashboard behind the gate."""
    return TestClient(phone.gate(server.app), base_url="http://192.168.1.5:8580", headers={"user-agent": IPHONE})


def connected(network):
    r = network.post("/connect", json={"code": phone.new_code()["code"]})
    assert r.status_code == 200
    return r


def test_nothing_is_served_without_a_code(network):
    r = network.get("/")
    assert r.status_code == 401 and "Connect this phone" in r.text and "app.js" not in r.text
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    paths = sorted({x.path for x in server.app.routes if getattr(x, "path", "").startswith("/api/")})
    assert "/api/status" in paths and len(paths) > 15
    for path in paths:
        path = re.sub(r"{\w+}", "x", path)
        for method in ("GET", "POST", "PUT", "DELETE", "HEAD", "OPTIONS"):
            assert network.request(method, path).status_code == 401, (method, path)
    for path in ("/static/app.js", "/static/phone/../app.js", "/static/phone/%2e%2e/app.js", "//api/status", "/openapi.json"):
        assert network.get(path).status_code == 401, path
    network.cookies.set(phone.COOKIE, "guess")
    assert network.get("/").status_code == 401
    for path in ("manifest.json", "icon-180.png", "icon-192.png", "icon-512.png"):     # the connect page's own files
        assert network.get("/static/phone/" + path).status_code == 200


def test_a_code_connects_a_phone_and_removing_it_locks_it_out(network, home):
    r = connected(network)
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie and "Path=/" in cookie
    page = network.get("/")
    assert page.status_code == 200 and re.search(r"/static/app\.js\?v=\d+", page.text)
    assert network.get("/api/status").json()["settings"]["capital"] > 0
    f = home / "data" / "phone.json"
    saved = json.loads(f.read_text())["devices"]
    key = network.cookies[phone.COOKIE]
    assert [d["name"] for d in saved] == ["iPhone"] and key not in f.read_text()        # only a hash is stored
    if sys.platform != "win32":
        assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert phone.remove(saved[0]["id"]) and not phone.remove(saved[0]["id"])
    assert network.get("/api/status").status_code == 401


def test_codes_expire_and_end_after_wrong_tries(network, monkeypatch):
    monkeypatch.setattr(phone.asyncio, "sleep", lambda s: _done())
    assert network.post("/connect", json={"code": "00000000"}).status_code == 403          # no code was made
    good = phone.new_code()["code"]
    wrong = f"{(int(good) + 1) % 10 ** 8:08d}"
    for _ in range(phone.CODE_TRIES - 1):
        assert network.post("/connect", json={"code": wrong}).status_code == 403
    assert network.post("/connect", json={"code": f"{good[:4]} {good[4:]}"}).status_code == 200      # as shown on screen
    phone.new_code()
    for _ in range(phone.CODE_TRIES):
        network.post("/connect", json={"code": "1"})
    assert phone.current_code() is None                                                    # guessed too often
    good = phone.new_code()["code"]
    now = phone.time.time()
    monkeypatch.setattr(phone.time, "time", lambda: now + phone.CODE_SECONDS + 1)
    assert network.post("/connect", json={"code": good}).status_code == 403
    for body in (b"", b"[]", b"{", b'{"code": null}', b"x" * 5000):
        assert network.post("/connect", content=body).status_code == 403


async def _done():
    return None


def test_phones_are_managed_only_on_the_computer(network, home, monkeypatch):
    connected(network)
    for method, path in (("GET", "/api/phone"), ("POST", "/api/phone"), ("POST", "/api/phone/code"), ("POST", "/api/phone/remove/x")):
        kw = {"json": {"on": False}} if path == "/api/phone" and method == "POST" else {}
        assert network.request(method, path, **kw).status_code == 403                      # a connected phone can't
        # not even with a forged Host header
        assert network.request(method, path, headers={"host": "localhost"}, **kw).status_code == 403
    mac = TestClient(server.app, base_url=LOCAL)
    assert mac.get("/api/phone").status_code == 200
    assert mac.get("/api/phone", headers={"origin": "https://evil.example"}).status_code == 403
    assert mac.get("/api/phone", headers={"host": "evil.example"}).status_code == 403      # DNS rebinding
    assert mac.post("/api/phone/code", headers={"origin": LOCAL}).status_code == 200


def test_switching_it_on_opens_a_guarded_port_and_off_closes_it(home, monkeypatch):
    monkeypatch.setattr(phone, "addresses", lambda: {"wifi": "192.168.1.5", "away": "100.101.102.103", "name": "Mac.local"})
    mac = TestClient(server.app, base_url=LOCAL)
    v = mac.get("/api/phone").json()
    assert not v["on"] and not v["running"] and v["links"] == [] and v["code"] is None     # off unless switched on
    v = mac.post("/api/phone", json={"on": True}).json()
    assert v["on"] and v["running"] and len(v["code"]["code"]) == 8
    wifi, away = v["links"]
    port = int(wifi["url"].rsplit(":", 1)[1])
    assert wifi["url"] == f"http://192.168.1.5:{port}" and away["url"] == f"http://100.101.102.103:{port}"
    assert v["name_url"] == f"http://Mac.local:{port}" and "<svg" in wifi["qr"]
    with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, headers={"user-agent": "Android"}) as c:
        assert c.get("/api/status").status_code == 401
        assert c.get("/api/status", headers={"host": "localhost"}).status_code == 401      # this port always needs a phone
        assert c.post("/connect", json={"code": v["code"]["code"]}).status_code == 200
        assert c.get("/api/status").status_code == 200
        assert c.get("/static/app.js").headers["content-encoding"] == "gzip"              # lighter on mobile data
        assert mac.get("/api/phone").json()["devices"][0]["name"] == "Android phone"
        phone.stop()
        phone.start_if_on(server.app)                                                     # the app restarts:
        assert phone.view()["links"][0]["url"].endswith(f":{port}")                       # same address,
        assert c.get("/api/status").status_code == 200                                    # still connected
        v = mac.post("/api/phone", json={"on": False}).json()
        assert not v["on"] and not v["running"] and phone.current_code() is None
        with pytest.raises(httpx.TransportError):
            c.get("/api/status")
    phone.start_if_on(server.app)
    assert not phone.running()


def test_a_busy_port_moves_on(home):
    phone._save({"on": True, "port": None, "devices": []})
    phone.start_if_on(server.app)
    first = phone._run["port"]
    phone.stop()
    s = phone._bind(first)                # another program takes it
    s.listen()
    try:
        phone.start_if_on(server.app)
        assert phone.running() and phone._run["port"] != first
        assert phone._load()["port"] == first          # tries the phone's saved address again next time
    finally:
        s.close()


MAC = """lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet6 fe80::1c2b%en0 prefixlen 64 secured scopeid 0xb
\tinet 192.168.1.23 netmask 0xffffff00 broadcast 192.168.1.255
bridge100: flags=8a63<UP,BROADCAST,SMART,RUNNING> mtu 1500
\tinet 192.168.64.1 netmask 0xffffff00 broadcast 192.168.64.255
utun4: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1280
\tinet 100.88.12.7 --> 100.88.12.7 netmask 0xffffffff
utun5: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1380
\tinet 10.8.0.2 --> 10.8.0.1 netmask 0xffffffff
"""
LINUX = """1: lo    inet 127.0.0.1/8 scope host lo
2: wlp3s0    inet 10.0.0.12/24 brd 10.0.0.255 scope global wlp3s0
3: docker0    inet 172.17.0.1/16 brd 172.17.255.255 scope global docker0
"""


@pytest.mark.parametrize("platform,text,wifi,away", [("darwin", MAC, "192.168.1.23", "100.88.12.7"),
                                                     ("linux", LINUX, "10.0.0.12", None),
                                                     ("darwin", MAC.split("en0")[0], None, None)])
def test_finds_the_wifi_and_tailscale_addresses(monkeypatch, platform, text, wifi, away):
    monkeypatch.setattr(phone.sys, "platform", platform)
    monkeypatch.setattr(phone, "_output", lambda *cmd: "Santoshs-MacBook-Pro\n" if cmd[0] == "scutil" else text)
    monkeypatch.setattr(phone, "_main_ip", lambda: "10.8.0.2")          # a VPN is the main route: still show the Wi-Fi
    a = phone.addresses()
    assert (a["wifi"], a["away"]) == (wifi, away)
    assert a["name"] == ("Santoshs-MacBook-Pro.local" if platform == "darwin" else None)


def test_works_without_the_qr_package(home, monkeypatch):
    monkeypatch.setitem(sys.modules, "segno", None)
    monkeypatch.setattr(phone, "addresses", lambda: {"wifi": "192.168.1.5", "away": None, "name": None})
    v = phone.switch(server.app, True)
    assert v["running"] and v["code"] and v["links"][0]["url"] and v["links"][0]["qr"] is None
