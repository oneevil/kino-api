"""A release's tracks as a KinoGo server read them and handed them in (the probe_inbox queue: TorrServer's ffprobe
answer and the torrent's file list), read here with our own parser into what is published (probes, probe_tracks,
probe_refs): a port of kino-db's torrserver.Read. A server never writes the tracks' tables itself."""

from __future__ import annotations

import base64
import hashlib
import html
import json
import math
import posixpath
import re
import struct
import time
from functools import lru_cache
from pathlib import Path
from typing import Any

_hash_re = re.compile(r"^[0-9a-fA-F]{40}$")
_forced = re.compile(r"forced|форс|надпис|\bsigns?\b", re.I)
_sub_ext = {".srt", ".vtt", ".ass", ".ssa"}
_video_ext = {".mkv", ".mp4", ".avi", ".m2ts", ".ts", ".mov", ".webm", ".m4v", ".wmv", ".mpg", ".mpeg", ".vob"}

_sxe = re.compile(r"s(\d{1,2})[ ._-]?e(\d{1,4})", re.I)
_xxy = re.compile(r"(?:^|[^\d])(\d{1,2})[xх](\d{1,3})(?:[^\d]|$)")
_ep_word = re.compile(r"(?:(\d{1,4})\s*(?:серия|series|эпизод))|(?:(?:серия|episode|эп\.?|ep\.?|e)\s*(\d{1,4}))", re.I)
_season = re.compile(r"(?:season|сезон|s)[ ._-]?(\d{1,2})(?:[^\d]|$)", re.I)
_leading = re.compile(r"^(\d{1,3})(?:[ ._-]|$)")
_sample = re.compile(r"sample|trailer|трейлер", re.I)


# ---- voices: who an audio track's title names ----

_not_a_name = re.compile(
    r"^(?:rus|ukr|eng|kaz|multi|\d+|original|оригинал|sub|subs|субтитры|лицензия|license|itunes|netflix|amazon|hdr\d*|dv|imax)$",
    re.I,
)
_name_prefix = re.compile(r"^(?:студи[яиейю]|от)\s+", re.I)


@lru_cache(maxsize=1)
def _voices() -> list[tuple[str, str]]:
    """The listed studios, authors and channels (voices.txt, kino-db's list), longest first."""
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    for line in (Path(__file__).with_name("voices.txt")).read_text(encoding="utf-8").splitlines():
        n = html.unescape(line.strip())
        if not n or n.startswith("#"):
            continue
        low = n.lower()
        if len(n) < 3 or low in seen or _not_a_name.match(n):
            continue  # a two-letter name would match half the titles
        seen.add(low)
        out.append((n, low))
    out.sort(key=lambda x: len(x[1].encode()), reverse=True)
    return out


def _word_rune(ch: str) -> bool:
    return ch == "_" or ch.isalpha() or ch.isdigit()


def _known_in(title: str) -> list[str]:
    low = title.lower()
    out = []
    for name, lname in _voices():
        i = low.find(lname)
        while i >= 0:
            a, b = i, i + len(lname)
            if (a == 0 or not _word_rune(low[a - 1])) and (b >= len(low) or not _word_rune(low[b])):
                out.append(name)
                break
            i = low.find(lname, i + 1)
    return out


def _clean_name(n: str) -> str:
    n = n.strip().strip(".-–— ")
    n = _name_prefix.sub("", n)
    return n.strip("\"'«»„“”`").strip()


def track_voice(title: str) -> str:
    """The short name an audio track's title stands for: a listed studio or author, "Дубляж" for a dub, else ""."""
    if not title:
        return ""
    known = _known_in(title)
    if known:
        return _clean_name(known[0])
    low = title.strip().lower()
    if low == "d" or "dub" in low or "дубляж" in low or "дублир" in low:
        return "Дубляж"
    return ""


# ---- the file list ----


def _base(p: str) -> str:
    return posixpath.basename(p.replace("\\", "/"))


def describe(files: list[dict]) -> list[dict]:
    """The files named, season and episode numbers found in their names and folders."""
    out = []
    for f in files:
        p = str(f.get("path") or "")
        name = _base(p)
        folder = posixpath.dirname(p.replace("\\", "/"))
        ext = posixpath.splitext(name)[1].lower()
        x = {"video": ext in _video_ext and not _sample.search(p), "season": 0, "episode": 0}
        base = name[: len(name) - len(ext)] if ext else name
        if m := _sxe.search(base):
            x["season"], x["episode"] = int(m.group(1)), int(m.group(2))
        elif m := _xxy.search(base):
            x["season"], x["episode"] = int(m.group(1)), int(m.group(2))
        elif m := _ep_word.search(base):
            x["episode"] = int((m.group(1) or "") + (m.group(2) or ""))
        elif m := _leading.search(base):
            x["episode"] = int(m.group(1))
        if not x["season"]:
            if m := _season.search(folder):
                x["season"] = int(m.group(1))
        out.append(x)
    return out


def contents(files: list[dict]) -> tuple[int, list[int], list[int], int]:
    """The release's video files and the seasons and episodes they are."""
    videos, seasons, episodes, count = 0, [0, 0], [0, 0], 0
    seen: set[tuple[int, int]] = set()

    def widen(r: list[int], n: int) -> None:
        if n <= 0:
            return
        if r[0] == 0 or n < r[0]:
            r[0] = n
        if n > r[1]:
            r[1] = n

    for f in describe(files):
        if not f["video"]:
            continue
        videos += 1
        widen(seasons, f["season"])
        widen(episodes, f["episode"])
        key = (f["season"], f["episode"])
        if f["episode"] > 0 and key not in seen:
            seen.add(key)
            count += 1
    return videos, seasons, episodes, count


# ---- the streams ----


def _guess_lang(p: str) -> str:
    low = p.lower()
    if "rus" in low or "рус" in low:
        return "rus"
    if "eng" in low or "англ" in low:
        return "eng"
    if "ukr" in low or "укр" in low:
        return "ukr"
    return ""


def _hdr(transfer: str, side: list) -> str:
    dv = plus = False
    for d in side or []:
        t = str((d or {}).get("side_data_type") or "").lower()
        dv = dv or "dovi" in t or "dolby vision" in t
        plus = plus or "hdr10+" in t or "smpte2094-40" in t or "dynamic metadata" in t
    if dv and transfer == "smpte2084":
        return "DV HDR10"
    if dv:
        return "DV"
    if plus:
        return "HDR10+"
    if transfer == "smpte2084":
        return "HDR10"
    if transfer == "arib-std-b67":
        return "HLG"
    return ""


def _int(v: Any, hi: int) -> int:
    """A count another server sent, 0..hi; anything else (not a number, out of range) is 0: a value the tables'
    integer columns cannot hold would fail the whole page's publish."""
    try:
        n = int(v or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    return n if 0 <= n <= hi else 0


MAX_CHANNELS = 64
MAX_SIDE = 100_000  # a frame's width or height
MAX_KBPS = 10_000_000
MAX_DURATION = 10_000_000.0  # seconds: about 115 days
MAX_NUMBER = 100_000  # a season, an episode
MAX_FILE_ID = 2**31 - 1


def _kbps(rate: Any, tags: dict) -> int:
    try:
        n = int(rate or 0)
    except (TypeError, ValueError):
        n = 0
    if not n:
        for k in ("BPS", "BPS-eng"):
            try:
                v = int(tags.get(k) or 0)
            except (TypeError, ValueError):
                v = 0
            if v > 0:
                n = v
                break
    kbps = (n + 500) // 1000
    return kbps if 0 <= kbps <= MAX_KBPS else 0


def _track(n: int, **kw: Any) -> dict:
    """A track as published: empty values left out (as Go's omitempty)."""
    t = {"n": n}
    for k, v in kw.items():
        if v:
            t[k] = v
    return t


def tracks_from(probe: Any, files: list[dict]) -> tuple[float, str, list[dict], list[dict]]:
    """TorrServer's ffprobe answer and the torrent's files: duration, video, audio tracks, subtitle tracks and files."""
    duration, video, audio, subs = 0.0, "", [], []
    if isinstance(probe, dict):
        try:
            duration = float((probe.get("format") or {}).get("duration") or 0)
        except (TypeError, ValueError, OverflowError):
            duration = 0.0
        if not math.isfinite(duration) or not 0 <= duration <= MAX_DURATION:
            duration = 0.0
        for s in probe.get("streams") or []:
            if not isinstance(s, dict):
                continue
            tags = s.get("tags") if isinstance(s.get("tags"), dict) else {}
            disp = s.get("disposition") if isinstance(s.get("disposition"), dict) else {}
            kind = s.get("codec_type")
            codec = str(s.get("codec_name") or "")
            profile = str(s.get("profile") or "")
            title = str(tags.get("title") or "")
            common = dict(lang=str(tags.get("language") or ""), title=title, codec=codec,
                          channels=_int(s.get("channels"), MAX_CHANNELS), profile=profile, default=disp.get("default") == 1)
            if kind == "video":
                if not video and not disp.get("attached_pic"):
                    video = f"{codec.upper()} {profile} {_int(s.get('width'), MAX_SIDE)}×{_int(s.get('height'), MAX_SIDE)}".strip()
                    hdr = _hdr(str(s.get("color_transfer") or ""), s.get("side_data_list") or [])
                    if hdr:
                        video += " " + hdr
            elif kind == "audio":
                audio.append(_track(len(audio), **common, voice=track_voice(title), kbps=_kbps(s.get("bit_rate"), tags)))
            elif kind == "subtitle":
                forced = disp.get("forced") == 1 or bool(_forced.search(title))
                subs.append(_track(len(subs), **common, forced=forced))
    for f in files:
        p = str(f.get("path") or "")
        ext = posixpath.splitext(p)[1].lower()
        if ext in _sub_ext:
            name = _base(p)
            subs.append(_track(_int(f.get("id"), MAX_FILE_ID), title=name, file=True, lang=_guess_lang(p), codec=ext[1:],
                               forced=bool(_forced.search(name))))
    return duration, video, audio, subs


# ---- a Blu-ray's languages ----


def clpi_langs(b: bytes) -> dict[int, str]:
    """A .clpi's stream languages by PID (empty: not a clip information file)."""
    if len(b) < 24 or b[:4] != b"HDMV":
        return {}
    pi = struct.unpack(">I", b[12:16])[0]  # ProgramInfo's start
    if pi <= 0 or pi + 6 > len(b):
        return {}
    out: dict[int, str] = {}
    p = pi + 4 + 1  # its length, a reserved byte
    seqs = b[p]
    p += 1
    for _ in range(seqs):
        if p + 8 > len(b):
            break
        p += 4 + 2  # the sequence's first source packet, its program map PID
        streams = b[p]
        p += 2  # the number of streams, the number of groups
        for _ in range(streams):
            if p + 3 > len(b):
                return out
            pid = struct.unpack(">H", b[p : p + 2])[0]
            n = b[p + 2]  # StreamCodingInfo's length
            ci = b[min(p + 3, len(b)) : min(p + 3 + n, len(b))]
            p += 3 + n
            if not ci:
                continue
            t = ci[0]
            lang = b""
            if t in (0x03, 0x04, 0xA1, 0xA2) or 0x80 <= t <= 0x86:  # audio: format and rate, then the language
                lang = ci[2:5] if len(ci) >= 5 else b""
            elif t in (0x90, 0x91):  # presentation and interactive graphics
                lang = ci[1:4] if len(ci) >= 4 else b""
            elif t == 0x92:  # text subtitles: their character code first
                lang = ci[2:5] if len(ci) >= 5 else b""
            low = lang.decode("latin-1").lower()
            if len(low) == 3 and all("a" <= c <= "z" for c in low):
                out[pid] = low
    return out


def with_langs(probe: Any, langs: dict[int, str]) -> Any:
    """ffprobe's answer with the languages of the streams it names none of, by their PID."""
    if not langs or not isinstance(probe, dict):
        return probe
    for s in probe.get("streams") or []:
        if not isinstance(s, dict) or not isinstance(s.get("id"), str):
            continue
        try:
            pid = int(s["id"].lower().removeprefix("0x"), 16)
        except ValueError:
            continue
        if pid not in langs:
            continue
        tags = s.get("tags") if isinstance(s.get("tags"), dict) else {}
        if tags.get("language") and tags.get("language") != "und":
            continue
        tags["language"] = langs[pid]
        s["tags"] = tags
    return probe


# ---- the whole ----


def ref_id(ref: str) -> str:
    """A release's ref as published (sha1, hex)."""
    return hashlib.sha1(ref.encode()).hexdigest()


def read(body: Any) -> tuple[dict, str] | None:
    """A release's tracks another server read: the Probe to publish and its ref's sha1 ("" none); None: not fit (no
    hash, no tracks)."""
    if isinstance(body, (str, bytes)):
        if len(body) > 4 << 20:
            return None
        try:
            body = json.loads(body)
        except ValueError:
            return None
    if not isinstance(body, dict) or not body.get("probe"):
        return None
    h = str(body.get("hash") or "").lower()
    files = body.get("files") or []
    if not _hash_re.match(h) or not isinstance(files, list) or len(files) > 20000:
        return None
    files = [f for f in files if isinstance(f, dict)]
    probe = body["probe"]
    if isinstance(probe, str):
        try:
            probe = json.loads(probe)
        except ValueError:
            return None
    clpi = b""
    if isinstance(body.get("clpi"), str):
        try:
            clpi = base64.b64decode(body["clpi"])  # Go's []byte comes as base64
        except ValueError:
            clpi = b""
    if 0 < len(clpi) < 1 << 20:
        probe = with_langs(probe, clpi_langs(clpi))
    duration, video, audio, subs = tracks_from(probe, files)
    if not audio and not video:
        return None
    videos, seasons, episodes, count = contents(files)
    if max(seasons) > MAX_NUMBER:
        seasons = [0, 0]
    if max(episodes) > MAX_NUMBER:
        episodes, count = [0, 0], 0
    p: dict[str, Any] = {"hash": h}
    if body.get("file"):
        p["file"] = str(body["file"])
    if clpi:
        p["clpi"] = True
    if duration:
        p["duration"] = duration
    if video:
        p["video"] = video
    p.update(audio=audio, subs=subs, at=int(time.time()))
    if videos:
        p["videos"] = videos
    if seasons != [0, 0]:
        p["seasons"] = seasons
    if episodes != [0, 0]:
        p["episodes"] = episodes
    if count:
        p["ep_count"] = count
    ref = str(body.get("ref") or "")
    return p, (ref_id(ref) if ref and len(ref) < 2048 else "")
