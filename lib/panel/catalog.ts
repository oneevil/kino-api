/**
 * What the panel knows about the workers and the providers, to show them in words. Taken from upstream:
 * descriptions from docs/workers.md, `requires` from scripts/worker_jobs.py (the worker gate starts a job only when
 * every provider it requires is enabled and has its key: scripts/kino_config.py). Keep in step when upstream adds a
 * worker; one the panel does not know is still listed, by its name.
 */

export interface WorkerInfo {
  title: string;
  requires: string[];
  group: "catalog" | "tmdb" | "kinopoisk" | "imdb" | "anime" | "alloha" | "sync" | "kinogo" | "other";
}

export const WORKERS: Record<string, WorkerInfo> = {
  "daily-updater": { title: "Новые релизы, текущие сериалы, рейтинги, общие обновления", requires: ["tmdb", "kinopoisk", "omdb", "alloha"], group: "catalog" },
  "catalog-stats": { title: "Пересчёт счётчиков каталога", requires: [], group: "catalog" },
  "episode-backfill": { title: "Недостающие эпизоды", requires: ["tmdb"], group: "catalog" },
  "metadata-worker": { title: "TMDB-обогащение длинного хвоста каталога", requires: ["tmdb"], group: "tmdb" },
  "people-enrichment": { title: "Профили актёров и режиссёров", requires: ["tmdb"], group: "tmdb" },
  "tmdb-alias-backfill": { title: "Альтернативные названия TMDB", requires: ["tmdb"], group: "tmdb" },
  "tmdb-links-pages": { title: "Похожие и рекомендации TMDB", requires: ["tmdb"], group: "tmdb" },
  "tmdb-collections": { title: "Франшизы TMDB (коллекции фильмов)", requires: ["tmdb"], group: "tmdb" },
  "tmdb-reconcile": { title: "Проверка подозрительных TMDB ID", requires: ["tmdb"], group: "tmdb" },
  "kp-description-worker": { title: "Русские названия и описания Кинопоиска", requires: ["kinopoisk"], group: "kinopoisk" },
  "kp-audit-worker": { title: "Аудит маппингов и рейтингов Кинопоиска", requires: ["kinopoisk"], group: "kinopoisk" },
  "kp-orphan-merge": { title: "Слияние скрытых дублей", requires: ["kinopoisk"], group: "kinopoisk" },
  "kp-ignored-backfill": { title: "Поиск игнорируемых тайтлов", requires: ["kinopoisk"], group: "kinopoisk" },
  "kp-imdb-bulk": { title: "Массовое заполнение IMDb ID", requires: ["kinopoisk", "imdb"], group: "kinopoisk" },
  "kp-stills-sync": { title: "Кадры Кинопоиска", requires: ["kinopoisk"], group: "kinopoisk" },
  "kp-seasons-sync": { title: "Сезоны и эпизоды Кинопоиска", requires: ["kinopoisk"], group: "kinopoisk" },
  "kp-rich-sync": { title: "Факты, награды, сборы, премьеры, связи, видео", requires: ["kinopoisk"], group: "kinopoisk" },
  "kp-collections": { title: "Подборки Кинопоиска", requires: ["kinopoisk"], group: "kinopoisk" },
  "kp-collection-ids": { title: "Идентификаторы подборок", requires: ["kinopoisk"], group: "kinopoisk" },
  "imdb-dataset-worker": { title: "Официальные датасеты IMDb", requires: ["imdb"], group: "imdb" },
  "imdb-dataset-resolver": { title: "Поиск отсутствующих IMDb ID", requires: ["imdb"], group: "imdb" },
  "imdb-graphql-audit": { title: "Канонические IMDb ID", requires: ["imdb"], group: "imdb" },
  "anime-metadata-worker": { title: "Shikimori и MyAnimeList: ID и рейтинги", requires: ["anime"], group: "anime" },
  "alloha-catalog": { title: "Каталог Alloha", requires: ["alloha"], group: "alloha" },
  "alloha-kp-fallback": { title: "Резервные данные Alloha для Кинопоиска", requires: ["alloha"], group: "alloha" },
  "alloha-kp-validate": { title: "Проверка связей Alloha и Кинопоиска", requires: ["alloha", "kinopoisk"], group: "alloha" },
  "alloha-tmdb-backfill": { title: "Связи Alloha и TMDB", requires: ["alloha", "tmdb"], group: "alloha" },
  "catalog-sync-export": { title: "Экспорт изменений каталога", requires: [], group: "sync" },
  "catalog-sync-import": { title: "Импорт изменений каталога", requires: [], group: "sync" },
  "introdb-worker": { title: "Тайминги заставок TheIntroDB: фоновый перебор", requires: ["introdb"], group: "other" },
  // ours (kinogo/jobs.py)
  "trackers-crawl": { title: "Обход каталогов трекеров (раздачи)", requires: [], group: "kinogo" },
  "probes-inbox": { title: "Дорожки от серверов KinoGo: разбор очереди", requires: [], group: "kinogo" },
  "introdb-dump": { title: "Тайминги заставок: выгрузка IntroDB (introdb.app)", requires: [], group: "kinogo" },
};

export const GROUPS: Record<WorkerInfo["group"], string> = {
  catalog: "Каталог",
  tmdb: "TMDB",
  kinopoisk: "Кинопоиск",
  imdb: "IMDb",
  anime: "Аниме",
  alloha: "Alloha",
  sync: "Синхронизация",
  kinogo: "KinoGo",
  other: "Прочее",
};

export interface ProviderInfo {
  title: string;
  /** the key's field in providers.<name> (none: works without one) */
  key: string | null;
  /** the environment variable the key falls back to when kino.yml has no such field */
  env: string | null;
  /** the worker gate needs the key (scripts/kino_config.py PROVIDER_KEY_ENV); otherwise it is optional */
  required: boolean;
  hint: string;
}

export const PROVIDERS: Record<string, ProviderInfo> = {
  tmdb: { title: "TMDB", key: "api_key", env: "TMDB_API_KEY", required: true, hint: "Основа каталога: новые тайтлы, карточки, сезоны, люди. Ключ v3 из настроек аккаунта themoviedb.org." },
  kinopoisk: { title: "Кинопоиск", key: "api_key", env: "KP_API_KEY", required: true, hint: "Неофициальный API kinopoiskapiunofficial.tech: русские названия, рейтинги, факты, сборы." },
  omdb: { title: "OMDb", key: "api_key", env: "OMDB_API_KEY", required: true, hint: "Рейтинги Rotten Tomatoes и Metacritic." },
  alloha: { title: "Alloha", key: "token", env: "APBUGALL_TOKEN", required: true, hint: "Свежие релизы балансера, kp/IMDb ID по TMDB ID, озвучки. Без токена основной updater не запускается." },
  introdb: { title: "IntroDB", key: "api_keys", env: "INTRODB_API_KEYS", required: true, hint: "Тайминги заставок, рекапов и титров. Несколько ключей — через запятую." },
  anime: { title: "Аниме (Shikimori, MyAnimeList)", key: "mal_client_id", env: "MAL_CLIENT_ID", required: false, hint: "Client ID из myanimelist.net/apiconfig; Shikimori работает без ключа." },
  imdb: { title: "IMDb", key: null, env: null, required: false, hint: "Официальные датасеты и GraphQL, ключ не нужен." },
  skip: { title: "SkipDB и AniSkip", key: null, env: null, required: false, hint: "Тайминги из открытых дампов, ключ не нужен." },
};

/** The trackers our walk knows (kinogo/trackers): public ones need no account. */
export const TRACKERS: Record<string, { name: string; type: "public" | "semi-private" | "private" }> = {
  rutor: { name: "RuTor", type: "public" },
  megapeer: { name: "MegaPeer", type: "public" },
  bitru: { name: "Bitru", type: "public" },
  "noname-club": { name: "NoNaMe Club", type: "public" },
  selezen: { name: "SeleZen", type: "public" },
  rutracker: { name: "RuTracker.org", type: "semi-private" },
  kinozal: { name: "Kinozal", type: "semi-private" },
  lostfilm: { name: "LostFilm.tv", type: "semi-private" },
  tapochek: { name: "Tapochek", type: "semi-private" },
  teamhd: { name: "TeamHD", type: "private" },
  pornolab: { name: "PornoLab", type: "semi-private" },
  torrentby: { name: "Torrent.by", type: "public" },
  ultradox: { name: "Ultradox", type: "public" },
};

/** A tracker's account fields in kino.yml (trackers.sites.<id>): a login and a password, or a browser's cookie with that
 * browser's User-Agent (a site whose login wants a captcha: TeamHD, PornoLab's gate). */
export const TRACKER_ACCOUNT = ["username", "password", "cookie", "user_agent"] as const;
