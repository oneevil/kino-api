import { isMap, isScalar, type Document } from "yaml";
import { query } from "@/lib/db";
import { GROUPS, PROVIDERS, TRACKER_ACCOUNT, TRACKERS, WORKERS } from "@/lib/panel/catalog";
import { isRealValue, loadDocument, mask, rawValue, resolveValue, sectionFields, type FieldView } from "@/lib/panel/config-file";

function bool(value: unknown, fallback: boolean): boolean {
  if (typeof value === "boolean") return value;
  if (value === null || value === undefined || value === "") return fallback;
  return /^(true|1|yes|on)$/i.test(String(value));
}

/** A provider's key in effect: kino.yml's field (with ${VAR} filled), or the environment when the file has none. */
function providerKey(doc: Document, name: string): string | null {
  const info = PROVIDERS[name];
  if (!info?.key) return null;
  const fields = [info.key, ...(name === "kinopoisk" ? ["api_keys"] : [])];
  for (const field of fields) {
    if (doc.hasIn(["providers", name, field])) {
      const v = resolveValue(rawValue(doc, ["providers", name, field]));
      if (isRealValue(v)) return String(v);
    }
  }
  const envNames = [info.env, ...(name === "kinopoisk" ? ["KP_API_KEYS"] : [])].filter((n): n is string => Boolean(n));
  for (const env of envNames) if (isRealValue(process.env[env] ?? "")) return String(process.env[env]);
  return null;
}

/** Whether a provider is on and has the key the worker gate needs (scripts/kino_config.py). */
export function providerReady(doc: Document, name: string): { ready: boolean; reason: string } {
  const info = PROVIDERS[name];
  if (!bool(resolveValue(rawValue(doc, ["providers", name, "enabled"])), true)) {
    return { ready: false, reason: "выключен" };
  }
  if (!info?.key || !info.required) return { ready: true, reason: "" };
  return providerKey(doc, name) ? { ready: true, reason: "" } : { ready: false, reason: "нет ключа" };
}

export async function overview() {
  const [stats, size, ours, runs, usage, sync, latest, submitted] = await Promise.all([
    query(`SELECT movies, shows, seasons, episodes, people, markers, updated_at FROM catalog_stats LIMIT 1`),
    query<{ size: string }>(`SELECT pg_database_size(current_database())::text AS size`),
    query<{ name: string; rows: string }>(
      // reltuples is the planner's estimate, stale between analyzes; the inbox is tiny and drains to 0: count it
      `SELECT relname AS name,
              CASE WHEN relname = 'probe_inbox' THEN (SELECT count(*) FROM probe_inbox)
                   ELSE GREATEST(reltuples, 0)::bigint END::text AS rows FROM pg_class
        WHERE relkind = 'r' AND relnamespace = 'public'::regnamespace
          AND relname IN ('releases', 'probes', 'probe_tracks', 'probe_refs', 'probe_inbox')`,
    ),
    query(
      `SELECT job_name, run_date::text AS run_date, status, started_at, finished_at, left(error_message, 300) AS error
         FROM scheduled_job_runs ORDER BY started_at DESC LIMIT 15`,
    ),
    query(
      // day as text: a date column comes back as midnight in the server's zone, a day early once made UTC JSON
      `SELECT provider, day::text AS day, requests, background_requests, remaining, request_limit, updated_at
         FROM provider_usage WHERE day >= (NOW() AT TIME ZONE 'UTC')::date - 1 ORDER BY day DESC, provider`,
    ),
    query(`SELECT max(export_seq)::text AS seq, max(applied_at) AS at, count(*)::text AS files FROM catalog_sync_applied`),
    query(`SELECT max(updated_at) AS titles_updated_at FROM titles`),
    // releases the KinoGo servers' live searches added in a day (kg.rel_submit_log: none before it is migrated)
    query<{ n: string }>(`SELECT coalesce(sum(added), 0)::text AS n FROM kg.rel_submit_log WHERE at > now() - interval '1 day'`)
      .catch(() => ({ rows: [{ n: "0" }] })),
  ]);
  return {
    catalog: stats.rows[0] ?? null,
    database_bytes: Number(size.rows[0]?.size ?? 0),
    ours: {
      ...Object.fromEntries(ours.rows.map((r) => [r.name, Number(r.rows)])),
      kinogo_releases: Number(submitted.rows[0]?.n ?? 0),
    },
    runs: runs.rows,
    usage: usage.rows,
    sync: sync.rows[0] ?? null,
    titles_updated_at: latest.rows[0]?.titles_updated_at ?? null,
  };
}

export async function workers() {
  const { doc } = loadDocument();
  const section = doc.getIn(["workers"], true);
  const names: string[] = [];
  if (isMap(section)) {
    for (const item of section.items) {
      const key = isScalar(item.key) ? String(item.key.value) : String(item.key);
      if (key !== "defaults") names.push(key);
    }
  }
  for (const name of Object.keys(WORKERS)) if (!names.includes(name)) names.push(name);
  const ready = Object.fromEntries(Object.keys(PROVIDERS).map((p) => [p, providerReady(doc, p)]));
  const items = names.map((name) => {
    const info = WORKERS[name];
    const enabled = bool(rawValue(doc, ["workers", name, "enabled"]), false);
    const missing = (info?.requires ?? []).filter((p) => !ready[p]?.ready).map((p) => `${PROVIDERS[p]?.title ?? p}: ${ready[p]?.reason}`);
    const fields = sectionFields(doc, ["workers", name]).filter((f) => f.path.length === 3);
    return {
      name,
      title: info?.title ?? name,
      group: info ? GROUPS[info.group] : GROUPS.other,
      requires: (info?.requires ?? []).map((p) => PROVIDERS[p]?.title ?? p),
      enabled,
      runs: enabled && missing.length === 0,
      missing,
      schedule: rawValue(doc, ["workers", name, "schedule"]),
      every: rawValue(doc, ["workers", name, "every"]),
      in_file: isMap(doc.getIn(["workers", name], true)),
      fields,
    };
  });
  return { items, defaults: sectionFields(doc, ["workers", "defaults"]) };
}

/** The provider's key as a field even when kino.yml has none (it then comes from .env): so it can be set here. */
function withKeyField(doc: Document, name: string, fields: FieldView[]): FieldView[] {
  const info = PROVIDERS[name];
  if (!info?.key || fields.some((f) => f.path[2] === info.key)) return fields;
  const value = providerKey(doc, name);
  return [
    {
      path: ["providers", name, info.key],
      key: `providers.${name}.${info.key}`,
      raw: null,
      value: value ? mask(value) : "",
      type: "string",
      secret: true,
      set: Boolean(value),
      env: info.env ? [info.env] : [],
      editable: true,
    },
    ...fields,
  ];
}

export function providers() {
  const { doc } = loadDocument();
  const section = doc.getIn(["providers"], true);
  const names: string[] = [];
  if (isMap(section)) {
    for (const item of section.items) names.push(isScalar(item.key) ? String(item.key.value) : String(item.key));
  }
  return {
    items: names.map((name) => ({
      name,
      title: PROVIDERS[name]?.title ?? name,
      hint: PROVIDERS[name]?.hint ?? "",
      key: PROVIDERS[name]?.key ?? null,
      ...providerReady(doc, name),
      fields: withKeyField(doc, name, sectionFields(doc, ["providers", name])),
    })),
  };
}

export async function sync() {
  const { doc } = loadDocument();
  const [applied, state] = await Promise.all([
    query(
      `SELECT file_name, export_seq::text AS seq, source_created_at, applied_at FROM catalog_sync_applied
        ORDER BY applied_at DESC LIMIT 20`,
    ),
    query(`SELECT * FROM catalog_sync_state LIMIT 5`).catch(() => ({ rows: [] })),
  ]);
  return {
    catalog_sync: sectionFields(doc, ["sources", "catalog_sync"]),
    // the import card: catalog-sync-import on or off, and its settings
    import_worker: sectionFields(doc, ["workers", "catalog-sync-import"]).filter((f) => f.path[2] !== "enabled"),
    export_worker: sectionFields(doc, ["workers", "catalog-sync-export"]),
    import_enabled: bool(rawValue(doc, ["workers", "catalog-sync-import", "enabled"]), false),
    base: {
      source_id: process.env.CATALOG_SYNC_BASE_SOURCE_ID ?? "",
      seq: process.env.CATALOG_SYNC_BASE_SEQ ?? "",
      date: process.env.CATALOG_SYNC_BASE_DATE ?? "",
    },
    applied: applied.rows,
    state: state.rows,
  };
}

export function settings(): { groups: { title: string; fields: FieldView[] }[] } {
  const { doc } = loadDocument();
  return {
    groups: [
      { title: "Общее", fields: sectionFields(doc, ["timezone"]) },
      { title: "API и сайт", fields: sectionFields(doc, ["app"]) },
      { title: "Telegram и админы", fields: sectionFields(doc, ["telegram"]) },
      { title: "Обслуживание и резервные копии", fields: sectionFields(doc, ["maintenance"]) },
      { title: "Публичный дамп", fields: sectionFields(doc, ["public_dump"]) },
      { title: "База данных (только в файле)", fields: sectionFields(doc, ["database"]) },
    ],
  };
}

/** The journal: the panel's own changes and our workers' events (kg_events: the trackers' walk), newest first. */
export async function auditLog() {
  const { doc } = loadDocument();
  const ids = [...trackerIds(doc)];
  const result = await query(
    `(SELECT at, 'panel' AS source, actor AS target, action AS kind,
             jsonb_build_object('target', target, 'before', before, 'after', after) AS data
        FROM kg_panel_audit ORDER BY at DESC LIMIT 400)
     UNION ALL
     (SELECT at, source, target, kind, data FROM kg_events ORDER BY at DESC LIMIT 400)
     ORDER BY at DESC LIMIT 400`,
  );
  const names: Record<string, string> = Object.fromEntries(ids.map((id) => [id, TRACKERS[id]?.name ?? id]));
  names.dump = "Выгрузка IntroDB";
  return { items: result.rows, names };
}

/** The new releases' page: the trackers turned on and how many releases each got in the last hour and day. */
export async function releasesCounts() {
  const { doc } = loadDocument();
  const ids = [...trackerIds(doc)];
  const on = (id: string) =>
    isMap(doc.getIn(["trackers", "sites", id], true)) && bool(rawValue(doc, ["trackers", "sites", id, "enabled"]), true);
  const now = Math.floor(Date.now() / 1000);
  const [fresh, kinogo] = await Promise.all([newReleases(ids, now), kinogoReleases(now)]);
  const names = Object.fromEntries(ids.map((id) => [id, TRACKERS[id]?.name ?? id]));
  return {
    now,
    trackers: ids.filter(on).map((id) => ({
      id, name: names[id], hour: fresh.counts[id]?.hour ?? 0, day: fresh.counts[id]?.day ?? 0,
      kg_hour: kinogo[id]?.hour ?? 0, kg_day: kinogo[id]?.day ?? 0,
    })),
  };
}

/** The trackers: those with a driver and those named in kino.yml, in the order of their names (the panel's lists). */
function trackerIds(doc: Document): Set<string> {
  const ids = new Set(Object.keys(TRACKERS));
  const sites = doc.getIn(["trackers", "sites"], true);
  if (isMap(sites)) for (const item of sites.items) ids.add(isScalar(item.key) ? String(item.key.value) : String(item.key));
  const name = (id: string) => TRACKERS[id]?.name ?? id;
  return new Set([...ids].sort((a, b) => name(a).localeCompare(name(b), "ru", { sensitivity: "base" })));
}

// releases a tracker
// the trackers whose driver has hash_of or hash_page (kinogo/trackers/*.py): the walk's hash step runs for them
const HASHABLE = new Set(["rutracker", "noname-club", "bitru", "megapeer", "selezen", "tapochek", "ultradox"]);

async function countReleases(): Promise<Record<string, number>> {
  // kg.rel_counts: kept by the releases' triggers, exact and at once (a count(*) of millions of rows is neither)
  const result = await query(`SELECT tracker, n FROM kg.rel_counts`);
  return Object.fromEntries(result.rows.map((r) => [String(r.tracker), Number(r.n)]));
}

/** The trackers' walk: each tracker's settings, its walk's position, its last steps and health (kg_kv, kinogo/crawl.py). */
/** A tracker that wants an account: its account's fields even when kino.yml has none yet, so they can be set here. */
function withAccountFields(id: string, fields: FieldView[]): FieldView[] {
  if ((TRACKERS[id]?.type ?? "public") === "public") return fields;
  const have = new Set(fields.map((f) => String(f.path[3])));
  const missing: FieldView[] = TRACKER_ACCOUNT.filter((k) => !have.has(k)).map((k) => ({
    path: ["trackers", "sites", id, k],
    key: `trackers.sites.${id}.${k}`,
    raw: null,
    value: "",
    type: "string",
    secret: k === "password" || k === "cookie",
    set: false,
    env: [],
    editable: true,
  }));
  return [...fields, ...missing];
}

/** The releases new to the table: each tracker's count for the last hour and day, and its newest (releases_new). */
async function newReleases(ids: string[], now: number) {
  const counts = await query<{ id: string; hour: string; day: string }>(
    `SELECT t.id,
            (SELECT count(*) FROM releases r WHERE r.tracker = t.id AND r.first_seen > $2)::text AS hour,
            (SELECT count(*) FROM releases r WHERE r.tracker = t.id AND r.first_seen > $3)::text AS day
       FROM unnest($1::text[]) AS t(id)`,
    [ids, now - 3600, now - 86400],
  );
  return {
    counts: Object.fromEntries(counts.rows.map((r) => [r.id, { hour: Number(r.hour), day: Number(r.day) }])),
  };
}

// the releases a KinoGo server's live search brought: kg.submit_releases writes this into extra, and the partial
// index releases_kinogo holds exactly these rows
const KINOGO_EXTRA = `%"via": "kinogo"%`;

/** The live search's new releases a tracker, for an hour and a day (through releases_kinogo: a handful of rows). */
async function kinogoReleases(now: number): Promise<Record<string, { hour: number; day: number }>> {
  const result = await query<{ tracker: string; hour: string; day: string }>(
    `SELECT tracker, count(*) FILTER (WHERE first_seen > $2)::text AS hour, count(*)::text AS day
       FROM releases WHERE extra LIKE '${KINOGO_EXTRA}' AND first_seen > $1 GROUP BY tracker`,
    [now - 86400, now - 3600],
  ).catch(() => ({ rows: [] as { tracker: string; hour: string; day: string }[] }));
  return Object.fromEntries(result.rows.map((r) => [r.tracker, { hour: Number(r.hour), day: Number(r.day) }]));
}

const RELEASES_PAGE = 50;
const RELEASES_MAX_PAGE = 200;

/** The releases new to the table, newest first, a page of RELEASES_PAGE: one tracker's (?tracker=) or all of them
 *  merged (each tracker's newest through its (tracker, first_seen) index, never a sort of the whole table). */
export async function releasesPage(params: URLSearchParams) {
  const { doc } = loadDocument();
  const tracker = params.get("tracker") ?? "";
  // src: "" all, "walk" the trackers' walk only, "kinogo" only what KinoGo servers' live search brought
  const src = params.get("src") ?? "";
  const ids = [...trackerIds(doc)].filter((id) => !tracker || id === tracker);
  const page = Math.min(RELEASES_MAX_PAGE, Math.max(1, Math.trunc(Number(params.get("page"))) || 1));
  const offset = (page - 1) * RELEASES_PAGE;
  if (!ids.length) return { page, size: RELEASES_PAGE, more: false, rows: [] };
  type Row = { tracker: string; ref: string; title: string; details: string; size: string; seeders: number; date: string; first_seen: string; kinogo: boolean };
  const cols = `tracker, ref, title, details, size, seeders, date, first_seen, extra LIKE '${KINOGO_EXTRA}' AS kinogo`;
  const result = src === "kinogo"
    // the few the live search brought, through their partial index
    ? await query<Row>(
      `SELECT ${cols} FROM releases WHERE extra LIKE '${KINOGO_EXTRA}' AND tracker = ANY($1::text[])
        ORDER BY first_seen DESC, tracker, ref OFFSET $2 LIMIT $3`,
      [ids, offset, RELEASES_PAGE + 1])
    // each tracker's newest through its (tracker, first_seen) index, merged
    : await query<Row>(
      `SELECT r.* FROM unnest($1::text[]) AS t(id)
         CROSS JOIN LATERAL (SELECT ${cols} FROM releases
                              WHERE tracker = t.id ${src === "walk" ? `AND extra NOT LIKE '${KINOGO_EXTRA}'` : ""}
                              ORDER BY first_seen DESC LIMIT $2) r
        ORDER BY r.first_seen DESC, r.tracker, r.ref
        OFFSET $3 LIMIT $4`,
      [ids, offset + RELEASES_PAGE + 1, offset, RELEASES_PAGE + 1]);
  const rows = result.rows.slice(0, RELEASES_PAGE).map((r) => ({
    ...r, size: Number(r.size), date: Number(r.date), first_seen: Number(r.first_seen),
  }));
  return { page, size: RELEASES_PAGE, more: result.rows.length > RELEASES_PAGE && page < RELEASES_MAX_PAGE, rows };
}

export async function trackers() {
  const { doc } = loadDocument();
  const ids = trackerIds(doc);
  const now = Math.floor(Date.now() / 1000);
  const [counts, state, fresh, seeds, tracks, submitted, unhashed] = await Promise.all([
    countReleases(),
    query(`SELECT key, value, updated_at FROM kg_kv
      WHERE key LIKE 'crawl/%' OR key LIKE 'catchup/%' OR key LIKE 'trackers/health/%' OR key LIKE 'trackers/step/%'`),
    newReleases([...ids], now),
    seedsByServer(),
    tracksByServer(),
    // the table is new: an instance not migrated yet shows none
    releasesByServer().catch(() => []),
    // releases with no info hash a tracker (through releases_unhashed: the hash step's queue)
    query(`SELECT tracker, count(*)::bigint AS n FROM releases WHERE infohash = '' GROUP BY tracker`)
      .then((r) => Object.fromEntries(r.rows.map((x) => [String(x.tracker), Number(x.n)])))
      .catch(() => ({} as Record<string, number>)),
  ]);
  const kv = new Map<string, unknown>(state.rows.map((r) => [String(r.key), r.value]));
  const items = [...ids].map((id) => {
    const inConfig = isMap(doc.getIn(["trackers", "sites", id], true));
    return {
      id,
      name: TRACKERS[id]?.name ?? id,
      type: TRACKERS[id]?.type ?? "public",
      known: id in TRACKERS,
      in_config: inConfig,
      enabled: inConfig && bool(rawValue(doc, ["trackers", "sites", id, "enabled"]), true),
      releases: counts[id] ?? 0,
      new_hour: fresh.counts[id]?.hour ?? 0,
      new_day: fresh.counts[id]?.day ?? 0,
      walk: kv.get(`crawl/${id}`) ?? null,
      catchup: kv.get(`catchup/${id}`) ?? null,
      health: kv.get(`trackers/health/${id}`) ?? null,
      fresh: kv.get(`trackers/step/fresh/${id}`) ?? null,
      step: kv.get(`trackers/step/walk/${id}`) ?? null,
      hash: kv.get(`trackers/step/hash/${id}`) ?? null,
      no_hash: unhashed[id] ?? 0,
      // the drivers that can give a release's info hash (kinogo/trackers: hash_of)
      hashable: HASHABLE.has(id),
      fields: withAccountFields(id, sectionFields(doc, ["trackers", "sites", id])),
    };
  });
  return {
    now,
    worker: {
      enabled: bool(rawValue(doc, ["workers", "trackers-crawl", "enabled"]), false),
    },
    items,
    seeds,
    submitted,
    tracks,
    common: sectionFields(doc, ["trackers"]).filter((f) => f.path[1] !== "sites"),
  };
}

/** The tracks KinoGo servers handed in (kg.probe_log, a week kept), per server key: sent, read and published,
 *  new torrents among them (no tracks in the tables before); the last day and the week. Key 0 is the master key. */
async function tracksByServer() {
  const result = await query<{
    key_id: string | null; name: string | null; revoked: boolean | null; week: string; week_ok: string; week_fresh: string;
    day: string; day_ok: string; day_fresh: string; last: string;
  }>(
    `SELECT l.user_id::text AS key_id, k.name, k.revoked_at IS NOT NULL AS revoked,
            count(*)::text AS week, count(*) FILTER (WHERE l.ok)::text AS week_ok, count(*) FILTER (WHERE l.fresh)::text AS week_fresh,
            count(*) FILTER (WHERE l.at > now() - interval '1 day')::text AS day,
            count(*) FILTER (WHERE l.ok AND l.at > now() - interval '1 day')::text AS day_ok,
            count(*) FILTER (WHERE l.fresh AND l.at > now() - interval '1 day')::text AS day_fresh,
            extract(epoch FROM max(l.at))::bigint::text AS last
       FROM kg.probe_log l LEFT JOIN user_api_keys k ON k.id = l.user_id
      WHERE l.at > now() - interval '7 days'
      GROUP BY l.user_id, k.name, k.revoked_at
      ORDER BY max(l.at) DESC`,
  );
  return result.rows.map((r) => ({
    key_id: r.key_id === null ? null : Number(r.key_id),
    name: r.key_id === null ? "Без ключа" : r.key_id === "0" ? "Мастер-ключ" : r.name ?? `ключ ${r.key_id}`,
    revoked: Boolean(r.revoked),
    week: Number(r.week),
    week_ok: Number(r.week_ok),
    week_fresh: Number(r.week_fresh),
    day: Number(r.day),
    day_ok: Number(r.day_ok),
    day_fresh: Number(r.day_fresh),
    last: Number(r.last),
  }));
}

/** KinoGo servers' live seeders (kg.seed_log keeps a day): per server key, its sends, rows and the releases they
 *  changed, overall and in the last hour. Key 0 is the master key. */
/** What the KinoGo servers sent in a day, a server a row: seeders (kg.seed_log: done — the rows updated) or the
 *  releases their live searches found (kg.rel_submit_log: added — the rows new to the table). */
async function seedsByServer() {
  return logByServer("seed_log", "done");
}

async function releasesByServer() {
  return logByServer("rel_submit_log", "added");
}

async function logByServer(table: "seed_log" | "rel_submit_log", done: "done" | "added") {
  const result = await query<{
    key_id: string; name: string | null; revoked: boolean | null; calls: string; sent: string; updated: string;
    hour_sent: string; hour_updated: string; last: string;
  }>(
    `SELECT l.user_id::text AS key_id, k.name, k.revoked_at IS NOT NULL AS revoked,
            count(*)::text AS calls, sum(l.n)::text AS sent, sum(l.${done})::text AS updated,
            coalesce(sum(l.n) FILTER (WHERE l.at > now() - interval '1 hour'), 0)::text AS hour_sent,
            coalesce(sum(l.${done}) FILTER (WHERE l.at > now() - interval '1 hour'), 0)::text AS hour_updated,
            extract(epoch FROM max(l.at))::bigint::text AS last
       FROM kg.${table} l LEFT JOIN user_api_keys k ON k.id = l.user_id
      WHERE l.at > now() - interval '1 day'
      GROUP BY l.user_id, k.name, k.revoked_at
      ORDER BY max(l.at) DESC`,
  );
  return result.rows.map((r) => ({
    key_id: Number(r.key_id),
    name: r.key_id === "0" ? "Мастер-ключ" : r.name ?? `ключ ${r.key_id}`,
    revoked: Boolean(r.revoked),
    calls: Number(r.calls),
    sent: Number(r.sent),
    updated: Number(r.updated),
    hour_sent: Number(r.hour_sent),
    hour_updated: Number(r.hour_updated),
    last: Number(r.last),
  }));
}
