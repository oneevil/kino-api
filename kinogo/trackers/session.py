"""A tracker's HTTP client: a browser's User-Agent on every request (redirects too), a few requests at once, the
site's charset, cookies kept in the database (a restart keeps the login), Cloudflare's challenge solved through
FlareSolverr when one is configured. Nothing goes to a tracker past it: trackers ban bot-looking clients, and the
server shares one public IP with everything else at home.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import re
import socket
import ssl
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlencode, urljoin, urlsplit

import aiohttp
from bs4 import BeautifulSoup
from yarl import URL

from .base import Gated, HTTPError

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
MAX_BODY = 32 << 20


class Store(Protocol):
    async def get(self, key: str) -> Any: ...

    async def set(self, key: str, value: Any) -> None: ...

    async def delete(self, key: str) -> None: ...


@dataclass
class Account:
    username: str = ""
    password: str = ""
    cookie: str = ""  # a raw Cookie header (TeamHD: bound to the browser's User-Agent)
    user_agent: str = ""


class Page:
    """A fetched page decoded to text; its document parsed on first use."""

    def __init__(self, url: str, status: int, text: str) -> None:
        self.url = url
        self.status = status
        self.text = text
        self._doc: BeautifulSoup | None = None

    @property
    def doc(self) -> BeautifulSoup:
        if self._doc is None:
            self._doc = BeautifulSoup(self.text, "lxml")
        return self._doc


_meta_charset = re.compile(rb"""<meta[^>]+charset=["']?([\w-]+)""", re.I)


def decode(body: bytes, content_type: str | None) -> str:
    cs = ""
    if content_type and "charset=" in content_type.lower():
        cs = content_type.lower().split("charset=", 1)[1].split(";")[0].strip().strip('"')
    if not cs:
        m = _meta_charset.search(body[:4096])
        if m:
            cs = m.group(1).decode("ascii", "replace").lower()
    if cs in ("cp1251", "windows-1251", "win-1251"):
        cs = "cp1251"
    try:
        return body.decode(cs or "utf-8", "replace")
    except LookupError:
        return body.decode("utf-8", "replace")


async def read_body(resp: aiohttp.ClientResponse) -> bytes:
    """The whole body, up to MAX_BODY (a read of n bytes gives only what has come so far)."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in resp.content.iter_chunked(1 << 16):
        chunks.append(chunk)
        size += len(chunk)
        if size >= MAX_BODY:
            break
    return b"".join(chunks)[:MAX_BODY]


def same_site(host: str, site: str) -> bool:
    host, site = host.lower(), site.lower().removeprefix("www.")
    return host == site or host.endswith("." + site)


MAX_REDIRECTS = 10


def public_ip(ip: str) -> bool:
    addr = ipaddress.ip_address(ip.split("%", 1)[0])
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not addr.is_multicast


async def redirect_allowed(url: str, site: str) -> bool:
    """A redirect's target may be followed: http(s), and the tracker's own site or a host on public addresses only
    (a tracker gone bad must not send the crawl into the containers next to it or the server's own loopback)."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme not in ("http", "https") or not host:
        return False
    try:
        if not public_ip(host):
            return False  # an address literal: public ones only, the site's own name or not
        return True
    except ValueError:
        pass  # a name
    if site and same_site(host, site):
        return True
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, parts.port or 443, type=socket.SOCK_STREAM)
    except OSError:
        return False
    return bool(infos) and all(public_ip(info[4][0]) for info in infos)


def is_challenge(status: int, headers: Any, body: bytes) -> bool:
    if status not in (403, 503):
        return False
    return (
        headers.get("cf-mitigated", "") == "challenge"
        or b"<title>Just a moment" in body
        or b"challenges.cloudflare.com" in body
    )


CERTS = Path(__file__).with_name("certs")


def trust(ca: str) -> ssl.SSLContext | None:
    """The system's trust and a site's own PEM file (trackers/certs/<ca>) beside it; None: the default context. Torrent.by
    serves its certificate without the intermediate that signed it: browsers fetch it themselves, Python does not."""
    if not ca:
        return None
    ctx = ssl.create_default_context()
    ctx.load_verify_locations(cafile=str(CERTS / ca))
    return ctx


class Session:
    def __init__(
        self,
        tracker_id: str,
        site: str,
        *,
        charset: str = "",
        parallel: int = 2,
        account: Account | None = None,
        store: Store | None = None,
        flaresolverr: str = "",
        referer: bool = False,
        referer_url: str = "",
        ca: str = "",
        gate_cookie: str = "",
        gate_clear: tuple[str, ...] = (),
        timeout: float = 30.0,
        log: logging.Logger | None = None,
    ) -> None:
        self.id = tracker_id
        self.base = site.rstrip("/") + "/"
        self.enc = "cp1251" if charset.lower() == "windows-1251" else ""
        self.account = account or Account()
        self.store = store
        self.flaresolverr = flaresolverr
        self.referer = referer
        self.referer_url = referer_url
        self.ssl = trust(ca)
        self.gate_cookie = gate_cookie
        self.gate_clear = gate_clear
        self.timeout = timeout
        self.log = log or logging.getLogger(f"trackers.{tracker_id}")
        self.ua = self.account.user_agent or DEFAULT_UA
        self.sem = asyncio.Semaphore(max(parallel, 1))
        self._jar: aiohttp.CookieJar | None = None
        self._client: aiohttp.ClientSession | None = None
        self._saved = ""
        self._solve_lock = asyncio.Lock()
        self._solved_at = 0.0
        self._solve_blocked = 0.0
        self._gate_lock = asyncio.Lock()
        self._gate_at = 0.0
        self._gate_blocked = 0.0

    @property
    def jar(self) -> aiohttp.CookieJar:
        """Made on first use, inside the running loop (aiohttp's jar wants one); the config's cookie put in it."""
        if self._jar is None:
            self._jar = aiohttp.CookieJar(unsafe=True)
            self.apply_account_cookie()
        return self._jar

    def apply_account_cookie(self) -> None:
        """A browser's cookie from the config goes into the jar, for the site's own host only (a redirect to another
        host never carries it)."""
        pairs = {}
        for part in (self.account.cookie or "").split(";"):
            name, sep, value = part.strip().partition("=")
            if sep and name:
                pairs[name] = value
        if pairs and self._jar is not None:
            self._jar.update_cookies(pairs, URL(self.base))

    # ---- addresses and parameters ----

    def url(self, path: str) -> str:
        """A site-relative path ("forum/tracker.php") resolved, an absolute URL unchanged."""
        return urljoin(self.base, path)

    def encode(self, params: dict[str, Any] | list[tuple[str, str]]) -> str:
        """Parameters in the site's charset (cp1251 sites expect cp1251 percent-encoding)."""
        items = params.items() if isinstance(params, dict) else params
        flat: list[tuple[str, str]] = []
        for k, v in items:
            for x in v if isinstance(v, (list, tuple)) else [v]:
                flat.append((k, str(x)))
        return urlencode(flat, encoding=self.enc or "utf-8", errors="replace")

    def host(self) -> str:
        return urlsplit(self.base).hostname or ""

    # ---- requests ----

    def client(self) -> aiohttp.ClientSession:
        if self._client is None or self._client.closed:
            self._client = aiohttp.ClientSession(
                cookie_jar=self.jar, timeout=aiohttp.ClientTimeout(total=self.timeout),
                connector=aiohttp.TCPConnector(ssl=self.ssl) if self.ssl is not None else None,
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()

    def _headers(self, extra: dict[str, str] | None) -> dict[str, str]:
        h = {
            "User-Agent": self.ua,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
        }
        if self.referer_url:
            h["Referer"] = self.referer_url
        elif self.referer:
            h["Referer"] = self.base
        if extra:
            h.update(extra)
        return h

    async def _do(
        self, method: str, url: str, data: str | None, headers: dict[str, str] | None
    ) -> tuple[int, Any, bytes, str]:
        h = self._headers(headers)
        if data is not None:
            h.setdefault("Content-Type", "application/x-www-form-urlencoded")
        # redirects followed here, each target checked (redirect_allowed) before it is asked
        async with self.sem:
            for _ in range(MAX_REDIRECTS + 1):
                async with self.client().request(method, url, data=data, headers=h, allow_redirects=False) as resp:
                    location = resp.headers.get("Location")
                    if resp.status not in (301, 302, 303, 307, 308) or not location:
                        return resp.status, resp.headers, await read_body(resp), str(resp.url)
                    target = urljoin(str(resp.url), location)
                if not await redirect_allowed(target, self.host()):
                    raise RuntimeError(f"a redirect to {urlsplit(target).hostname or target!r} refused")
                if resp.status == 303 or (resp.status in (301, 302) and method == "POST"):
                    method, data = "GET", None
                    h = {k: v for k, v in h.items() if k.lower() != "content-type"}
                url = target
            raise RuntimeError("too many redirects")

    async def do(
        self, method: str, url: str, data: str | None = None, headers: dict[str, str] | None = None
    ) -> tuple[int, Any, bytes, str]:
        """A request with the session's headers: (status, headers, body, final URL). A Cloudflare challenge is
        solved once through FlareSolverr, its cookies and User-Agent kept, the request asked again; the site's own browser
        check (gate_cookie) passed by the solver's /gate, its cookie kept."""
        status, hdrs, body, final = await self._do(method, url, data, headers)
        if is_gate(status, body, final) or self._gated_post(method, status, body):
            if not (self.flaresolverr and self.gate_cookie):
                raise Gated("the site's browser check (challenge.php): pass it in a browser and give its cookie and "
                            "User-Agent in the tracker's settings")
            await self._pass_gate()
            status, hdrs, body, final = await self._do(method, url, data, headers)
            if is_gate(status, body, final) or self._gated_post(method, status, body):
                raise RuntimeError("the site's browser check is still there after the solver passed it")
        if not is_challenge(status, hdrs, body):
            return status, hdrs, body, final
        if not self.flaresolverr:
            raise RuntimeError("Cloudflare challenge, flaresolverr is not configured")
        await self._solve(url)
        status, hdrs, body, final = await self._do(method, url, data, headers)
        if is_challenge(status, hdrs, body):
            raise RuntimeError("Cloudflare challenge persists after solving")
        return status, hdrs, body, final

    async def _page(self, method: str, url: str, data: str | None = None, headers: dict[str, str] | None = None) -> Page:
        status, hdrs, body, final = await self.do(method, url, data, headers)
        p = Page(final, status, decode(body, hdrs.get("Content-Type")))
        if status >= 400:
            err = HTTPError(urlsplit(url).path, status)
            err.page = p  # type: ignore[attr-defined]
            raise err
        return p

    async def get(self, path: str, query: str = "") -> Page:
        u = self.url(path)
        if query:
            u += ("&" if "?" in u else "?") + query
        return await self._page("GET", u)

    async def fetch(self, path: str, query: str = "") -> bytes:
        """A file's bytes (a .torrent): HTTPError at a 4xx/5xx."""
        u = self.url(path)
        if query:
            u += ("&" if "?" in u else "?") + query
        status, _, body, _ = await self.do("GET", u)
        if status >= 400:
            raise HTTPError(urlsplit(u).path, status)
        return body

    async def post_form(self, path: str, form: dict[str, Any] | list[tuple[str, str]], referer: str = "") -> Page:
        """A form posted as a browser posts it: with Origin and Referer (Tapochek's login answers 403 "Login request
        origin could not be verified" without them)."""
        u = self.url(path)
        parts = urlsplit(u)
        h = {"Origin": f"{parts.scheme}://{parts.netloc}", "Referer": referer or self.base}
        return await self._page("POST", u, self.encode(form), h)

    async def post_raw(self, path: str, form: dict[str, Any], headers: dict[str, str] | None = None) -> bytes:
        h = {"Accept": "application/json,*/*", **(headers or {})}
        status, _, body, _ = await self.do("POST", self.url(path), self.encode(form), h)
        if status >= 400:
            raise HTTPError(path, status)
        return body

    def set_cookie(self, name: str, value: str) -> None:
        self.jar.update_cookies({name: value}, URL(self.base))

    def drop_cookies(self, names: tuple[str, ...]) -> None:
        """The named cookies out of the jar (aiohttp's has no delete: the rest put back as the site's own, the way the
        session keeps them: put back with their domain they would sit beside the ones the site sets next)."""
        if not names or not any(c.key in names for c in self.jar):
            return
        keep = {c.key: c.value for c in self.jar if c.key not in names}
        self.jar.clear()
        self.jar.update_cookies(keep, URL(self.base))

    # ---- Cloudflare ----

    async def _solve(self, url: str) -> None:
        async with self._solve_lock:
            now = time.monotonic()
            if now - self._solved_at < 30:
                return  # solved by a request beside this one
            if now < self._solve_blocked:
                raise RuntimeError("solving failed recently")
            start = time.monotonic()
            try:
                cookies, ua = await solve_challenge(self.flaresolverr, url)
            except Exception as error:
                self._solve_blocked = time.monotonic() + 300
                self.log.warning("challenge not solved: %s", error)
                raise
            self.jar.update_cookies(cookies, URL(url))
            self.ua = ua
            if self.store is not None:
                await self.store.set(f"trackers/ua/{self.id}", ua)
            await self.save_cookies()
            self._solved_at = time.monotonic()
            self.log.info("Cloudflare challenge solved in %d ms", (time.monotonic() - start) * 1000)

    def _gated_post(self, method: str, status: int, body: bytes) -> bool:
        """A POST that met a gated site's gate: its Turnstile page is a static error page, and nginx answers a POST to
        one with its bare 405 (PornoLab's login without pl_gate)."""
        return bool(self.gate_cookie) and method == "POST" and status == 405 and b"<center>nginx" in body

    async def _pass_gate(self) -> None:
        """The site's own browser check passed by the solver's /gate: its cookie into the jar, our User-Agent kept (the
        gate's cookie is not tied to one). A failure is an error as any other, with the tracker's pauses after it, and
        the solver is not asked again for 10 minutes."""
        async with self._gate_lock:
            now = time.monotonic()
            if now - self._gate_at < 30:
                return  # passed by a request beside this one
            if now < self._gate_blocked:
                raise RuntimeError("the site's browser check: the solver failed it recently")
            start = time.monotonic()
            try:
                cookies = await pass_gate(self.flaresolverr, self.base, self.gate_cookie)
            except Exception as error:
                self._gate_blocked = time.monotonic() + 600
                self.log.warning("browser check not passed: %s", error)
                raise RuntimeError(f"the site's browser check not passed: {error}") from error
            self.drop_cookies(self.gate_clear)
            self.jar.update_cookies(cookies, URL(self.base))
            await self.save_cookies()
            self._gate_at = time.monotonic()
            self.log.info("the site's browser check passed in %d ms", (time.monotonic() - start) * 1000)

    # ---- cookies kept ----

    def _cookie_list(self) -> list[dict[str, str]]:
        seen: set[str] = set()
        out = []
        for c in self.jar:
            if c.key in seen or not same_site(c["domain"] or self.host(), self.host()):
                continue
            seen.add(c.key)
            out.append({"n": c.key, "v": c.value})
        return out

    async def save_cookies(self) -> None:
        """The jar kept when it changed (after a login, after pages that refresh the session)."""
        data = json.dumps(self._cookie_list(), sort_keys=True)
        if data == self._saved or self.store is None:
            return
        self._saved = data
        await self.store.set(f"trackers/cookies/{self.id}", json.loads(data))

    async def load_cookies(self) -> bool:
        """The session kept from before into the jar; True when the config's cookie is new (an admin gave a fresh
        one): then it wins and the kept session, stale behind it, is dropped."""
        if self.store is None:
            return False
        ua = await self.store.get(f"trackers/ua/{self.id}")
        if isinstance(ua, str) and ua and not self.account.user_agent:
            self.ua = ua
        mine = hashlib.sha256(self.account.cookie.encode()).hexdigest()[:16] if self.account.cookie else ""
        if mine and await self.store.get(f"trackers/cookie_from/{self.id}") != mine:
            await self.store.delete(f"trackers/cookies/{self.id}")
            await self.store.set(f"trackers/cookie_from/{self.id}", mine)
            _ = self.jar  # the config's cookie alone
            self._saved = ""
            return True
        saved = await self.store.get(f"trackers/cookies/{self.id}")
        if not isinstance(saved, list):
            return False
        self.jar.update_cookies({c["n"]: c["v"] for c in saved if c.get("n")}, URL(self.base))
        self._saved = json.dumps(saved, sort_keys=True)
        return False

    async def clear_cookies(self) -> None:
        """The session dropped before a login; Cloudflare's clearance and the site gate's cookie kept (without it the
        login's POST meets the gate: PornoLab's nginx answers it 405)."""
        keep = {c.key: c.value for c in self.jar
                if c.key.startswith(("cf_", "__cf")) or (self.gate_cookie and c.key == self.gate_cookie)}
        self.jar.clear()
        if keep:
            self.jar.update_cookies(keep, URL(self.base))
        self._saved = ""
        if self.store is not None:
            await self.store.delete(f"trackers/cookies/{self.id}")


def is_gate(status: int, body: bytes, final: str) -> bool:
    """The site's own browser check (PornoLab's): its challenge.php, or its Turnstile page served as a 429."""
    return urlsplit(final).path.endswith("/challenge.php") or (status == 429 and b"turnstile" in body.lower())


async def pass_gate(solver: str, target: str, cookie: str) -> dict[str, str]:
    """The solver's /gate opens the page in its browser, ticks the box and gives the cookie the site set."""
    payload = {"url": target, "cookie": cookie, "maxTimeout": 60000}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=90)) as c:
        async with c.post(solver.rstrip("/") + "/gate", json=payload) as resp:
            out = await resp.json(content_type=None)
    if out.get("status") != "ok":
        raise RuntimeError(str(out.get("message") or out.get("detail") or "no answer"))
    got = {c["name"]: c["value"] for c in (out.get("solution") or {}).get("cookies") or [] if c.get("name") == cookie}
    if not got:
        raise RuntimeError(f"no {cookie} cookie in the answer")
    return got


async def solve_challenge(flaresolverr: str, target: str) -> tuple[dict[str, str], str]:
    """FlareSolverr opens the page in its browser: the cookies it got past the challenge with, and its User-Agent."""
    payload = {"cmd": "request.get", "url": target, "maxTimeout": 60000}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=75)) as c:
        async with c.post(flaresolverr.rstrip("/") + "/v1", json=payload) as resp:
            out = await resp.json(content_type=None)
    if out.get("status") != "ok":
        raise RuntimeError(f"flaresolverr: {out.get('message')}")
    sol = out.get("solution") or {}
    ua = sol.get("userAgent") or ""
    if not ua:
        raise RuntimeError("flaresolverr: no user agent in the solution")
    return {c["name"]: c["value"] for c in sol.get("cookies") or [] if c.get("name")}, ua
