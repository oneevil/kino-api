"""IntroDB's dump into kg.introdb_segments' rows (kinogo/introdb.py)."""

import gzip
import unittest

from kinogo.introdb import rows


def gz(text: str) -> bytes:
    return gzip.compress(text.encode("utf-8"))


SEGMENTS = gz(
    "imdb_id,is_movie,season,episode,segment,start_ms,end_ms,confidence,submission_count,updated_at\n"
    "tt0020821,t,0,0,outro,4341718,4348576,1.000,1,2026-09-24T12:12:20Z\n"
    "tt0903747,f,1,2,intro,1000,61000,0.900,3,2026-10-01T00:00:00Z\n"
    "tt0903747,f,1,2,recap,0,,,,\n"
    "tt0903747,f,1,2,teaser,0,5000,,,\n"   # an unknown part: left out
    "bad,f,1,2,intro,0,5000,,,\n"          # not an IMDb id
    "tt0903747,f,x,2,intro,0,5000,,,\n"    # no season
)
SEGMENTLESS = gz(
    "imdb_id,is_movie,season,episode,segment,updated_at\n"
    "tt0903747,f,1,3,recap,2026-04-23T18:28:53Z\n"
    "tt0903747,f,1,2,intro,2026-04-23T18:28:53Z\n"  # the marked one wins over an absence
)


class Rows(unittest.TestCase):
    def test_rows(self):
        got = {r[:4]: r for r in rows(SEGMENTS, SEGMENTLESS)}
        self.assertEqual(set(got), {
            ("tt0020821", 0, 0, "outro"),
            ("tt0903747", 1, 2, "intro"),
            ("tt0903747", 1, 2, "recap"),
            ("tt0903747", 1, 3, "recap"),
        })
        film = got[("tt0020821", 0, 0, "outro")]
        self.assertEqual(film[4:8], (4341718, 4348576, 1.0, 1))
        self.assertEqual(got[("tt0903747", 1, 2, "intro")][4], 1000)
        recap = got[("tt0903747", 1, 2, "recap")]
        self.assertEqual(recap[4:8], (0, None, None, None))
        absent = got[("tt0903747", 1, 3, "recap")]
        self.assertIsNone(absent[4])
        self.assertIsNotNone(absent[8])

    def test_no_segmentless(self):
        self.assertEqual(len(rows(SEGMENTS, None)), 3)


if __name__ == "__main__":
    unittest.main()
