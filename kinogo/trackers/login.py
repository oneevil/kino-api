"""Logging in to trackers that want an account: a TorrentPier/phpBB login form posted, a login page's own form
submitted with its hidden fields. A captcha is told, never solved: the admin logs in in a browser and gives its cookie.
"""

from __future__ import annotations

from typing import Callable
from urllib.parse import urljoin

from .base import clean
from .session import Page, Session


async def tp_login(s: Session, path: str, form: dict[str, str], ok: Callable[[Page], bool]) -> None:
    """A TorrentPier/phpBB login form posted; its answer checked."""
    p = await s.post_form(path, form)
    if ok(p):
        return
    if p.doc.select_one('img[src*="captcha"], input[name^="cap_code"]') is not None:
        raise RuntimeError("the site asks for a captcha")
    el = p.doc.select_one("h4.warnColor1, div.msg-main, .mrg_16")
    raise RuntimeError(clean(el.get_text() if el else "") or "no logged-in marker after login")


async def form_login(s: Session, path: str, form_sel: str, values: dict[str, str], ok: Callable[[Page], bool]) -> None:
    """A login page loaded, its form submitted with all its hidden fields plus values."""
    p = await s.get(path)
    if ok(p):
        return
    form = p.doc.select_one(form_sel)
    if form is None:
        raise RuntimeError("login form not found")
    if form.select_one('img[src*="captcha"], img[src*="confirm"]') is not None:
        raise RuntimeError("the site asks for a captcha")
    fields: dict[str, str] = {}
    for inp in form.select("input[name]"):
        typ = str(inp.get("type") or "text").lower()
        name = str(inp.get("name"))
        if typ in ("checkbox", "radio") and not inp.has_attr("checked"):
            continue
        if typ == "submit" and name in fields:
            continue
        fields[name] = str(inp.get("value") or "")
    fields.update(values)
    action = urljoin(p.url, str(form.get("action") or path))
    res = await s.post_form(action, fields, referer=p.url)
    if ok(res):
        return
    again = await s.get("")  # some sites answer the POST with a redirect page: the start page once more
    if ok(again):
        return
    el = res.doc.select_one("h4, .warnColor1, .mrg_16, .error")
    raise RuntimeError(clean(el.get_text() if el else "") or "no logged-in marker after login")
