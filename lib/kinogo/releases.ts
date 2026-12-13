/**
 * A title plainly no film (kinogo/trackers/tracker.py's _non_video): e-books, audio books, music. MP3 is often typed
 * in Cyrillic (МР3). Only a release of no section is judged by it, as the walk judges it.
 */
export const NON_VIDEO =
  /(?:^|[^\p{L}\p{N}_])(?:fb2|epub|pdf|djvu|mobi|azw3|[mм][pр]3|flac|ape|alac|m4b)(?:[^\p{L}\p{N}_]|$)|аудиокниг|дискографи|discography/iu;

/** A game or a program, whatever section it came in (_game): "(2024) PC", "/ 2024 / PC", "RePack от …", "[v 1.2 + DLCs]". */
export const GAME = /(?:\(\d{4}(?:-\d{4})?\)|\/\s*\d{4}\s*\/)\s*(?:\[[^\]]*\]\s*)?PC(?:[\s|/,]|$)|\b(?:RePack|Portable)\s+(?:от|by)\s|\[v\s?\d[^\]]*\+\s*DLC/i;

const noCat = (v: unknown) => v === undefined || v === null || v === "" || (Array.isArray(v) && v.length === 0);

/** A live search's releases (submit_releases' p_rows) without games, programs and, of no section, books and music. */
export function videoOnly(rows: unknown): unknown {
  if (!Array.isArray(rows)) return rows;
  return rows.filter((r) => {
    if (!r || typeof r !== "object") return true;
    const { cat, title } = r as { cat?: unknown; title?: unknown };
    if (typeof title !== "string") return true;
    return !GAME.test(title) && !(noCat(cat) && NON_VIDEO.test(title));
  });
}
