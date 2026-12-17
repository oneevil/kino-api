#!/usr/bin/env node
/**
 * Build and publish a public, movie-only PostgreSQL dump.
 *
 * The dump deliberately starts from an explicit table list.  It never copies
 * users, API keys, sessions, provider budgets, caches, metrics or catalog-sync
 * bookkeeping.  Table definitions, primary/foreign keys, indexes and data are
 * kept; trigger/function objects are removed from the archive because they are
 * internal bookkeeping and several of them write to technical outbox tables.
 * Only the recommendation refresh/guard functions and their triggers are kept.
 *
 * Run once:
 *   node scripts/public-dump.mjs --once
 * Run the scheduler:
 *   node scripts/public-dump.mjs --daemon
 */
import "./kino-config.mjs";
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { createReadStream, createWriteStream } from "node:fs";
import {
  chmod, copyFile, mkdir, readdir, rename, rm, stat, symlink, writeFile,
} from "node:fs/promises";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { createInterface } from "node:readline";
import { pipeline } from "node:stream/promises";
import { createGzip } from "node:zlib";
import pg from "pg";

const JOB_NAME = "public-dump";
const LOG = (event, fields = {}) => console.log(JSON.stringify({ event, ...fields }));

/**
 * Canonical catalog tables.  The same set is used by catalog-sync, so the
 * public dump and the production catalog describe the same movies, people,
 * seasons, episodes and aliases.
 */
export const DEFAULT_PUBLIC_TABLES = Object.freeze([
  "titles",
  "seasons",
  "episodes",
  "cast_crew",
  "movie_cast",
  "title_kp_rich",
  "item_title_aliases",
  "title_tmdb_links",
  "kp_collections",
  "kp_external_ids",
  "kp_season_cards",
  "kp_persons",
  "aniskip_segments",
  "skip_timestamps",
  "skip_timestamp_cuts",
  "skip_timestamp_providers",
  "anime_mappings",
  "anime_fillers",
  "xem_series",
  "xem_episode_mappings",
  "imdb_id_aliases",
]);

/**
 * The full public install needs the API schema, migration bookkeeping and the
 * recommendation feature table.  These tables contain no credentials:
 * api_migrations is a version list, catalog_stats is a small derived counter
 * table, and recommendation_features is derived catalog data used by the
 * recommendation query (without it a fresh restore returns empty suggestions).
 */
export const PUBLIC_DATA_EXTRA_TABLES = Object.freeze([
  "api_migrations",
  "catalog_stats",
  "recommendation_features",
]);

/**
 * Safe objects that keep recommendation_features current after restore and
 * catalog-sync imports.  Other triggers/functions write to technical outbox or
 * cache tables and must stay out of the public dump.
 */
export const PUBLIC_FUNCTION_NAMES = Object.freeze([
  "refresh_recommendation_features",
  "set_recommendation_updated_at",
]);

export const PUBLIC_TRIGGER_NAMES = Object.freeze([
  "trg_refresh_recommendation_features",
  "trg_set_recommendation_updated_at",
]);

export const PUBLIC_TOC_OBJECTS = Object.freeze({
  functions: PUBLIC_FUNCTION_NAMES,
  triggers: PUBLIC_TRIGGER_NAMES,
});

/** Tables that must never be selected through PUBLIC_DUMP_TABLES. */
export const FORBIDDEN_PUBLIC_TABLES = Object.freeze([
  "users",
  "user_api_keys",
  "user_sessions",
  "telegram_login_challenges",
  "auth_rate_limits",
  "api_key_rate_limits",
  "ip_rate_limits",
  "api_response_cache",
  "api_metrics_hourly",
  "provider_usage",
  "provider_usage_media",
  "provider_rate_limits",
  "provider_key_state",
  "provider_request_budget",
  "provider_token_buckets",
  "skipdb_segments",
  "skipdb_sync_state",
  "stg_imdb_akas",
  "stg_imdb_covered_seasons",
  "stg_imdb_episodes",
  "stg_imdb_ratings",
  "external_dump_state",
  "imdb_dataset_state",
  "enrichment_cache",
  "scheduled_job_runs",
  "catalog_sync_outbox",
  "catalog_sync_applied",
  "catalog_sync_state",
  "database_sync_changes",
  "recommendation_cache",
  "recommendation_person_cache",
  // trackers' sessions and accounts (kg_kv), the panel's and KinoGo's journals, the raw tracks queue, mail tokens
  "kg_kv",
  "kg_panel_audit",
  "kg_events",
  "probe_inbox",
  "email_action_tokens",
  "kg.seed_log",
  "kg.probe_log",
  "kg.rel_submit_log",
  "kg.hash_miss",
]);

/** TOC object types that are safe and necessary in a data dump. */
const ALLOWED_TOC_KINDS = [
  "MATERIALIZED VIEW DATA",
  "MATERIALIZED VIEW",
  "UNLOGGED TABLE DATA",
  "UNLOGGED TABLE",
  "TABLE DATA",
  "TABLE ATTACH",
  "TABLE",
  "VIEW",
  "SEQUENCE OWNED BY",
  "SEQUENCE SET",
  "SEQUENCE",
  "INDEX ATTACH",
  "INDEX",
  "FK CONSTRAINT",
  "CONSTRAINT",
  "DEFAULT",
  "STATISTICS",
  "TYPE",
  "DOMAIN",
  "TRIGGER",
  "FUNCTION",
];

const SENSITIVE_COLUMN_PATTERN =
  "(api[_.-]?key|token|secret|password|passwd|credential|authorization|session|salt)";

function boundedInteger(value, min, max) {
  const parsed = Number(value);
  if (!Number.isInteger(parsed)) throw new Error(`Expected an integer environment value, got ${value ?? "undefined"}`);
  return Math.min(max, Math.max(min, parsed));
}

function envFlag(value) {
  if (value == null || value === "") throw new Error("Required boolean environment value is not configured");
  return ["1", "true", "yes", "on"].includes(String(value).trim().toLowerCase());
}

function requirePath(value, name) {
  if (!value || !`${value}`.startsWith("/")) throw new Error(`${name} must be an absolute path`);
  if (!/^[A-Za-z0-9._/:-]+$/.test(value)) throw new Error(`${name} contains unsupported characters`);
  return value;
}

function requireName(value, name) {
  if (!value || !/^[A-Za-z0-9._-]+$/.test(value)) throw new Error(`${name} contains unsupported characters`);
  return value;
}

function sqlLiteral(value) {
  return `'${String(value).replaceAll("'", "''")}'`;
}

/** Parse PUBLIC_DUMP_TABLES and reject anything that can contain secrets. */
export function parsePublicTables(value) {
  const source = value && value.trim() ? value.split(",") : [...DEFAULT_PUBLIC_TABLES];
  const tables = [];
  for (const piece of source) {
    const table = piece.trim();
    if (!table) continue;
    if (!/^[a-z_][a-z0-9_]*$/.test(table)) {
      throw new Error(`invalid public dump table name: ${table}`);
    }
    if (FORBIDDEN_PUBLIC_TABLES.includes(table)) {
      throw new Error(`table ${table} is technical or sensitive and cannot be published`);
    }
    if (!tables.includes(table)) tables.push(table);
  }
  if (tables.length === 0) throw new Error("PUBLIC_DUMP_TABLES is empty");
  if (!tables.includes("titles")) {
    throw new Error("public dump must include titles");
  }
  return tables;
}

/**
 * Keep only table DDL/data, sequences, defaults, constraints and indexes.
 * Safe recommendation triggers/functions are opt-in through ``allowedObjects``;
 * other triggers/functions/policies/comments/ACLs are internal and dropped.
 */
export function filterToc(text, allowedObjects = {}) {
  const functions = new Set(allowedObjects.functions ?? []);
  const triggers = new Set(allowedObjects.triggers ?? []);
  const kept = [];
  for (const line of String(text).split(/\r?\n/)) {
    if (!line.trim()) continue;
    if (line.startsWith(";")) {
      kept.push(line);
      continue;
    }
    const match = line.match(/^\d+;\s+\d+\s+\d+\s+(.+)$/);
    if (!match) continue;
    const rest = match[1];
    const kind = ALLOWED_TOC_KINDS.find(
      (candidate) => rest === candidate || rest.startsWith(`${candidate} `),
    );
    if (!kind) continue;
    if (kind === "FUNCTION") {
      const name = rest.match(/^FUNCTION\s+\S+\s+([A-Za-z0-9_]+)\s*\(/)?.[1];
      if (!name || !functions.has(name)) continue;
    }
    if (kind === "TRIGGER") {
      const name = rest.match(/^TRIGGER\s+\S+\s+\S+\s+([A-Za-z0-9_]+)/)?.[1];
      if (!name || !triggers.has(name)) continue;
    }
    kept.push(line);
  }
  return `${kept.join("\n")}\n`;
}

function allowedInternalObject(line, allowedFunctions, allowedTriggers) {
  let match = line.match(
    /^CREATE (?:OR REPLACE )?FUNCTION\s+(?:public\.)?([A-Za-z0-9_]+)\s*\(/i,
  );
  if (match) return allowedFunctions.has(match[1]);
  match = line.match(/^CREATE (?:OR REPLACE )?TRIGGER\s+([A-Za-z0-9_]+)/i);
  if (match) return allowedTriggers.has(match[1]);
  return false;
}

/** Report allowlisted objects that did not survive the TOC filter. */
export function missingPublicObjects(toc, allowedObjects = {}) {
  const text = String(toc);
  const missing = [];
  for (const name of allowedObjects.functions ?? []) {
    if (!new RegExp(`\\bFUNCTION\\s+public\\s+${name}\\s*\\(`).test(text)) {
      missing.push(`function ${name}`);
    }
  }
  for (const name of allowedObjects.triggers ?? []) {
    if (!new RegExp(`\\bTRIGGER\\s+public\\s+\\S+\\s+${name}(?:\\s|$)`).test(text)) {
      missing.push(`trigger ${name}`);
    }
  }
  return missing;
}

/** A public dump that claims migration 125 must actually contain its objects. */
export function verifyPublicTocObjects(toc, allowedObjects = {}) {
  const missing = missingPublicObjects(toc, allowedObjects);
  if (missing.length) {
    throw new Error(
      `public dump is missing required objects: ${missing.join(", ")}; `
      + "apply the recommendation migration on the source before publishing",
    );
  }
}

/**
 * Guard the generated SQL itself.  This catches a table leak even if the TOC
 * filter or pg_dump behaviour changes.
 */
export async function verifyPublicSql(
  sqlPath,
  dataTables,
  schemaTables = dataTables,
  allowedObjects = {},
) {
  const allowedData = new Set(dataTables);
  const allowedSchema = new Set(schemaTables);
  const allowedFunctions = new Set(allowedObjects.functions ?? []);
  const allowedTriggers = new Set(allowedObjects.triggers ?? []);
  const input = createInterface({ input: createReadStream(sqlPath), crlfDelay: Infinity });
  try {
    for await (const line of input) {
      if (/^CREATE (?:OR REPLACE )?(?:TRIGGER|FUNCTION|PROCEDURE|POLICY)\b/.test(line)
        && !allowedInternalObject(line, allowedFunctions, allowedTriggers)) {
        throw new Error(`public dump contains an internal object: ${line.slice(0, 120)}`);
      }
      const copy = line.match(/^COPY public\.([a-z_][a-z0-9_]*)\s/);
      if (copy && !allowedData.has(copy[1])) {
        throw new Error(`public dump contains non-public table data: ${copy[1]}`);
      }
      const table = line.match(/^CREATE TABLE public\.([a-z_][a-z0-9_]*)\s/);
      if (table && !allowedSchema.has(table[1])) {
        throw new Error(`public dump contains a non-public table: ${table[1]}`);
      }
    }
  } finally {
    input.close();
  }
}

export function buildManifest({
  file, sha256, bytes, uncompressedBytes, tables, dataTables, schemaTables,
  catalogSync, generatedAt, downloadUrl, manifestUrl, updatesUrl, intervalDays,
  schemaVersion, schemaColumns, estimatedRows, databaseVersion,
}) {
  let versionedDownloadUrl = downloadUrl;
  try {
    const url = new URL(downloadUrl);
    url.pathname = url.pathname.replace(/latest\.sql\.gz$/, file);
    url.searchParams.set("v", sha256.slice(0, 16));
    versionedDownloadUrl = url.toString();
  } catch {
    // Keep the configured URL if it is relative or otherwise unusual.
  }
  return {
    version: 1,
    format: "postgresql-sql-gzip",
    generated_at: generatedAt,
    file,
    sha256,
    bytes,
    uncompressed_bytes: uncompressedBytes,
    download_url: versionedDownloadUrl,
    latest_url: downloadUrl,
    attribution: {
      tmdb: "This product uses the TMDB API but is not endorsed or certified by TMDB.",
      source: "https://github.com/oneevil/kino-api",
      license: "AGPL-3.0-only",
    },
    manifest_url: manifestUrl,
    updates_url: updatesUrl,
    interval_days: intervalDays,
    schema_version: schemaVersion ?? null,
    schema_columns: schemaColumns ?? null,
    database_version: databaseVersion ?? null,
    tables,
    data_tables: dataTables,
    schema_tables: schemaTables,
    catalog_sync: catalogSync ?? null,
    estimated_rows: estimatedRows ?? {},
    excluded: [...FORBIDDEN_PUBLIC_TABLES],
  };
}

export function localClock(now = new Date(), timeZone = "Europe/Minsk") {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(now);
  const value = Object.fromEntries(parts.map((part) => [part.type, part.value]));
  return {
    date: `${value.year}-${value.month}-${value.day}`,
    hour: Number(value.hour),
    minute: Number(value.minute),
  };
}

function parseRunAt(value) {
  const match = /^(\d{2}):(\d{2})$/.exec(String(value ?? ""));
  if (!match) throw new Error("PUBLIC_DUMP_RUN_AT must use HH:MM");
  const hour = Number(match[1]);
  const minute = Number(match[2]);
  if (hour > 23 || minute > 59) throw new Error("PUBLIC_DUMP_RUN_AT must use HH:MM");
  return { hour, minute };
}

function daysBetween(left, right) {
  const a = Date.parse(`${left}T00:00:00Z`);
  const b = Date.parse(`${right}T00:00:00Z`);
  if (!Number.isFinite(a) || !Number.isFinite(b)) return Infinity;
  return Math.floor((b - a) / 86_400_000);
}

export function isDumpDue(lastSuccessDate, clock, intervalDays) {
  if (!lastSuccessDate) return true;
  return daysBetween(lastSuccessDate, clock.date) >= intervalDays;
}

function pgEnvironment(connectionString) {
  const url = new URL(connectionString);
  return {
    ...process.env,
    PGHOST: url.hostname,
    PGPORT: url.port || "5432",
    PGUSER: decodeURIComponent(url.username),
    PGPASSWORD: decodeURIComponent(url.password),
    PGDATABASE: decodeURIComponent(url.pathname.replace(/^\//, "")),
    PGAPPNAME: "kino-public-dump",
  };
}

function run(command, args, { env, capture = false } = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, {
      env,
      stdio: capture ? ["ignore", "pipe", "pipe"] : ["ignore", "inherit", "inherit"],
    });
    let stdout = "";
    let stderr = "";
    if (capture) {
      child.stdout.setEncoding("utf8");
      child.stderr.setEncoding("utf8");
      child.stdout.on("data", (chunk) => { stdout += chunk; });
      child.stderr.on("data", (chunk) => { stderr += chunk; });
    }
    child.once("error", reject);
    child.once("exit", (code, signal) => {
      if (code === 0) return resolve({ stdout, stderr });
      reject(new Error(`${command} exited with ${signal ?? code}: ${stderr || stdout}`.slice(0, 4000)));
    });
  });
}

async function sha256File(path) {
  const hash = createHash("sha256");
  for await (const chunk of createReadStream(path)) hash.update(chunk);
  return hash.digest("hex");
}

async function compressSql(source, target) {
  await pipeline(
    createReadStream(source),
    createGzip({ level: 9 }),
    createWriteStream(target, { mode: 0o644 }),
  );
}

function sshOptions(settings) {
  return [
    "-i", settings.sshKey,
    "-o", "BatchMode=yes",
    "-o", "ConnectTimeout=20",
    "-o", "StrictHostKeyChecking=yes",
    "-o", `UserKnownHostsFile=${settings.knownHosts}`,
  ];
}

async function moveOrCopy(source, target) {
  try {
    await rename(source, target);
  } catch (cause) {
    if (cause?.code !== "EXDEV") throw cause;
    await copyFile(source, target);
    await rm(source, { force: true });
  }
}

export async function publishLocal(settings, localGz, localManifest, fileName) {
  await mkdir(settings.remoteDir, { recursive: true, mode: 0o755 });
  await mkdir(settings.remoteStaging, { recursive: true, mode: 0o755 });
  const stagedGz = join(settings.remoteStaging, fileName);
  const stagedManifest = join(settings.remoteStaging, "manifest.json");
  await copyFile(localGz, stagedGz);
  await chmod(stagedGz, 0o644);
  await copyFile(localManifest, stagedManifest);
  await chmod(stagedManifest, 0o644);

  const targetGz = join(settings.remoteDir, fileName);
  await moveOrCopy(stagedGz, targetGz);
  await chmod(targetGz, 0o644);

  const latest = join(settings.remoteDir, "latest.sql.gz");
  const latestTmp = `${latest}.tmp-${process.pid}`;
  await rm(latestTmp, { force: true });
  await symlink(fileName, latestTmp);
  await rename(latestTmp, latest);

  const targetManifest = join(settings.remoteDir, "manifest.json");
  await moveOrCopy(stagedManifest, targetManifest);
  await chmod(targetManifest, 0o644);

  const entries = await readdir(settings.remoteDir, { withFileTypes: true });
  const dumps = [];
  for (const entry of entries) {
    if (!entry.isFile() || !/^kino-catalog-public-[0-9TZ]+\.sql\.gz$/.test(entry.name)) continue;
    const details = await stat(join(settings.remoteDir, entry.name));
    dumps.push({ name: entry.name, mtimeMs: details.mtimeMs });
  }
  dumps.sort((left, right) => right.mtimeMs - left.mtimeMs || right.name.localeCompare(left.name));
  for (const dump of dumps.slice(settings.retentionCount)) {
    await rm(join(settings.remoteDir, dump.name), { force: true });
  }
}

async function uploadAndPublish(settings, localGz, localManifest, fileName) {
  if (settings.publishMode === "local") {
    await publishLocal(settings, localGz, localManifest, fileName);
    return;
  }
  const remote = `${settings.remoteUser}@${settings.remoteHost}`;
  await run("ssh", [
    ...sshOptions(settings),
    remote,
    `mkdir -p ${sqlLiteral(settings.remoteDir)} ${sqlLiteral(settings.remoteStaging)}`,
  ]);
  const scpArgs = [
    "-q", ...sshOptions(settings),
    localGz, localManifest,
    `${remote}:${settings.remoteStaging}/`,
  ];
  await run("scp", scpArgs);

  const latest = `${settings.remoteDir}/latest.sql.gz`;
  const latestTmp = `${latest}.tmp`;
  const publish = [
    "set -eu",
    `mkdir -p ${sqlLiteral(settings.remoteDir)} ${sqlLiteral(settings.remoteStaging)}`,
    `mv ${sqlLiteral(`${settings.remoteStaging}/${fileName}`)} ${sqlLiteral(`${settings.remoteDir}/${fileName}`)}`,
    `chmod 644 ${sqlLiteral(`${settings.remoteDir}/${fileName}`)}`,
    `ln -sfn ${sqlLiteral(fileName)} ${sqlLiteral(latestTmp)}`,
    `mv -Tf ${sqlLiteral(latestTmp)} ${sqlLiteral(latest)}`,
    `mv ${sqlLiteral(`${settings.remoteStaging}/manifest.json`)} ${sqlLiteral(`${settings.remoteDir}/manifest.json`)}`,
    `chmod 644 ${sqlLiteral(`${settings.remoteDir}/manifest.json`)}`,
    `find ${sqlLiteral(settings.remoteDir)} -maxdepth 1 -type f -name 'kino-catalog-public-*.sql.gz' -printf '%T@ %p\\n' | sort -nr | tail -n +${settings.retentionCount + 1} | cut -d' ' -f2- | xargs -r rm -f`,
  ].join("; ");
  await run("ssh", [...sshOptions(settings), remote, publish]);
}

async function databaseInfo(client, dataTables) {
  const sensitive = await client.query(
    `SELECT table_name, column_name
       FROM information_schema.columns
      WHERE table_schema='public'
        AND table_name = ANY($1::text[])
        AND column_name ~* $2
      ORDER BY table_name, column_name`,
    [dataTables, SENSITIVE_COLUMN_PATTERN],
  );
  if (sensitive.rows.length > 0) {
    const found = sensitive.rows.map((row) => `${row.table_name}.${row.column_name}`).join(", ");
    throw new Error(`public dump selection contains sensitive columns: ${found}`);
  }

  const known = await client.query(
    "SELECT t.name, to_regclass('public.' || t.name)::text AS relation FROM unnest($1::text[]) AS t(name)",
    [dataTables],
  );
  const missing = known.rows.filter((row) => !row.relation).map((row) => row.name);
  if (missing.length > 0) throw new Error(`public dump tables do not exist: ${missing.join(", ")}`);

  const schema = await client.query(
    `SELECT table_name AS name
       FROM information_schema.tables
      WHERE table_schema='public' AND table_type='BASE TABLE'
      ORDER BY table_name`,
  );
  const schemaTables = schema.rows.map((row) => row.name);

  const version = await client.query("SELECT max(name) AS name FROM api_migrations");
  const columns = await client.query(
    `SELECT count(*)::int AS count
       FROM information_schema.columns c
       JOIN information_schema.tables t
         ON t.table_schema=c.table_schema AND t.table_name=c.table_name
      WHERE c.table_schema='public' AND t.table_type='BASE TABLE'`,
  );
  const state = await client.query(
    "SELECT source_id::text AS source_id, last_export_seq FROM catalog_sync_state WHERE singleton",
  );
  if (!state.rows[0]) {
    throw new Error("catalog_sync_state has no singleton row; refusing to publish a dump without base_seq/source_id");
  }
  const applied = await client.query(
    "SELECT COALESCE(max(export_seq), 0)::bigint AS last_export_seq FROM catalog_sync_applied",
  );
  const lastExportSeq = Math.max(
    Number(state.rows[0].last_export_seq ?? 0),
    Number(applied.rows[0]?.last_export_seq ?? 0),
  );
  const rows = await client.query(
    `SELECT c.relname AS name, GREATEST(c.reltuples, 0)::bigint AS rows
       FROM pg_class c
       JOIN pg_namespace n ON n.oid=c.relnamespace
      WHERE n.nspname='public' AND c.relname = ANY($1::text[])`,
    [dataTables],
  );
  const estimatedRows = Object.fromEntries(rows.rows.map((row) => [row.name, Number(row.rows)]));
  // reltuples is stale until autovacuum/ANALYZE, which made api_migrations
  // report 77 instead of 125. These extra tables are small enough for an
  // exact count; recommendation_features is large but still a single index
  // scan and the dump already reads the whole table.
  for (const table of PUBLIC_DATA_EXTRA_TABLES) {
    if (!dataTables.includes(table)) continue;
    const exact = await client.query(`SELECT count(*)::bigint AS rows FROM public.${table}`);
    estimatedRows[table] = Number(exact.rows[0]?.rows ?? 0);
  }
  return {
    schemaTables,
    schemaVersion: version.rows[0]?.name ?? null,
    schemaColumns: columns.rows[0]?.count ?? null,
    catalogSync: state.rows[0]
      ? { source_id: state.rows[0].source_id, base_seq: lastExportSeq }
      : null,
    estimatedRows,
    databaseVersion: (await client.query("SHOW server_version")).rows[0]?.server_version ?? null,
  };
}

async function generateAndUpload(client, settings) {
  const info = await databaseInfo(client, settings.dataTables);
  const timestamp = new Date().toISOString().replace(/[-:]/g, "").replace(/\.\d{3}Z$/, "Z");
  const fileName = `kino-catalog-public-${timestamp}.sql.gz`;
  const workDir = join(settings.dumpDir, `.work-${process.pid}-${timestamp}`);
  const fullDump = join(workDir, "catalog.dump");
  const tocFile = join(workDir, "catalog.toc");
  const sqlFile = join(workDir, "catalog.sql");
  const gzFile = join(workDir, fileName);
  const manifestFile = join(workDir, "manifest.json");

  await mkdir(workDir, { recursive: true, mode: 0o700 });
  const env = pgEnvironment(settings.connectionString);

  LOG("public_dump_started", {
    file: fileName,
    tables: settings.tables.length,
    dataTables: settings.dataTables.length,
    schemaTables: info.schemaTables.length,
    dumpDir: settings.dumpDir,
  });

  const dataTables = new Set(settings.dataTables);
  const excludeData = info.schemaTables
    .filter((table) => !dataTables.has(table))
    .map((table) => `--exclude-table-data=public.${table}`);
  await run("pg_dump", [
    "--format=custom",
    "--compress=9",
    "--no-owner",
    "--no-privileges",
    "--no-comments",
    "--schema=public",
    `--file=${fullDump}`,
    ...excludeData,
  ], { env });

  const tocResult = await run("pg_restore", ["--list", fullDump], { capture: true });
  const filteredToc = filterToc(tocResult.stdout, PUBLIC_TOC_OBJECTS);
  verifyPublicTocObjects(filteredToc, PUBLIC_TOC_OBJECTS);
  if (!filteredToc.trim()) throw new Error("filtered pg_dump TOC is empty");
  await writeFile(tocFile, filteredToc, { mode: 0o600 });

  await run("pg_restore", [
    "--no-owner",
    "--no-privileges",
    `--use-list=${tocFile}`,
    `--file=${sqlFile}`,
    fullDump,
  ], { env });

  await verifyPublicSql(sqlFile, settings.dataTables, info.schemaTables, PUBLIC_TOC_OBJECTS);
  await compressSql(sqlFile, gzFile);
  const [gzStat, sqlStat] = await Promise.all([stat(gzFile), stat(sqlFile)]);
  const sha256 = await sha256File(gzFile);
  const generatedAt = new Date().toISOString();

  const manifest = buildManifest({
    file: fileName,
    sha256,
    bytes: gzStat.size,
    uncompressedBytes: sqlStat.size,
    tables: settings.tables,
    dataTables: settings.dataTables,
    schemaTables: info.schemaTables,
    catalogSync: info.catalogSync
      ? { ...info.catalogSync, base_date: generatedAt }
      : null,
    generatedAt,
    downloadUrl: settings.downloadUrl,
    manifestUrl: settings.manifestUrl,
    updatesUrl: settings.updatesUrl,
    intervalDays: settings.intervalDays,
    schemaVersion: info.schemaVersion,
    schemaColumns: info.schemaColumns,
    estimatedRows: info.estimatedRows,
    databaseVersion: info.databaseVersion,
  });
  await writeFile(manifestFile, `${JSON.stringify(manifest, null, 2)}\n`, { mode: 0o644 });

  await uploadAndPublish(settings, gzFile, manifestFile, fileName);
  LOG("public_dump_uploaded", {
    file: fileName, bytes: gzStat.size, sha256, downloadUrl: settings.downloadUrl,
  });

  if (settings.keepLocal) {
    await rename(gzFile, join(settings.dumpDir, fileName));
  }
  await rm(workDir, { recursive: true, force: true });
  return { fileName, bytes: gzStat.size, sha256 };
}

async function withLock(connectionString, fn) {
  const client = new pg.Client({ connectionString, application_name: "kino-public-dump" });
  await client.connect();
  try {
    const locked = (await client.query(
      "SELECT pg_try_advisory_lock(hashtext($1)) AS locked",
      [JOB_NAME],
    )).rows[0]?.locked;
    if (!locked) {
      LOG("public_dump_skipped", { reason: "already_running" });
      return null;
    }
    try {
      return await fn(client);
    } finally {
      await client.query("SELECT pg_advisory_unlock(hashtext($1))", [JOB_NAME]).catch(() => undefined);
    }
  } finally {
    await client.end();
  }
}

function settingsFromEnv() {
  const connectionString = process.env.DATABASE_URL;
  if (!connectionString) throw new Error("DATABASE_URL is required");
  const runAt = parseRunAt(process.env.PUBLIC_DUMP_RUN_AT);
  const publishMode = String(process.env.PUBLIC_DUMP_PUBLISH_MODE || "ssh").trim().toLowerCase();
  if (!["ssh", "local"].includes(publishMode)) {
    throw new Error("PUBLIC_DUMP_PUBLISH_MODE must be ssh or local");
  }
  const remoteDir = requirePath(
    process.env.PUBLIC_DUMP_REMOTE_DIR || (publishMode === "local" ? "/srv/public-dumps" : ""),
    "PUBLIC_DUMP_REMOTE_DIR",
  );
  const remoteStaging = requirePath(
    process.env.PUBLIC_DUMP_REMOTE_STAGING || (publishMode === "local" ? "/srv/public-dump-staging" : ""),
    "PUBLIC_DUMP_REMOTE_STAGING",
  );
  const sshKey = publishMode === "ssh"
    ? requirePath(process.env.PUBLIC_DUMP_SSH_KEY, "PUBLIC_DUMP_SSH_KEY")
    : null;
  const knownHosts = publishMode === "ssh"
    ? requirePath(process.env.PUBLIC_DUMP_KNOWN_HOSTS, "PUBLIC_DUMP_KNOWN_HOSTS")
    : null;
  const remoteUser = publishMode === "ssh"
    ? requireName(process.env.PUBLIC_DUMP_REMOTE_USER, "PUBLIC_DUMP_REMOTE_USER")
    : null;
  const remoteHost = publishMode === "ssh"
    ? requireName(process.env.PUBLIC_DUMP_REMOTE_HOST, "PUBLIC_DUMP_REMOTE_HOST")
    : null;
  const tables = parsePublicTables(process.env.PUBLIC_DUMP_TABLES);
  return {
    connectionString,
    enabled: envFlag(process.env.PUBLIC_DUMP_ENABLED),
    intervalDays: boundedInteger(process.env.PUBLIC_DUMP_INTERVAL_DAYS, 1, 365),
    retryHours: boundedInteger(process.env.PUBLIC_DUMP_RETRY_HOURS, 1, 72),
    runAt,
    timeZone: process.env.PUBLIC_DUMP_TIMEZONE,
    dumpDir: requirePath(process.env.PUBLIC_DUMP_DIR, "PUBLIC_DUMP_DIR"),
    tables,
    dataTables: [...new Set([...tables, ...PUBLIC_DATA_EXTRA_TABLES])],
    publishMode,
    remoteUser,
    remoteHost,
    remoteDir,
    remoteStaging,
    sshKey,
    knownHosts,
    retentionCount: boundedInteger(process.env.PUBLIC_DUMP_RETENTION_COUNT, 1, 30),
    keepLocal: envFlag(process.env.PUBLIC_DUMP_KEEP_LOCAL),
    downloadUrl: process.env.PUBLIC_DUMP_URL,
    manifestUrl: process.env.PUBLIC_DUMP_MANIFEST_URL,
    updatesUrl: process.env.PUBLIC_DUMP_UPDATES_URL,
  };
}

async function cleanStaleWorkDirs(dumpDir) {
  let entries = [];
  try {
    entries = await readdir(dumpDir, { withFileTypes: true });
  } catch (cause) {
    if (cause?.code === "ENOENT") return;
    throw cause;
  }
  const cutoff = Date.now() - 6 * 3_600_000;
  for (const entry of entries) {
    if (!entry.isDirectory() || !entry.name.startsWith(".work-")) continue;
    const path = join(dumpDir, entry.name);
    const details = await stat(path).catch(() => null);
    if (details && details.mtimeMs < cutoff) {
      await rm(path, { recursive: true, force: true });
      LOG("public_dump_stale_workdir_removed", { path });
    }
  }
}

async function runOne(settings, { force = false } = {}) {
  if (!settings.enabled && !force) {
    LOG("public_dump_disabled");
    return null;
  }
  await mkdir(settings.dumpDir, { recursive: true, mode: 0o755 });
  return withLock(settings.connectionString, async (client) => {
    // Only the lock holder may remove stale workdirs; otherwise a second
    // process could delete the active dump of a slow first process.
    await cleanStaleWorkDirs(settings.dumpDir);
    const clock = localClock(new Date(), settings.timeZone);
    await client.query(
      `INSERT INTO scheduled_job_runs (job_name,run_date,status,started_at)
       VALUES ($1,$2,'running',NOW())
       ON CONFLICT (job_name,run_date) DO UPDATE SET
         status='running',started_at=NOW(),finished_at=NULL,error_message=NULL`,
      [JOB_NAME, clock.date],
    );
    try {
      const result = await generateAndUpload(client, settings);
      await client.query(
        "UPDATE scheduled_job_runs SET status='succeeded',finished_at=NOW() WHERE job_name=$1 AND run_date=$2",
        [JOB_NAME, clock.date],
      );
      LOG("public_dump_finished", { ...result, runDate: clock.date });
      return result;
    } catch (cause) {
      await client.query(
        "UPDATE scheduled_job_runs SET status='failed',finished_at=NOW(),error_message=$3 WHERE job_name=$1 AND run_date=$2",
        [JOB_NAME, clock.date, String(cause).slice(0, 2000)],
      ).catch(() => undefined);
      throw cause;
    }
  });
}

async function daemon(settings) {
  LOG("public_dump_scheduler_started", {
    enabled: settings.enabled,
    intervalDays: settings.intervalDays,
    runAt: `${String(settings.runAt.hour).padStart(2, "0")}:${String(settings.runAt.minute).padStart(2, "0")}`,
    timeZone: settings.timeZone,
  });
  while (true) {
    if (!settings.enabled) {
      await new Promise((resolve) => setTimeout(resolve, 3_600_000));
      continue;
    }
    try {
      const clock = localClock(new Date(), settings.timeZone);
      const scheduled = clock.hour > settings.runAt.hour
        || (clock.hour === settings.runAt.hour && clock.minute >= settings.runAt.minute);
      if (scheduled) {
        const client = new pg.Client({ connectionString: settings.connectionString });
        await client.connect();
        let lastSuccess = null;
        let retryBlocked = false;
        try {
          const result = await client.query(
            `SELECT max(run_date) FILTER (WHERE status='succeeded')::text AS day,
                    max(finished_at) FILTER (WHERE status='failed') AS failed_at
               FROM scheduled_job_runs
              WHERE job_name=$1`,
            [JOB_NAME],
          );
          lastSuccess = result.rows[0]?.day ?? null;
          const failedAt = result.rows[0]?.failed_at;
          retryBlocked = Boolean(
            failedAt
            && Date.now() - new Date(failedAt).getTime() < settings.retryHours * 3_600_000,
          );
        } finally {
          await client.end();
        }
        if (!retryBlocked && isDumpDue(lastSuccess, clock, settings.intervalDays)) {
          await runOne(settings);
        }
      }
    } catch (cause) {
      console.error(cause);
    }
    await new Promise((resolve) => setTimeout(resolve, 60_000));
  }
}

async function main() {
  const settings = settingsFromEnv();
  if (process.argv.includes("--dry-run")) {
    LOG("public_dump_dry_run", {
      enabled: settings.enabled,
      intervalDays: settings.intervalDays,
      dumpDir: settings.dumpDir,
      tables: settings.tables,
      publishMode: settings.publishMode,
      remote: settings.publishMode === "ssh"
        ? `${settings.remoteUser}@${settings.remoteHost}:${settings.remoteDir}`
        : settings.remoteDir,
      downloadUrl: settings.downloadUrl,
    });
    return;
  }
  if (process.argv.includes("--daemon")) {
    await daemon(settings);
    return;
  }
  await runOne(settings, { force: process.argv.includes("--once") });
}

const isMain = process.argv[1]
  && pathToFileURL(process.argv[1]).href === import.meta.url;
if (isMain) {
  main().catch((cause) => {
    console.error(cause);
    process.exitCode = 1;
  });
}
