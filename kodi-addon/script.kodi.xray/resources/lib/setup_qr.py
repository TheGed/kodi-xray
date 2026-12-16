"""QR encoder for the locally discovered Web UI address only (version 5-M)."""
import ipaddress
import struct
import zlib
from urllib.parse import urlsplit

from .web_address import MOUNT

SIDE = 37


def _public_url(endpoint):
    # Never take a free-form URL from a phone request, or put credentials in a QR.
    if endpoint.state != "configured" or not endpoint.url:
        raise ValueError("No configured endpoint")
    parts = urlsplit(endpoint.url)
    if parts.scheme not in ("http", "https") or not parts.port:
        raise ValueError("Missing protocol or port")
    ip = ipaddress.ip_address(parts.hostname)
    if (ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local
            or "%" in parts.hostname or str(ip) == "255.255.255.255"
            or getattr(ip, "ipv4_mapped", None)):
        raise ValueError("Invalid local address")
    host = f"[{ip}]" if ip.version == 6 else str(ip)
    url = f"{parts.scheme}://{host}:{parts.port}{MOUNT}/"
    if endpoint.url != url or len(url) > 84:
        raise ValueError("Only the canonical Web UI address can be shared")
    return url


def _multiply(a, b):
    result = 0
    while b:
        if b & 1:
            result ^= a
        b >>= 1
        a = (a << 1) ^ (0x11D if a & 128 else 0)
    return result


def _parity(block):
    # Two equal 43-byte data blocks, each with 24 Reed-Solomon symbols.
    generator = [1]
    root = 1
    for _ in range(24):
        coefficients = generator + [0]
        for i, value in enumerate(generator):
            coefficients[i + 1] ^= _multiply(value, root)
        generator, root = coefficients, _multiply(root, 2)
    tail = [0] * 24
    for value in block:
        factor = tail[0] ^ value
        tail = [v ^ _multiply(factor, c) for v, c in zip(tail[1:] + [0], generator[1:])]
    return tail


def _bits(url):
    # ASCII byte mode with an 8-bit count, 4-bit terminator and alternating pad bytes.
    data = (0x400 | len(url)).to_bytes(2, "big")
    bits = (int.from_bytes(data + url.encode("ascii"), "big") << 4).to_bytes(len(url) + 2, "big")
    payload = (bits + bytes([236, 17]) * 43)[:86]
    a, b = payload[:43], payload[43:]
    words = list(zip(a, b)) + list(zip(_parity(a), _parity(b)))
    for pair in words:
        for word in pair:
            for shift in range(7, -1, -1):
                yield word >> shift & 1
    yield from (0,) * 7


def _matrix(bits, mask):
    n = SIDE
    rows = [[None] * n for _ in range(n)]
    for y, x in ((3, 3), (3, n - 4), (n - 4, 3), (30, 30)):
        align = y == x == 30
        size = 2 if align else 4
        for dy in range(-size, size + 1):
            for dx in range(-size, size + 1):
                if 0 <= x + dx < n and 0 <= y + dy < n:
                    distance = max(abs(dy), abs(dx))
                    rows[y + dy][x + dx] = int(distance != 1 if align else distance not in (2, 4))
    for i in range(8, n - 8):
        rows[6][i] = rows[i][6] = 1 - i % 2

    # Format level M has two zero high bits. Write both copies, low bit first.
    code = mask << 10
    for i in range(14, 9, -1):
        if code & (1 << i):
            code ^= 0x537 << (i - 10)
    code ^= (mask << 10) ^ 0x5412
    vertical = [0, 1, 2, 3, 4, 5, 7, 8] + list(range(n - 7, n))
    horizontal = list(range(n - 1, n - 9, -1)) + [7, 5, 4, 3, 2, 1, 0]
    for i, (y, x) in enumerate(zip(vertical, horizontal)):
        rows[y][8] = rows[8][x] = (code >> i) & 1
    rows[n - 8][8] = 1
    pos = 0
    for stripe, right in enumerate(range(n - 1, 0, -2)):
        if right <= 6:
            right -= 1
        for y in (range(n) if stripe % 2 else reversed(range(n))):
            for x in (right, right - 1):
                if rows[y][x] is not None:
                    continue
                p = x * y
                masks = ((x + y) % 2, y % 2, x % 3, (x + y) % 3, (y // 2 + x // 3) % 2,
                         p % 2 + p % 3, (p % 2 + p % 3) % 2, ((x + y) % 2 + p % 3) % 2)
                rows[y][x] = bits[pos] ^ (masks[mask] == 0)
                pos += 1
    assert pos == len(bits)
    return rows


def _penalty(rows):
    n = len(rows)
    score = abs(20 * sum(map(sum, rows)) - 10 * n * n) // (n * n) * 10
    for line in rows + list(zip(*rows)):
        run = 0
        for i, value in enumerate(line):
            run = run + 1 if i and value == line[i - 1] else 1
            score += 3 if run == 5 else int(run > 5)
        digits = "".join(map(str, line))
        score += 40 * (digits.count("10111010000") + digits.count("00001011101"))
    for y in range(1, n):
        for x in range(1, n):
            if rows[y][x] == rows[y - 1][x] == rows[y][x - 1] == rows[y - 1][x - 1]:
                score += 3
    return score


def _chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def address_and_png(endpoint, scale=6):
    if type(scale) is not int or not 1 <= scale <= 16:
        raise ValueError("Invalid module size")
    url = _public_url(endpoint)
    bits = tuple(_bits(url))
    matrix = min((_matrix(bits, mask) for mask in range(8)), key=_penalty)
    width = scale * (SIDE + 8)
    # Ink on ice blue. Leave four clear modules around every finder pattern.
    ink = bytes((11, 32, 48, 255))
    ice = bytes((215, 244, 250, 255))
    paper = ice * width
    lines = [paper] * (scale * 4)
    for row in matrix:
        line = b"".join((ink if cell else ice) * scale for cell in [0]*4 + row + [0]*4)
        lines.extend([line] * scale)
    lines.extend([paper] * (scale * 4))
    # Only round the outer corners, never the QR matrix.
    radius = scale * 3
    for y in range(radius):
        inset = radius - int((radius**2 - (radius-y-.5)**2)**.5 + .5)
        if inset:
            edge = bytes(inset * 4)
            lines[y] = lines[-1-y] = edge + ice * (width - 2*inset) + edge
    raw = b"".join(b"\0" + line for line in lines)
    header = struct.pack(">IIBBBBB", width, width, 8, 6, 0, 0, 0)
    png = (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(raw))
           + _chunk(b"IEND", b""))
    return url, png
