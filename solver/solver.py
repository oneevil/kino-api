"""The trackers' solver: pages opened in a Firefox with a real fingerprint (invisible-playwright's), to the Cloudflare
challenges and site gates the crawl meets. Two calls, JSON in and out:

  POST /v1   {"cmd": "request.get", "url", "maxTimeout"}     FlareSolverr's call: the page opened, Cloudflare's
             interstitial ("Just a moment...") waited out, its box ticked when it shows one; the answer
             {"status": "ok", "solution": {"url", "status", "cookies", "userAgent", "response"}}: the cookies are good
             for the address this runs from, with that User-Agent.
  POST /gate {"url", "cookie", "maxTimeout"}                 a site's own Turnstile page in front of it (PornoLab's):
             the box ticked until the site sets the cookie it lets browsers in with; only that cookie is given.
  GET  /health                                               {"status": "ok"}

Only http(s) addresses on public hosts are opened (a name is resolved first: no loopback, private, link-local
or the like — the solver must not be a way into the containers next to it); SOLVER_ALLOWED_HOSTS (a comma list of
domains, a domain also covering its subdomains) narrows it to the trackers' sites.

A browser is started for each call and closed after it (calls are rare: a few an hour); one call at a time.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import os
import socket
import time
from typing import Any
from urllib.parse import urlsplit

from aiohttp import web
from invisible_playwright.async_api import InvisiblePlaywright

log = logging.getLogger("solver")

TIMEZONE = os.environ.get("TZ", "Europe/Moscow")
LOCALE = os.environ.get("BROWSER_LOCALE", "ru-RU")
PORT = int(os.environ.get("PORT", "8191"))

TOKEN = 'input[name="cf-turnstile-response"]'
INTERSTITIAL = 'script[src*="/cdn-cgi/challenge-platform/"]'
CLICK_EVERY = 4.0  # seconds between clicks on a box: the widget needs that long to answer one
SUBMIT_AFTER = 5.0  # a gate page posts its form itself once the box is answered; past this the button is pressed
POLL = 0.5

one_at_a_time = asyncio.Lock()

ALLOWED_HOSTS = tuple(
    h.strip().lower().strip(".") for h in os.environ.get("SOLVER_ALLOWED_HOSTS", "").split(",") if h.strip()
)


def host_allowed(host: str, allowed: tuple[str, ...] = ALLOWED_HOSTS) -> bool:
    """host is one of allowed or under one of them; any host when allowed is empty"""
    host = host.lower().strip(".")
    return not allowed or any(host == a or host.endswith("." + a) for a in allowed)


def public_ip(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not addr.is_multicast


async def refused(url: str) -> str | None:
    """why url may not be opened, None when it may"""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "a bad url"
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "only http(s) urls are opened"
    if parts.username or parts.password:
        return "no credentials in the url"
    host = parts.hostname
    if not host_allowed(host):
        return f"{host} is not among SOLVER_ALLOWED_HOSTS"
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, parts.port or 443, type=socket.SOCK_STREAM)
    except OSError:
        return f"{host} does not resolve"
    if not infos or not all(public_ip(info[4][0]) for info in infos):
        return f"{host} is not a public address"
    return None


async def guard(route: Any) -> None:
    """every navigation (a redirect, a link the page follows) is checked as the first address is"""
    request = route.request
    if request.is_navigation_request() and await refused(request.url):
        await route.abort("blockedbyclient")
        return
    await route.continue_()


class Browser:
    """invisible-playwright's Firefox for one call: a page in a fresh context."""

    def __init__(self) -> None:
        self.cm = InvisiblePlaywright(
            headless=True, humanize=True, locale=LOCALE, timezone=TIMEZONE,
            extra_prefs={
                "browser.tabs.remote.useCrossOriginOpenerPolicy": False,
                "browser.tabs.remote.useCrossOriginEmbedderPolicy": False,
            },
        )

    async def __aenter__(self) -> tuple[Any, Any]:
        browser = await self.cm.__aenter__()
        ctx = await browser.new_context()
        await ctx.route("**/*", guard)
        return ctx, await ctx.new_page()

    async def __aexit__(self, *exc: Any) -> None:
        await self.cm.__aexit__(*exc)


async def count(page: Any, selector: str) -> int:
    try:
        return await page.locator(selector).count()
    except Exception:  # noqa: BLE001  (a navigation in between: nothing to see this time)
        return 0


async def answered(page: Any) -> bool:
    """Turnstile has filled in its token: the box is done, the page goes on itself."""
    with contextlib.suppress(Exception):
        if await page.locator(TOKEN).count():
            return bool(await page.locator(TOKEN).first.input_value(timeout=1000))
    return False


async def click_box(page: Any) -> bool:
    """The box clicked through its container (the widget's own frame is a closed shadow root): the container is the
    first ancestor of the token input with a widget's size, the box 25 px in from its left edge."""
    for depth in (1, 2, 3, 4):
        with contextlib.suppress(Exception):
            el = page.locator(f"{TOKEN} >> xpath=ancestor::div[{depth}]")
            if not await el.count():
                continue
            box = await el.first.bounding_box(timeout=1000)
            if box and box["width"] > 40 and 20 < box["height"] < 120:
                await page.mouse.move(box["x"] + 25, box["y"] + box["height"] / 2)
                await page.mouse.down()
                await page.mouse.up()
                return True
    return False


def deadline_of(body: dict[str, Any]) -> float:
    return time.monotonic() + max(int(body.get("maxTimeout") or 60000), 5000) / 1000


def cookie_list(cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    keys = ("name", "value", "domain", "path", "expires", "httpOnly", "secure")
    return [{k: c.get(k) for k in keys} for c in cookies]


def error(message: str, status: int) -> web.Response:
    log.warning("%s", message)
    return web.json_response({"status": "error", "message": message}, status=status)


def answers_errors(handler: Any) -> Any:
    """A failure outside the page's own (the browser not starting) answered as one too, not as a bare 500."""
    async def wrapped(request: web.Request) -> web.Response:
        try:
            return await handler(request)
        except Exception as e:  # noqa: BLE001
            return error(f"{request.path[1:]}: {e}", 502)
    return wrapped


@answers_errors
async def v1(request: web.Request) -> web.Response:
    body = await request.json()
    if body.get("cmd") != "request.get" or not body.get("url"):
        return error("only request.get with a url is supported", 400)
    url, deadline = str(body["url"]), deadline_of(body)
    if why := await refused(url):
        return error(f"v1: {why}", 403)
    start, clicks = time.monotonic(), 0
    async with one_at_a_time, Browser() as (ctx, page):
        try:
            last: list[int] = []  # the main frame's documents' statuses: the page after the challenge is the last one

            def seen(r: Any) -> None:
                with contextlib.suppress(Exception):
                    if r.request.resource_type == "document" and r.frame == page.main_frame:
                        last.append(r.status)

            page.on("response", seen)
            resp = await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            first = resp.status if resp else 0
            next_click, clear = 0.0, 0
            while time.monotonic() < deadline:
                if await count(page, INTERSTITIAL):
                    clear = 0
                    if time.monotonic() >= next_click and not await answered(page) and await click_box(page):
                        clicks += 1
                        next_click = time.monotonic() + CLICK_EVERY
                else:
                    clear += 1
                    if clear >= 2:  # gone on two looks in a row: not a navigation between two rounds
                        break
                await asyncio.sleep(POLL)
            else:
                return error(f"the challenge is still there after {body.get('maxTimeout')} ms ({clicks} click(s))",
                             408)
            if clicks:
                await asyncio.sleep(1.5)  # the cookie the passed challenge sets comes with the page after it
            with contextlib.suppress(Exception):
                await page.wait_for_load_state("domcontentloaded", timeout=10000)
            html = await page.content()
            ua = await page.evaluate("navigator.userAgent")
            cookies = await ctx.cookies()
            final = page.url
        except Exception as e:  # noqa: BLE001  (the browser's errors are many; each one is the same answer)
            return error(f"v1: {e}", 502)
    log.info("v1 %s in %.1f s, %d click(s)", url[:80], time.monotonic() - start, clicks)
    return web.json_response({"status": "ok", "message": "Challenge solved!" if clicks else "", "solution": {
        "url": final, "status": (last[-1] if last else first) or 200, "cookies": cookie_list(cookies), "userAgent": ua, "response": html,
    }})


@answers_errors
async def gate(request: web.Request) -> web.Response:
    body = await request.json()
    url, name = str(body.get("url") or ""), str(body.get("cookie") or "")
    if not url or not name:
        return error("gate wants a url and a cookie name", 400)
    if why := await refused(url):
        return error(f"gate: {why}", 403)
    deadline = deadline_of(body)
    start, clicks = time.monotonic(), 0
    async with one_at_a_time, Browser() as (ctx, page):
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            next_click, answered_at = 0.0, 0.0
            while time.monotonic() < deadline:
                got = [c for c in await ctx.cookies() if c.get("name") == name]
                if got:
                    ua = await page.evaluate("navigator.userAgent")
                    log.info("gate %s in %.1f s, %d click(s)", url[:80], time.monotonic() - start, clicks)
                    return web.json_response({"status": "ok", "message": "", "solution": {
                        "url": page.url, "userAgent": ua, "cookies": cookie_list(got)}})
                if await answered(page):
                    answered_at = answered_at or time.monotonic()
                    if time.monotonic() - answered_at > SUBMIT_AFTER:
                        with contextlib.suppress(Exception):
                            btn = page.locator("form button, form input[type=submit]")
                            if await btn.count():
                                await btn.first.click()
                        answered_at = time.monotonic()
                elif time.monotonic() >= next_click and await click_box(page):
                    clicks += 1
                    next_click = time.monotonic() + CLICK_EVERY
                await asyncio.sleep(POLL)
        except Exception as e:  # noqa: BLE001
            return error(f"gate: {e}", 502)
    return error(f"gate: no {name} cookie in {body.get('maxTimeout') or 60000} ms ({clicks} click(s))", 408)


async def health(_: web.Request) -> web.Response:
    return web.json_response({"status": "ok"})


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(message)s")
    app = web.Application(client_max_size=1 << 20)
    app.add_routes([web.post("/v1", v1), web.post("/gate", gate), web.get("/health", health)])
    web.run_app(app, host="0.0.0.0", port=PORT, access_log=None, print=None)  # noqa: S104


if __name__ == "__main__":
    main()
