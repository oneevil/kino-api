from __future__ import annotations

import base64
import json
import unittest

from kinogo.probes import clpi_langs, contents, read, ref_id, track_voice, tracks_from, with_langs


def test_clpi() -> bytes:
    """A clip's information as a disc lays it out: ProgramInfo at 40, a video, an audio and a PG subtitle stream."""
    b = bytearray(40)
    b[:8] = b"HDMV0200"
    b[15] = 40
    pi = bytes([0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0x01, 0x00, 3, 0])
    pi += bytes([0x10, 0x11, 5, 0x24, 0x61, 0, 0, 0])  # video: no language
    pi += bytes([0x11, 0x00, 5, 0x83, 0x61]) + b"rus"  # audio (TrueHD): rus
    pi += bytes([0x12, 0x00, 5, 0x90]) + b"eng" + bytes([0])  # PG subtitles: eng
    return bytes(b) + pi


class Probes(unittest.TestCase):
    def test_contents(self) -> None:
        files = [{"id": i, "path": f"MobLand.S01/MobLand.S01E{i:02d}.2160p.mkv", "length": 9 << 30} for i in range(1, 11)]
        files.append({"id": 11, "path": "MobLand.S01/Subs/rus.srt", "length": 1 << 10})
        self.assertEqual(contents(files), (10, [1, 1], [1, 10], 10))

    def test_read(self) -> None:
        h = "AB" * 20
        body = {
            "hash": h, "ref": "rutracker|/t/1", "file": "a.mkv",
            "probe": {"streams": [
                {"index": 0, "codec_type": "video", "codec_name": "hevc", "width": 3840, "height": 2160,
                 "color_transfer": "smpte2084"},
                {"index": 1, "codec_type": "audio", "codec_name": "eac3", "channels": 6,
                 "tags": {"language": "rus", "title": "Дубляж", "BPS": "640000"}},
                {"index": 2, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"title": "Forced"}},
            ]},
            "files": [{"id": 1, "path": "a.mkv", "length": 1}, {"id": 2, "path": "Subs/eng.srt", "length": 1}],
        }
        p, ref = read(json.dumps(body))
        self.assertEqual(ref, ref_id("rutracker|/t/1"))
        self.assertEqual(p["hash"], h.lower())
        self.assertEqual(p["video"], "HEVC  3840×2160 HDR10")
        (a,) = p["audio"]
        self.assertEqual((a["lang"], a["voice"], a["kbps"], a["channels"]), ("rus", "Дубляж", 640, 6))
        self.assertTrue(p["subs"][0]["forced"])
        self.assertEqual(p["subs"][1], {"n": 2, "title": "eng.srt", "file": True, "lang": "eng", "codec": "srt"})
        self.assertEqual(p["videos"], 1)
        for bad in ({"hash": "x", "probe": {"streams": []}}, {"hash": h, "probe": {"streams": []}}, {"hash": h}):
            self.assertIsNone(read(json.dumps(bad)))

    def test_clpi(self) -> None:
        langs = clpi_langs(test_clpi())
        self.assertEqual(langs, {0x1100: "rus", 0x1200: "eng"})
        self.assertEqual(clpi_langs(b"not a clip"), {})
        self.assertEqual(clpi_langs(test_clpi()[:30]), {})
        self.assertEqual(clpi_langs(test_clpi()[:70]).get(0x1100), "rus")
        probe = {"streams": [
            {"codec_type": "video", "id": "0x1011"},
            {"codec_type": "audio", "id": "0x1100", "codec_name": "truehd"},
            {"codec_type": "subtitle", "id": "0x1200", "tags": {"language": "und"}},
            {"codec_type": "audio", "id": "0x1101", "tags": {"language": "ukr"}},
        ]}
        got = with_langs(probe, {0x1100: "rus", 0x1200: "eng", 0x1101: "rus"})
        _, _, audio, subs = tracks_from(got, [])
        self.assertEqual([a["lang"] for a in audio], ["rus", "ukr"])
        self.assertEqual(subs[0]["lang"], "eng")
        # through read: the clip information as Go's []byte (base64)
        body = {"hash": "cd" * 20, "probe": {"streams": [{"codec_type": "audio", "id": "0x1100"}]},
                "clpi": base64.b64encode(test_clpi()).decode()}
        p, _ = read(body)
        self.assertTrue(p["clpi"])
        self.assertEqual(p["audio"][0]["lang"], "rus")

    def test_voice(self) -> None:
        self.assertEqual(track_voice("Jaskier [многоголосый закадровый, 640 kbps]"), "Jaskier")
        self.assertEqual(track_voice("Дублированный"), "Дубляж")
        self.assertEqual(track_voice("Original"), "")


if __name__ == "__main__":
    unittest.main()
