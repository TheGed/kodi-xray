"""Persistent identity and private settings for the External engine only."""
from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import os
from pathlib import Path
import ssl
import tempfile
import time

from xray.server_auth import AdminPasswordStore

FIRST_OWNER_SECONDS = 15 * 60


def private_dir(data: Path) -> Path:
    # ProgramData itself also contains logs readable by desktop users.
    return data / "private" if os.name == "nt" else data


def write_private(path: Path, data: bytes, *, replace=True) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        stage = Path(out.name)
        try:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        except BaseException:
            out.close()
            stage.unlink(missing_ok=True)
            raise
    try:
        if replace:
            os.replace(stage, path)
        else:
            os.link(stage, path)
    finally:
        stage.unlink(missing_ok=True)


def local_address(host: str) -> bool:
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    addr = getattr(addr, "ipv4_mapped", None) or addr
    return addr.is_loopback or any(addr in net for net in _HOME_NETWORKS)


_HOME_NETWORKS = tuple(ipaddress.ip_network(block) for block in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7", "fe80::/10", "169.254.0.0/16"))


def _certificate() -> bytes:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.timezone.utc)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Kodi X-Ray Server")])
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                   .public_key(key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(now - dt.timedelta(days=1))
                   .not_valid_after(now + dt.timedelta(days=825))
                   .add_extension(x509.SubjectAlternativeName([
                       x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
                   .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
                   .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
                   .sign(key, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    return (key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
            + certificate.public_bytes(pem))


def tls_options(folder: Path) -> tuple[dict, str]:
    cert_path, key_path = os.getenv("XRAY_TLS_CERT"), os.getenv("XRAY_TLS_KEY")
    if bool(cert_path) != bool(key_path):
        raise RuntimeError("Provide both TLS paths")
    if not cert_path:
        pair = folder / "server-identity.pem"
        if not pair.exists():
            try:
                write_private(pair, _certificate(), replace=False)
            except FileExistsError:
                pass
        if pair.is_symlink() or (os.name == "posix" and pair.stat().st_mode & 0o077):
            raise RuntimeError("Check private TLS file permissions")
        cert_path = key_path = str(pair)
    data = Path(cert_path).read_text(encoding="ascii")
    end = "-----END CERTIFICATE-----"
    first = data[data.index("-----BEGIN CERTIFICATE-----"):data.index(end) + len(end)]
    digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(first)).hexdigest()
    return {"ssl_certfile": cert_path, "ssl_keyfile": key_path}, digest


def bootstrap_deadline(started: float, *, docker: bool) -> float:
    # Monotonic time is shared by the persistent listener and its disposable children.
    return started + FIRST_OWNER_SECONDS if docker else 0.0


def configure(folder: Path, settings) -> None:
    path = folder / "tmdb.key"
    if path.exists():
        from pydantic import SecretStr
        settings.tmdb_token = SecretStr(path.read_text(encoding="utf-8").strip())


def initialize_windows(folder: Path, password_file: Path) -> None:
    # Called only by the installer with a temporary, ACL-restricted file.
    if os.name != "nt" or not folder.is_dir() or folder.is_symlink():
        raise RuntimeError("A protected Windows server directory is required")
    store = AdminPasswordStore(folder)
    password = password_file.read_text(encoding="utf-8-sig")
    if not store.is_initialized():
        store.create_initial_password(password)
    tls_options(folder)


def check_windows_server(folder: Path, port: int, *, require_owner=True) -> bool:
    """A short-lived local installer probe. Verify the TLS identity before requesting readiness."""
    import http.client
    import hmac
    import json

    if require_owner and not AdminPasswordStore(folder).is_initialized():
        return False
    # A first Docker health check wakes the listener. Its child provisions
    # the identity during TLS startup. Do not send HTTP before checking it.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    conn = http.client.HTTPSConnection("127.0.0.1", port, timeout=12, context=context)
    try:
        conn.connect()
        conn.auto_open = 0
        if not os.getenv("XRAY_TLS_CERT") and not (folder / "server-identity.pem").is_file():
            return False
        _, digest = tls_options(folder)
        peer = hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest()
        if not hmac.compare_digest(peer, digest):
            return False
        conn.request("GET", "/api/v1/ready")
        response = conn.getresponse()
        return response.status == 200 and json.loads(response.read(65536)).get("status") == "ready"
    finally:
        conn.close()
