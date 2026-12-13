-- TMDB cards found for hidden Kinopoisk-only rows (id = -kp_id).  The orphan
-- merge looks each such row up on TMDB (by IMDb id, else by title + year) and
-- remembers the result here; the merge then uses the pair directly instead of
-- an exact title match.  tmdb_id is NULL when nothing reliable was found; the
-- row is looked up again after a while.
CREATE TABLE IF NOT EXISTS kp_tmdb_links (
  kp_id integer PRIMARY KEY,
  media_type text NOT NULL CHECK (media_type IN ('movie', 'tv')),
  tmdb_id integer,
  how text NOT NULL DEFAULT '',
  checked_at timestamptz NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_kp_tmdb_links_checked_at
  ON kp_tmdb_links (checked_at) WHERE tmdb_id IS NULL;

COMMENT ON TABLE kp_tmdb_links IS
  'TMDB card found for a Kinopoisk-only title; used by the orphan merge.';
COMMENT ON COLUMN kp_tmdb_links.how IS
  'imdb, search, or why nothing was taken: none, many, other_kp, year.';
