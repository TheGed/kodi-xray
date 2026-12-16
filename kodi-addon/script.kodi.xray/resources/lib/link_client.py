"""Local External engine authorization. No redirects or plain HTTP fallback."""
import hashlib
import hmac
import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
from http.cookies import SimpleCookie
from urllib.parse import urlsplit

from .server_profiles import DeviceKey
from . import api

_ALLOWED = tuple(ipaddress.ip_network(x) for x in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))


def address(raw):
    value = raw.strip().rstrip("/")
    if not value:
        raise ValueError("Enter your server address.")
    if "://" not in value:
        value = "https://" + value
    parts = urlsplit(value)
    if (parts.scheme != "https" or parts.username is not None or parts.path or parts.query or parts.fragment
            or not parts.hostname or parts.port == 0 or not re.fullmatch("[a-zA-Z0-9.:-]+", parts.hostname)):
        raise ValueError("Check the server address.")
    host = parts.hostname
    if ":" in host:
        host = "[" + host + "]"
    return "https://{}:{}".format(host, parts.port or 8787)


def _resolve(host, port):
    results = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    for info in results:
        value = ipaddress.ip_address(info[4][0])
        value = getattr(value, "ipv4_mapped", None) or value
        if value.is_loopback or any(value in network for network in _ALLOWED):
            return str(value)
    raise ValueError("Use a local server address.")


class Rejected(ValueError):
    def __init__(self, status):
        self.status = status
        super().__init__("Server Setup did not accept this request.")


class Link:
    def __init__(self, value, name, certificate=""):
        self.url = address(value)
        self.name = name
        self.certificate = certificate
        self.pending = None
        self.cookie = ""
        self.until = 0

    def post(self, action, **kwargs):
        parts = urlsplit(self.url)
        host = _resolve(parts.hostname, parts.port)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        conn = api._PairedHTTPS(host, parts.port, timeout=api.CONNECT_TIMEOUT, context=context)
        conn.handshake_timeout = 12
        with api._OPEN_LOCK:
            if api._CLOSED.is_set():
                raise RuntimeError("Kodi is stopping")
            api._OPEN.add(conn)
        try:
            conn.connect()
            conn.auto_open = 0
            digest = hashlib.sha256(conn.sock.getpeercert(True)).hexdigest()
            if not self.certificate:
                if action != "status":
                    raise ValueError("Verify the server identity first.")
                self.certificate = digest
            if not hmac.compare_digest(self.certificate, digest):
                raise ValueError("Server identity changed. Check the address.")
            headers = {"Content-Type": "application/json", "X-XRay": "1", "Host": parts.netloc}
            if self.cookie:
                headers["Cookie"] = self.cookie
            conn.request("POST", "/setup/" + action, json.dumps(kwargs).encode(), headers)
            response = conn.getresponse()
            if response.status not in (200, 202):
                raise Rejected(response.status)
            data = response.read(65537)
            if len(data) > 65536:
                raise ValueError("Invalid server response")
            answer = json.loads(data)
            if not isinstance(answer, dict):
                raise ValueError("Invalid server response")
            if response.getheader("Set-Cookie"):
                jar = SimpleCookie(response.getheader("Set-Cookie"))
                if "__Host-XRayAdmin" in jar:
                    self.cookie = "__Host-XRayAdmin=" + jar["__Host-XRayAdmin"].value
            return answer
        finally:
            with api._OPEN_LOCK:
                api._OPEN.discard(conn)
            conn.close()

    def status(self):
        reply = self.post("status")
        if reply.get("identity") != self.certificate:
            raise ValueError("Invalid X-Ray server identity")
        return reply

    def begin(self):
        reply = self.post("link", name=self.name)
        if (reply.get("identity") != self.certificate or
                not re.fullmatch("[a-zA-Z0-9_-]{32}", reply.get("request", "")) or
                not re.fullmatch("[a-zA-Z0-9_-]{43}", reply.get("proof", ""))):
            raise ValueError("Invalid authorization request")
        self.pending = {"request": reply["request"], "proof": reply["proof"]}
        self.until = time.monotonic() + 300
        return self.url + "/#link=" + reply["request"]

    def poll(self):
        if not self.pending or self.until <= time.monotonic():
            raise ValueError("Connection request expired.")
        reply = self.post("poll", **self.pending)
        if reply.get("waiting") is True:
            return None
        key = reply.get("device", "")
        if not re.fullmatch("xrd1_[A-Za-z0-9_-]{43}", key):
            raise ValueError("Invalid connection")
        self.confirmation = self.pending["request"]
        self.pending = None
        return DeviceKey(key, self.certificate)

    def confirm(self, key):
        """Called only after the verified key has been atomically stored by Kodi."""
        answer = self.post("confirm", request=self.confirmation, device=str(key))
        if answer.get("confirmed") is not True:
            raise ValueError("Server did not confirm this device.")
