import ssl
import time
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from xray.server_runtime import bootstrap_deadline, tls_options, local_address
from xray.server_web import ServerWeb, install_routes


@pytest.fixture
def web(tmp_path):
    app = FastAPI()
    install_routes(app)
    svc = SimpleNamespace(settings=SimpleNamespace(tmdb_token=None))
    state = ServerWeb(tmp_path, time.monotonic()+900, 'a'*64, svc, lambda: None)
    app.state.server_web = state
    return app, state


def browser(app, addr="192.168.1.10", scheme="https"):
    return TestClient(app, base_url=scheme+"://server.local:8787", client=(addr, 1888))


def post(client, action, **body):
    return client.post("/setup/"+action, json=body, headers={"X-Xray": "1"})


def test_first_claim_deadline_is_bound_to_listener(web):
    app,state = web
    c = browser(app)
    assert bootstrap_deadline(100, docker=True) == 1000
    assert not bootstrap_deadline(100, docker=False)
    state.deadline = time.monotonic()-1
    assert not post(c,"status").json()["claimable"]
    assert post(c,"setup",password="example passphrase").status_code == 409
    state.deadline = time.monotonic()+900
    assert post(c,"setup",password="example passphrase").status_code == 200
    assert post(c,"setup",password="overwrite").status_code == 409
    assert post(c,"status").json()["signedIn"]


def test_require_local_secure_origin(web):
    app,state = web
    for c in [browser(app, "203.0.113.5"),browser(app, scheme="http")]:
        assert c.get("/").status_code == 403
        assert post(c,"setup",password="unused").status_code == 403
    c = browser(app)
    assert c.post("/setup/status",json={}).status_code == 403
    assert c.post("/setup/status",json={},headers={"X-Xray":"1","Origin":"https://other.local"}).status_code == 403
    assert post(c,"setup",password="x"*4400).status_code == 413
    assert not state.admin.is_initialized()
    assert local_address("::ffff:192.168.1.2") and not local_address("::ffff:203.0.113.2")


def test_pending_approval_prevents_idle_exit_until_expiry(web):
    app, state = web
    assert not state.awaiting_approval()
    link = post(browser(app), "link", name="Study").json()
    assert state.awaiting_approval()
    state.pending[link["request"]]["expires"] = 0
    assert not state.awaiting_approval()


def test_default_https_port_and_hostname_case(web):
    app, _ = web
    c = browser(app)
    headers = {"X-Xray": "1", "Host": "SERVER.local:443", "Origin": "https://server.local"}
    assert c.post("/setup/status", json={}, headers=headers).status_code == 200
    for origin in ["https://server.local:444", "http://server.local", "https://another.local"]:
        headers["Origin"] = origin
        assert c.post("/setup/status", json={}, headers=headers).status_code == 403


def test_authorize_only_client_holding_proof(web):
    app,state = web
    c=browser(app)
    kodi=browser(app)
    page=c.get("/")
    assert page.status_code==200 and "##" not in page.text
    assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
    link=post(kodi,"link",name="Living room").json()
    ticket=link["request"]
    token={"request":ticket,"proof":link["proof"]}
    assert post(kodi,"approve",request=ticket).status_code==401
    assert post(kodi,"poll",**token).status_code==202
    assert post(c,"setup",password="test phrase").status_code==200
    assert post(c,"approve",request=ticket).status_code==409
    assert post(c,"approve",request=ticket,tmdb="x"*32).status_code==200
    assert post(kodi,"poll",request=ticket,proof="wrong").status_code==404
    key=post(kodi,"poll",**token).json()["device"]
    assert not state.devices.accepts(key)
    assert not state.devices.entries()
    assert post(kodi,"poll",**token).status_code==404
    assert post(kodi,"confirm",request=ticket,device="wrong").status_code==404
    assert post(kodi,"confirm",request=ticket,device=key).status_code==200
    assert post(kodi,"confirm",request=ticket,device=key).status_code==200
    assert state.devices.accepts(key)
    read=post(c,"status")
    assert key not in read.text and "x"*32 not in read.text
    device=read.json()["devices"][0]
    assert device["name"]=="Living room"
    assert post(c,"revoke",id=device["id"]).status_code==200
    assert not state.devices.accepts(key)


def test_interrupted_client_storage_leaves_no_active_grant(web):
    app, state = web
    client = browser(app)
    post(client, "setup", password="temporary passphrase")
    link = post(client, "link", name="Interrupted").json()
    uid = link["request"]
    post(client, "approve", request=uid, tmdb="q" * 32)
    key = post(client, "poll", request=uid, proof=link["proof"]).json()["device"]
    assert not state.devices.accepts(key) and not state.devices.entries()
    state.pending[uid]["expires"] = 0
    assert not state.devices.accepts(key)
    assert post(client, "confirm", request=uid, device=key).status_code == 404
    assert not state.devices.accepts(key) and not state.devices.entries()


def test_admin_credentials_survive_idle_and_reset_revokes_session(web,tmp_path):
    app,state=web
    c=browser(app)
    assert post(c,"setup",password="password one").status_code==200
    app.state.server_web=ServerWeb(tmp_path,0,"b"*64,state.svc,lambda:None)
    assert post(c,"status").json()["signedIn"]
    state.admin.reset_password("password two")
    assert not post(c,"status").json()["signedIn"]
    assert post(c,"login",password="password one").status_code==401
    assert post(c,"login",password="password two").status_code==200
    assert post(c,"logout").status_code==200
    assert not post(c,"status").json()["signedIn"]


def test_tls_identity_persists(tmp_path,monkeypatch):
    for var in ["XRAY_TLS_CERT","XRAY_TLS_KEY"]:
        monkeypatch.delenv(var,raising=False)
    options,identity=tls_options(tmp_path)
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(options["ssl_certfile"],options["ssl_keyfile"])
    assert len(identity)==64 and tls_options(tmp_path)[1]==identity


def test_a_closed_setup_says_how_this_kind_of_server_opens_it(web, monkeypatch):
    from xray import server_web

    app, state = web
    c = browser(app)
    state.deadline = time.monotonic() - 1
    for platform, container, host in (("win32", None, "windows"), ("linux", "1", "docker"), ("linux", None, "service")):
        monkeypatch.setattr(server_web.sys, "platform", platform)
        if container:
            monkeypatch.setenv("XRAY_CONTAINER", container)
        else:
            monkeypatch.delenv("XRAY_CONTAINER", raising=False)
        assert post(c, "status").json()["host"] == host
    state.deadline = time.monotonic() + 900
    assert "host" not in post(c, "status").json()  # open: nothing to explain
