import { existsSync, readFileSync, statSync } from "node:fs";
import { resolve } from "node:path";
import { parse } from "yaml";

/**
 * Единый файл конфигурации Kino API.
 *
 * `config/kino.yml` — предпочтительный источник настроек. Если файла нет,
 * приложение продолжает работать с переменными окружения. Значение из YAML
 * переопределяет ENV; отсутствующий в YAML ключ оставляет ENV как есть.
 *
 * Файл перечитывается watcher-ом из `instrumentation.ts` каждые 10 секунд.
 * Динамические настройки (ключи, лимиты, публичный URL) применяются без
 * пересоздания контейнера. Настройки, которые читаются один раз при старте
 * (DATABASE_URL, размер пула), требуют пересоздания app.
 */

export const KINO_CONFIG_VERSION = 1;
const DEFAULT_PATHS = ["config/kino.yml", "/app/config/kino.yml", "/etc/kino/kino.yml"];
const DEFAULT_ENV_PATHS = ["config/defaults.env", "/app/defaults.env", "/etc/kino/defaults.env"];
const ENV_PATTERN = /\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}/g;

type JsonRecord = Record<string, unknown>;

export interface LoadedKinoConfig {
  path: string;
  data: JsonRecord;
  warnings: string[];
}

export interface KinoConfigLoadResult {
  config: LoadedKinoConfig | null;
  applied: Record<string, string>;
  warnings: string[];
}

const ENV_MAP: Record<string, string> = {
  "app.public_url": "PUBLIC_BASE_URL",
  "app.api.keys": "API_KEYS",
  "app.api.disable_auth": "DISABLE_API_AUTH",
  "app.api.cookie_secure": "COOKIE_SECURE",
  "app.api.allow_insecure_http": "ALLOW_INSECURE_HTTP",
  "app.api.rate_limit_per_second": "API_RATE_LIMIT_PER_SECOND",
  "app.api.ip_rate_limit_burst": "IP_RATE_LIMIT_BURST",
  "app.api.ip_auto_ban_after": "IP_AUTO_BAN_AFTER",
  "app.api.ip_auto_ban_window_minutes": "IP_AUTO_BAN_WINDOW_MINUTES",
  "app.api.ip_auto_ban_minutes": "IP_AUTO_BAN_MINUTES",
  "app.api.lazy_cache_enabled": "LAZY_CACHE_ENABLED",
  "app.api.lazy_cache_timeout_ms": "LAZY_CACHE_TIMEOUT_MS",
  "app.api.lazy_enrich_timeout_ms": "LAZY_ENRICH_TIMEOUT_MS",
  "database.host": "DB_HOST",
  "database.port": "DB_PORT",
  "database.user": "DB_USER",
  "database.password": "DB_PASSWORD",
  "database.name": "DB_NAME",
  "database.pool_max": "DB_POOL_MAX",
  "telegram.bot_token": "TELEGRAM_BOT_TOKEN",
  "telegram.bot_username": "TELEGRAM_BOT_USERNAME",
  "telegram.api_base": "TELEGRAM_API_BASE",
  "telegram.admin_telegram_ids": "ADMIN_TELEGRAM_IDS",
  "telegram.admin_usernames": "ADMIN_USERNAMES",
  "providers.tmdb.api_key": "TMDB_API_KEY",
  "providers.tmdb.base_url": "TMDB_API_BASE",
  "providers.tmdb.proxy": "TMDB_PROXY",
  "providers.tmdb.image_base": "TMDB_IMAGE_BASE",
  "providers.tmdb.links_pages": "TMDB_LINKS_PAGES",
  "providers.tmdb.links_max_ids": "TMDB_LINKS_MAX_IDS",
  "providers.tmdb.links_limit": "TMDB_LINKS_LIMIT",
  "providers.tmdb.links_missing_limit": "TMDB_LINKS_MISSING_LIMIT",
  "providers.tmdb.links_backfill_missing": "TMDB_LINKS_BACKFILL_MISSING",
  "providers.tmdb.links_min_popularity": "TMDB_LINKS_MIN_POPULARITY",
  "providers.tmdb.links_rps": "TMDB_LINKS_RPS",
  "providers.tmdb.collection_cache_ttl_seconds": "TMDB_COLLECTION_CACHE_TTL_SECONDS",
  "providers.kinopoisk.api_key": "KP_API_KEY",
  "providers.kinopoisk.api_keys": "KP_API_KEYS",
  "providers.kinopoisk.base_url": "KP_API_BASE",
  "providers.kinopoisk.rps": "KP_RPS",
  "providers.kinopoisk.daily_limit": "KP_DAILY_LIMIT",
  "providers.kinopoisk.lazy_daily_limit": "KP_LAZY_DAILY_LIMIT",
  "providers.kinopoisk.lazy_per_ip_daily_limit": "KP_LAZY_PER_IP_DAILY_LIMIT",
  "providers.kinopoisk.background_limit": "KP_BACKGROUND_LIMIT",
  "providers.omdb.api_key": "OMDB_API_KEY",
  "providers.omdb.base_url": "OMDB_API_BASE",
  "providers.omdb.lazy_daily_limit": "OMDB_LAZY_DAILY_LIMIT",
  "providers.omdb.cooldown_minutes": "OMDB_COOLDOWN_MINUTES",
  "providers.omdb.rate_limit_cooldown_hours": "OMDB_RATE_LIMIT_COOLDOWN_HOURS",
  "providers.introdb.api_keys": "INTRODB_API_KEYS",
  "providers.introdb.base_url": "INTRODB_API_BASE",
  "providers.introdb.app_api_base": "INTRODB_APP_API_BASE",
  "providers.introdb.rps": "INTRODB_RPS",
  "providers.introdb.batch_size": "INTRODB_BATCH_SIZE",
  "providers.introdb.worker": "ENABLE_INTRODB_WORKER",
  "providers.introdb.sync": "ENABLE_INTRODB_SYNC",
  "providers.imdb.resolver": "ENABLE_IMDB_RESOLVER",
  "providers.imdb.dataset_base_url": "IMDB_DATASET_BASE_URL",
  "providers.imdb.graphql_url": "IMDB_GRAPHQL_URL",
  "providers.imdb.graphql_rps": "IMDB_GRAPHQL_RPS",
  "providers.anime.mal_client_id": "MAL_CLIENT_ID",
  "providers.anime.mal_api_base": "MAL_API_BASE",
  "providers.anime.shikimori_api_base": "SHIKIMORI_API_BASE",
  "providers.skip.enabled": "ENABLE_SKIPDB",
  "providers.skip.api_sync": "ENABLE_SKIPDB_API_SYNC",
  "providers.skip.aniskip_dump": "ENABLE_ANISKIP_DUMP",
  "sources.catalog_sync.server_enabled": "CATALOG_SYNC_SERVER_ENABLED",
  "sources.catalog_sync.export_dir": "CATALOG_SYNC_EXPORT_DIR",
  "sources.catalog_sync.export_key": "CATALOG_SYNC_EXPORT_KEY",
  "sources.catalog_sync.export_key_prev": "CATALOG_SYNC_EXPORT_KEY_PREV",
  "sources.legacy_sync.server_enabled": "SYNC_SERVER_ENABLED",
  "sources.legacy_sync.api_key": "SYNC_API_KEY",
};

function isRecord(value: unknown): value is JsonRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function scalar(value: unknown): string | undefined {
  if (value === null || value === undefined) return undefined;
  if (typeof value === "string") return value;
  if (typeof value === "number") return String(value);
  if (typeof value === "boolean") return value ? "true" : "false";
  if (Array.isArray(value)) {
    return value.map(scalar).filter((item): item is string => item !== undefined).join(",");
  }
  return undefined;
}

function getPath(data: JsonRecord, path: string): unknown {
  let current: unknown = data;
  for (const part of path.split(".")) {
    if (!isRecord(current) || !(part in current)) return undefined;
    current = current[part];
  }
  return current;
}

function expandString(value: string, env: NodeJS.ProcessEnv, warnings: string[]): string {
  return value.replace(ENV_PATTERN, (_match, name: string, fallback: string | undefined) => {
    const current = env[name];
    if (current !== undefined && current !== "") return current;
    if (fallback !== undefined) return fallback;
    warnings.push(`не задано значение для \${${name}}`);
    return "";
  });
}

function expand(value: unknown, env: NodeJS.ProcessEnv, warnings: string[]): unknown {
  if (typeof value === "string") return expandString(value, env, warnings);
  if (Array.isArray(value)) return value.map((item) => expand(item, env, warnings));
  if (isRecord(value)) {
    return Object.fromEntries(
      Object.entries(value).map(([key, item]) => [key, expand(item, env, warnings)]),
    );
  }
  return value;
}

export function findKinoConfigPath(explicit?: string): string | null {
  const candidates: string[] = [];
  if (explicit) candidates.push(explicit);
  if (process.env.KINO_CONFIG_FILE) candidates.push(process.env.KINO_CONFIG_FILE);
  candidates.push(...DEFAULT_PATHS);
  const seen = new Set<string>();
  for (const candidate of candidates) {
    const path = resolve(candidate);
    if (seen.has(path)) continue;
    seen.add(path);
    if (existsSync(path)) return path;
  }
  return null;
}

export function findKinoDefaultsPath(explicit?: string): string | null {
  const candidates: string[] = [];
  if (explicit) candidates.push(explicit);
  if (process.env.KINO_DEFAULTS_FILE) candidates.push(process.env.KINO_DEFAULTS_FILE);
  candidates.push(...DEFAULT_ENV_PATHS);
  const seen = new Set<string>();
  for (const candidate of candidates) {
    const path = resolve(candidate);
    if (seen.has(path)) continue;
    seen.add(path);
    if (existsSync(path)) return path;
  }
  return null;
}

export function loadKinoDefaults(explicit?: string): Record<string, string> {
  const path = findKinoDefaultsPath(explicit);
  if (!path) return {};
  const values: Record<string, string> = {};
  for (const raw of readFileSync(/*turbopackIgnore: true*/ path, "utf8").split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith("#") || !line.includes("=")) continue;
    const index = line.indexOf("=");
    const key = line.slice(0, index).trim();
    if (key) values[key] = line.slice(index + 1).trim();
  }
  return values;
}

export function buildKinoConfigEnv(
  data: JsonRecord,
  env: NodeJS.ProcessEnv = process.env,
): { applied: Record<string, string>; warnings: string[] } {
  const warnings: string[] = [];
  const expanded = expand(data, env, warnings);
  if (!isRecord(expanded)) throw new Error("kino.yml: корень файла должен быть объектом");
  const applied: Record<string, string> = {};
  for (const [path, key] of Object.entries(ENV_MAP)) {
    const value = scalar(getPath(expanded, path));
    if (value !== undefined) applied[key] = value;
  }

  const host = applied.DB_HOST;
  const name = applied.DB_NAME;
  const user = applied.DB_USER;
  const password = applied.DB_PASSWORD;
  const port = applied.DB_PORT ?? "5432";
  if (host && name && user !== undefined) {
    const auth = encodeURIComponent(user) + (password ? `:${encodeURIComponent(password)}` : "");
    applied.DATABASE_URL = `postgresql://${auth}@${host}:${port}/${name}`;
  }

  const raw = getPath(expanded, "env");
  if (isRecord(raw)) {
    for (const [key, value] of Object.entries(raw)) {
      const item = scalar(value);
      if (item !== undefined) applied[key] = item;
    }
  }
  return { applied, warnings };
}

const appliedEnv = new Map<string, string | undefined>();
const appliedDefaults = new Map<string, string | undefined>();
let loaded: LoadedKinoConfig | null = null;
let watchedPath: string | null = null;
let watchedMtime = 0;
let watcherStarted = false;
let watcherTimer: NodeJS.Timeout | null = null;

function restoreMissing(next: Record<string, string>): void {
  for (const [key, previous] of appliedEnv) {
    if (key in next) continue;
    if (previous === undefined) delete process.env[key];
    else process.env[key] = previous;
    appliedEnv.delete(key);
  }
}

function applyDefaults(defaults: Record<string, string>, skip: Set<string>): Record<string, string> {
  const applied: Record<string, string> = {};
  for (const [key, value] of Object.entries(defaults)) {
    if (skip.has(key) || process.env[key] !== undefined) continue;
    appliedDefaults.set(key, process.env[key]);
    process.env[key] = value;
    applied[key] = value;
  }
  return applied;
}

function restoreDefaults(): void {
  for (const [key, previous] of appliedDefaults) {
    if (previous === undefined) delete process.env[key];
    else process.env[key] = previous;
  }
  appliedDefaults.clear();
}

export function loadKinoConfig(explicit?: string): KinoConfigLoadResult {
  const defaults = loadKinoDefaults();
  const path = findKinoConfigPath(explicit);
  if (!path) {
    if (loaded) restoreMissing({});
    loaded = null;
    watchedPath = null;
    applyDefaults(defaults, new Set());
    return { config: null, applied: {}, warnings: [] };
  }
  const text = readFileSync(/*turbopackIgnore: true*/ path, "utf8");
  let data: unknown;
  try {
    data = parse(text);
  } catch (error) {
    throw new Error(`kino.yml: ошибка YAML в ${path}: ${(error as Error).message}`);
  }
  if (data === null || data === undefined) data = {};
  if (!isRecord(data)) throw new Error(`kino.yml: корень файла должен быть объектом (${path})`);
  const version = data.version;
  if (version !== undefined && version !== KINO_CONFIG_VERSION) {
    throw new Error(`kino.yml: поддерживается version=${KINO_CONFIG_VERSION}, получено ${String(version)}`);
  }

  const { applied, warnings } = buildKinoConfigEnv(data, { ...defaults, ...process.env });
  restoreMissing(applied);
  applyDefaults(defaults, new Set(Object.keys(applied)));
  for (const [key, value] of Object.entries(applied)) {
    if (!appliedEnv.has(key)) appliedEnv.set(key, process.env[key]);
    process.env[key] = value;
  }
  loaded = { path, data, warnings };
  watchedPath = path;
  watchedMtime = statSync(/*turbopackIgnore: true*/ path).mtimeMs;
  return { config: loaded, applied, warnings };
}

export function startKinoConfigWatcher(): LoadedKinoConfig | null {
  if (process.env.KINO_CONFIG_DISABLE === "1") return loaded;
  const result = loadKinoConfig();
  if (result.warnings.length > 0) {
    for (const warning of result.warnings) console.warn(`[config] ${warning}`);
  }
  if (result.config) {
    console.info(`[config] loaded ${result.config.path} (${Object.keys(result.applied).length} keys)`);
  }
  if (watcherStarted) return loaded;
  watcherStarted = true;
  watcherTimer = setInterval(() => {
    if (!watchedPath) {
      try {
        const loadedNow = loadKinoConfig();
        if (loadedNow.config) {
          console.info(`[config] loaded ${loadedNow.config.path}`);
        }
      } catch (error) {
        console.error(`[config] load failed: ${(error as Error).message}`);
      }
      return;
    }
    try {
      const mtime = statSync(/*turbopackIgnore: true*/ watchedPath).mtimeMs;
      if (mtime === watchedMtime) return;
      const reloaded = loadKinoConfig(watchedPath);
      if (reloaded.config) {
        console.info(`[config] reloaded ${reloaded.config.path}`);
      }
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") {
        console.warn("[config] file removed; keeping current values until restart");
        watchedPath = null;
        return;
      }
      console.error(`[config] reload failed: ${(error as Error).message}`);
    }
  }, 10_000);
  watcherTimer.unref?.();
  return loaded;
}

export function getLoadedKinoConfig(): LoadedKinoConfig | null {
  return loaded;
}

/** Только для тестов: сбросить кэш и вернуть применённые значения. */
export function resetKinoConfigForTests(): void {
  if (watcherTimer) clearInterval(watcherTimer);
  watcherTimer = null;
  watcherStarted = false;
  restoreMissing({});
  restoreDefaults();
  appliedEnv.clear();
  loaded = null;
  watchedPath = null;
  watchedMtime = 0;
}
