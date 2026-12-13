"""A magnet's info hash, and the magnet kept bare: the trackers in it may carry somebody's passkey."""

from __future__ import annotations

import base64
import hashlib
from urllib.parse import parse_qs, quote_plus, urlsplit


def magnet_hash(magnet: str) -> str:
    """A magnet's info hash as lower-case hex ("" none; base32 ones converted)."""
    try:
        u = urlsplit(magnet or "")
    except ValueError:
        return ""
    if u.scheme != "magnet":
        return ""
    for xt in parse_qs(u.query).get("xt", []):
        xt = xt.lower()
        if not xt.startswith("urn:btih:"):
            continue
        h = xt[len("urn:btih:"):]
        if len(h) == 40:
            try:
                bytes.fromhex(h)
                return h
            except ValueError:
                continue
        if len(h) == 32:
            try:
                return base64.b32decode(h.upper()).hex()
            except ValueError:
                continue
    return ""


def bare_magnet(m: str) -> str:
    """A magnet link with its info hash and name only."""
    if not (m or "").startswith("magnet:?"):
        return ""
    q = parse_qs(m[len("magnet:?"):])
    xt = (q.get("xt") or [""])[0]
    if not xt:
        return ""
    out = "magnet:?xt=" + xt
    dn = (q.get("dn") or [""])[0]
    if dn:
        out += "&dn=" + quote_plus(dn)
    return out


def _skip(data: bytes, i: int) -> int:
    """The end of the bencoded value at i."""
    c = data[i:i + 1]
    if c == b"i":
        return data.index(b"e", i) + 1
    if c in (b"l", b"d"):
        i += 1
        while data[i:i + 1] != b"e":
            i = _skip(data, i)
        return i + 1
    colon = data.index(b":", i)
    return colon + 1 + int(data[i:colon])


def torrent_hash(data: bytes) -> str:
    """A .torrent's info hash (the SHA-1 of its bencoded info dictionary) as lower-case hex; "" not a torrent."""
    try:
        if data[:1] != b"d":
            return ""
        i = 1
        while data[i:i + 1] != b"e":
            colon = data.index(b":", i)
            n = int(data[i:colon])
            key = data[colon + 1:colon + 1 + n]
            start = colon + 1 + n
            end = _skip(data, start)
            if key == b"info":
                return hashlib.sha1(data[start:end]).hexdigest()
            i = end
    except (ValueError, IndexError):
        return ""
    return ""
