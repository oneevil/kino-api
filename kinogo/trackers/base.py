"""What every tracker driver shares: the release, the driver's description, the parsing helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol, runtime_checkable
from urllib.parse import parse_qsl

MSK = timezone(timedelta(hours=3), "MSK")

# a tracker's own category N is reported as 100000+N, as Jackett does
CUSTOM_BASE = 100000


class LoggedOut(Exception):
    """A page shows the session is gone: the tracker logs in and asks again."""


class Resting(Exception):
    """The tracker asked to slow down (a 429): its pages wait out the pause, the same page again after it."""


class Gone(Exception):
    """The tracker says the release is no more (a 404, "topic not found", a page with no torrent to it): the hash step
    drops it from the table."""


class Gated(Exception):
    """The site's own browser check stands in front of it (one a person has to pass): not a pause, the admin's to fix."""


class IndexFailed(Exception):
    """Storing failed on our database, not on the tracker: the page is fine and is walked again, never skipped."""


class HTTPError(Exception):
    def __init__(self, path: str, status: int) -> None:
        super().__init__(f"{path}: HTTP {status}")
        self.status = status


@dataclass(frozen=True)
class Cat:
    id: str
    newznab: int
    desc: str = ""


@dataclass(frozen=True)
class Info:
    id: str
    name: str
    site: str
    type: str  # public | semi-private | private
    cats: tuple[Cat, ...] = ()
    charset: str = ""  # "windows-1251" or "" (UTF-8): for request parameters
    site_cats: bool = False  # the driver filters by the tracker's categories on the site
    parallel: int = 2  # requests to the site at once
    referer: bool = False  # the site wants its own address as Referer
    referer_url: str = ""  # a Referer the site wants on every request (Ultradox's gate lets in search engines' visitors)
    ca: str = ""  # a PEM file in trackers/certs/ trusted besides the system's: a site that serves no intermediate
    gate_cookie: str = ""  # the cookie the site's own browser check (a Turnstile page) lets browsers in with
    gate_clear: tuple[str, ...] = ()  # cookies dropped when the gate is passed: the site's "not passed" marks
    tags: tuple[str, ...] = ()  # "adult": kept out of general searches
    freeleech: bool = False


@dataclass
class Release:
    title: str
    ref: str  # the tracker's own id of it (topic, torrent)
    details: str = ""  # the topic page's absolute URL
    magnet: str = ""
    infohash: str = ""
    cat: str = ""  # the tracker's category id; "" unknown
    size: int = 0
    seeders: int = 0
    leechers: int = 0
    grabs: int = 0
    date: datetime | None = None
    extra: dict[str, str] = field(default_factory=dict)


@runtime_checkable
class Lister(Protocol):
    def listings(self, cats: list[int]) -> list[str]: ...

    async def list(self, s: Any, listing: str, cursor: str) -> tuple[list[Release], str]: ...


class Driver(Protocol):
    info: Info

    async def search(self, s: Any, text: str, cats: list[str]) -> list[Release]: ...


# ---- parsing helpers ----

_size_re = re.compile(r"([\d.,\s\xa0]+)\s*([KMGT]?i?B|[КМГТ]?Б|байт|bytes?)", re.I)


def parse_size(s: str) -> int:
    """ "1.37 GB", "1,37 ГБ", "734 MB", "4.5&nbsp;TB", "123456 bytes" -> bytes."""
    m = _size_re.search(s.replace("\xa0", " "))
    if not m:
        try:
            return int(s.strip())
        except ValueError:
            return 0
    num = m.group(1).strip().replace(" ", "").replace(",", ".")
    try:
        v = float(num)
    except ValueError:
        return 0
    unit = m.group(2).upper()
    mult = 1
    for i, (lat, cyr) in enumerate((("K", "К"), ("M", "М"), ("G", "Г"), ("T", "Т")), start=1):
        if unit.startswith(lat) or unit.startswith(cyr):
            mult = 1 << (10 * i)
    return int(v * mult)


_int_re = re.compile(r"-?\d+")


def atoi(s: str | None) -> int:
    """The first integer in s ("  12 ", "Сиды: 5"); 0 when none."""
    m = _int_re.search((s or "").replace(" ", "").replace("\xa0", ""))
    return int(m.group()) if m else 0


_hash_re = re.compile(r"\b([a-f0-9]{40})\b", re.I)


def info_hash(magnet: str) -> str:
    m = _hash_re.search(magnet or "")
    return m.group(1).upper() if m else ""


_RU_MONTHS = {
    "янв": 1, "фев": 2, "мар": 3, "апр": 4, "май": 5, "мая": 5, "июн": 6, "июл": 7, "авг": 8, "сен": 9,
    "окт": 10, "ноя": 11, "дек": 12,
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10,
    "nov": 11, "dec": 12,
}


def ru_month(s: str) -> int:
    return _RU_MONTHS.get(s.lower()[:3], 0)


def query_param(href: str, name: str) -> str:
    if "?" in href:
        href = href.split("?", 1)[1]
    for k, v in parse_qsl(href, keep_blank_values=True):
        if k == name:
            return v
    return ""


def clean(s: str | None) -> str:
    return " ".join((s or "").split())


def unix_msk(n: int) -> datetime | None:
    return datetime.fromtimestamp(n, MSK) if n > 0 else None


def forums_for(all_cats: tuple[Cat, ...], cats: list[int]) -> list[str]:
    """The tracker's sections for the index scope, in the order of cats: an exact Newznab category (2045) takes its
    forums, a parent (2000) the forums of all its subcategories not taken yet."""
    seen: set[str] = set()
    out: list[str] = []
    for want in cats:
        for c in all_cats:
            match = c.newznab == want or (want % 1000 == 0 and c.newznab // 1000 == want // 1000)
            if match and c.id not in seen:
                seen.add(c.id)
                out.append(c.id)
    return out


def expand_cats(req: list[int]) -> set[int]:
    """Requested categories as a set: a parent (2000) includes its subcategories (2010..2090)."""
    out: set[int] = set()
    for c in req:
        out.add(c)
        if c < CUSTOM_BASE and c % 1000 == 0:
            out.update(range(c, c + 1000))
    return out
