import { query } from "./db";
import { emptySkipFlags, parseIntroDbAppPayload, type IntroDbAppPayload, type SkipProviderEntry } from "./skip-markers";

/**
 * IntroDB's open daily dump (kinogo/introdb.py lays it into kg.introdb_segments): the introdb_app provider answered
 * from it instead of IntroDB's API, which asks for its dump to be used, not its API walked. The rows become the
 * API's payload (intro, recap, outro, post_credits, no_*) and go through the same parser.
 * Data under the ODbL 1.0: «Contains data from IntroDB (introdb.app), available under the ODbL.»
 */

interface DumpRow {
  segment: string;
  start_ms: number | null;
  end_ms: number | null;
  confidence: number | null;
  submission_count: number | null;
  updated_at: Date | null;
}

const LOADED_TTL_MS = 10 * 60 * 1000;
let loaded: { value: boolean; at: number } | null = null;

/** Whether a dump is laid (kg_kv introdb/dump), looked at once in 10 minutes. */
export async function introDbDumpLoaded(): Promise<boolean> {
  if (loaded && Date.now() - loaded.at < LOADED_TTL_MS) return loaded.value;
  let value = false;
  try {
    const result = await query<{ ok: boolean }>(
      `SELECT EXISTS (SELECT 1 FROM kg_kv WHERE key = 'introdb/dump') AND EXISTS (SELECT 1 FROM kg.introdb_segments) AS ok`,
    );
    value = result.rows[0]?.ok === true;
  } catch {
    value = false; // no table yet: the live API as before
  }
  loaded = { value, at: Date.now() };
  return value;
}

/** A film's (season and episode undefined) or an episode's IntroDB markers from the dump; null when it has none. */
export async function readIntroDbDump(
  imdbId: string,
  season: number | undefined,
  episode: number | undefined,
  durationMs?: number | null,
): Promise<SkipProviderEntry | null> {
  const result = await query<DumpRow>(
    `SELECT segment, start_ms, end_ms, confidence, submission_count, updated_at
       FROM kg.introdb_segments WHERE imdb_id = $1 AND season = $2 AND episode = $3`,
    [imdbId, season ?? 0, episode ?? 0],
  );
  if (result.rows.length === 0) return null;

  const payload: IntroDbAppPayload = {};
  for (const row of result.rows) {
    const absent = row.start_ms === null;
    const value = absent ? null : {
      start_ms: row.start_ms,
      end_ms: row.end_ms,
      confidence: row.confidence,
      submission_count: row.submission_count,
      updated_at: row.updated_at ? row.updated_at.toISOString() : null,
    };
    switch (row.segment) {
      case "intro": if (absent) payload.no_intro = true; else payload.intro = value; break;
      case "recap": if (absent) payload.no_recap = true; else payload.recap = value; break;
      case "outro": if (absent) payload.no_outro = true; else payload.outro = value; break;
      case "post-credits": if (!absent) payload.post_credits = value; break;
    }
  }

  const parsed = parseIntroDbAppPayload(payload, durationMs ?? null);
  return {
    status: parsed.status,
    markers: parsed.markers,
    updatedAt: new Date(),
    variants: parsed.variants,
    flags: parsed.flags ?? emptySkipFlags(),
    durationMs: durationMs ?? null,
    confidence: parsed.confidence ?? null,
    sourceUpdatedAt: parsed.sourceUpdatedAt ?? null,
    retryAfter: null,
  };
}
