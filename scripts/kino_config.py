#!/usr/bin/env python3
"""Единый файл конфигурации Kino API.

Файл `config/kino.yml` (или путь из ``KINO_CONFIG_FILE``) — основной источник
настроек. Он читается Python-воркерами, API и служебными скриптами. Если файла
нет, всё работает как раньше: значения берутся из переменных окружения.

Правила:

* значение из YAML переопределяет переменную окружения;
* если ключа в YAML нет, используется переменная окружения;
* ``${VAR}`` и ``${VAR:-default}`` подставляют значение из окружения;
* секции ``workers``, ``sources`` и ``providers`` раскладываются в привычные
  переменные (``KP_API_KEY``, ``CATALOG_SYNC_SOURCE_URL`` и т.д.);
* ``env`` — escape hatch для редких настроек, которые ещё не описаны
  структурно.

Модуль намеренно не печатает значения секретов.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, MutableMapping

try:  # PyYAML ставится в образы воркеров; на хосте может отсутствовать.
    import yaml
except ImportError:  # pragma: no cover - проверяется в тестах без зависимости
    yaml = None


CONFIG_VERSION = 1
DEFAULT_CONFIG_PATHS = (
    "config/kino.yml",
    "/app/config/kino.yml",
    "/etc/kino/kino.yml",
)
DEFAULT_ENV_PATHS = (
    "config/defaults.env",
    "/app/defaults.env",
    "/etc/kino/defaults.env",
)
SECRET_HINTS = ("password", "token", "secret", "api_key", "apikey", "key", "cookie")
PROVIDER_KEY_ENV: dict[str, tuple[str, ...]] = {
    "tmdb": ("TMDB_API_KEY",),
    "kinopoisk": ("KP_API_KEY", "KP_API_KEYS"),
    "omdb": ("OMDB_API_KEY",),
    "alloha": ("APBUGALL_TOKEN",),
    "introdb": ("INTRODB_API_KEYS",),
}

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


class KinoConfigError(RuntimeError):
    """Ошибка чтения или проверки конфигурации."""


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def find_config_path(explicit: str | os.PathLike[str] | None = None) -> Path | None:
    """Вернуть первый существующий файл конфигурации.

    Явный путь (аргумент или ``KINO_CONFIG_FILE``) имеет приоритет. Если он
    задан, но файла нет, возвращается ``None``: это позволяет использовать
    один и тот же compose с профилями, где конфиг не нужен.
    """

    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    env_path = os.environ.get("KINO_CONFIG_FILE")
    if env_path:
        candidates.append(Path(env_path).expanduser())
    candidates.extend(Path(value).expanduser() for value in DEFAULT_CONFIG_PATHS)
    candidates.append(_repo_root() / "config" / "kino.yml")

    seen: set[Path] = set()
    for candidate in candidates:
        resolved = candidate if candidate.is_absolute() else Path.cwd() / candidate
        resolved = resolved.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        if resolved.is_file():
            return resolved
    return None


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        values[key] = value.strip()
    return values


def find_defaults_path(explicit: str | os.PathLike[str] | None = None) -> Path | None:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    env_path = os.environ.get("KINO_DEFAULTS_FILE")
    if env_path:
        candidates.append(Path(env_path).expanduser())
    candidates.extend(Path(value).expanduser() for value in DEFAULT_ENV_PATHS)
    candidates.append(_repo_root() / "config" / "defaults.env")

    seen: set[Path] = set()
    for candidate in candidates:
        resolved = candidate if candidate.is_absolute() else Path.cwd() / candidate
        resolved = resolved.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        if resolved.is_file():
            return resolved
    return None


def load_defaults(
    path: str | os.PathLike[str] | None = None,
) -> dict[str, str]:
    """Значения по умолчанию для отсутствующих ключей.

    Файл не содержит секретов: пароли, токены и ключи в нём пустые.
    """

    resolved = find_defaults_path(path)
    if resolved is None:
        return {}
    try:
        return _parse_env_file(resolved)
    except OSError:
        return {}


def apply_defaults(
    target: MutableMapping[str, str] | None = None,
    explicitly_set: Iterable[str] = (),
) -> dict[str, str]:
    """Заполнить отсутствующие ENV значениями по умолчанию.

    Уже установленные переменные и ключи из YAML не перезаписываются.
    """

    environ: MutableMapping[str, str] = os.environ if target is None else target
    declared = set(explicitly_set)
    applied: dict[str, str] = {}
    for key, value in load_defaults().items():
        if key in declared or key in environ:
            continue
        environ[key] = value
        applied[key] = value
    return applied


def _expand_string(value: str, environ: Mapping[str, str], warnings: list[str]) -> str:
    def replace(match: re.Match[str]) -> str:
        name, default = match.group(1), match.group(2)
        current = environ.get(name)
        if current is not None and current != "":
            return current
        if default is not None:
            return default
        warnings.append(f"не задано значение для ${{{name}}}")
        return ""

    return _ENV_PATTERN.sub(replace, value)


def _expand(value: Any, environ: Mapping[str, str], warnings: list[str]) -> Any:
    if isinstance(value, str):
        return _expand_string(value, environ, warnings)
    if isinstance(value, list):
        return [_expand(item, environ, warnings) for item in value]
    if isinstance(value, dict):
        return {str(key): _expand(item, environ, warnings) for key, item in value.items()}
    return value


def _scalar(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = [_scalar(item) for item in value]
        return ",".join(part for part in parts if part is not None)
    return None


def _get(data: Mapping[str, Any], path: str, default: Any = None) -> Any:
    current: Any = data
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return default
        current = current[part]
    return current


def _put(env: dict[str, str], key: str, value: Any) -> None:
    scalar = _scalar(value)
    if scalar is not None:
        env[key] = scalar


# Соответствие «путь в YAML -> переменная окружения».  Список намеренно
# плоский: так его проще проверять и поддерживать.
ENV_MAP: dict[str, str] = {
    # app / API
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
    # database
    "database.host": "DB_HOST",
    "database.port": "DB_PORT",
    "database.user": "DB_USER",
    "database.password": "DB_PASSWORD",
    "database.name": "DB_NAME",
    "database.pool_max": "DB_POOL_MAX",
    # telegram
    "telegram.bot_token": "TELEGRAM_BOT_TOKEN",
    "telegram.bot_username": "TELEGRAM_BOT_USERNAME",
    "telegram.api_base": "TELEGRAM_API_BASE",
    "telegram.admin_telegram_ids": "ADMIN_TELEGRAM_IDS",
    "telegram.admin_usernames": "ADMIN_USERNAMES",
    # TMDB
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
    # Kinopoisk
    "providers.kinopoisk.api_key": "KP_API_KEY",
    "providers.kinopoisk.api_keys": "KP_API_KEYS",
    "providers.kinopoisk.base_url": "KP_API_BASE",
    "providers.kinopoisk.rps": "KP_RPS",
    "providers.kinopoisk.daily_limit": "KP_DAILY_LIMIT",
    "providers.kinopoisk.lazy_daily_limit": "KP_LAZY_DAILY_LIMIT",
    "providers.kinopoisk.lazy_per_ip_daily_limit": "KP_LAZY_PER_IP_DAILY_LIMIT",
    "providers.kinopoisk.background_limit": "KP_BACKGROUND_LIMIT",
    # OMDb
    "providers.omdb.api_key": "OMDB_API_KEY",
    "providers.omdb.base_url": "OMDB_API_BASE",
    "providers.omdb.lazy_daily_limit": "OMDB_LAZY_DAILY_LIMIT",
    "providers.omdb.cooldown_minutes": "OMDB_COOLDOWN_MINUTES",
    "providers.omdb.rate_limit_cooldown_hours": "OMDB_RATE_LIMIT_COOLDOWN_HOURS",
    # Alloha / Apbugall
    "providers.alloha.token": "APBUGALL_TOKEN",
    "providers.alloha.base_url": "APBUGALL_BASE",
    "providers.alloha.latest_url": "APBUGALL_LATEST_URL",
    "providers.alloha.details_url": "APBUGALL_DETAILS_URL",
    "providers.alloha.catalog_url": "APBUGALL_CATALOG_URL",
    "providers.alloha.lookup_days": "APBUGALL_LOOKUP_DAYS",
    "providers.alloha.lookup_batch_size": "APBUGALL_LOOKUP_BATCH_SIZE",
    "providers.alloha.full_scan_pages": "APBUGALL_FULL_SCAN_PAGES",
    # IntroDB
    "providers.introdb.api_keys": "INTRODB_API_KEYS",
    "providers.introdb.base_url": "INTRODB_API_BASE",
    "providers.introdb.app_api_base": "INTRODB_APP_API_BASE",
    "providers.introdb.rps": "INTRODB_RPS",
    "providers.introdb.batch_size": "INTRODB_BATCH_SIZE",
    "providers.introdb.worker": "ENABLE_INTRODB_WORKER",
    "providers.introdb.sync": "ENABLE_INTRODB_SYNC",
    # IMDb
    "providers.imdb.resolver": "ENABLE_IMDB_RESOLVER",
    "providers.imdb.dataset_base_url": "IMDB_DATASET_BASE_URL",
    "providers.imdb.graphql_url": "IMDB_GRAPHQL_URL",
    "providers.imdb.graphql_rps": "IMDB_GRAPHQL_RPS",
    "providers.imdb.report_dir": "IMDB_AUDIT_REPORT_DIR",
    # Anime
    "providers.anime.mal_client_id": "MAL_CLIENT_ID",
    "providers.anime.mal_api_base": "MAL_API_BASE",
    "providers.anime.shikimori_api_base": "SHIKIMORI_API_BASE",
    "providers.anime.worker_interval_seconds": "ANIME_WORKER_INTERVAL_SECONDS",
    "providers.anime.id_batch": "ANIME_ID_BATCH",
    "providers.anime.rating_batch": "ANIME_RATING_BATCH",
    "providers.anime.report_dir": "ANIME_WORKER_REPORT_DIR",
    # Skip providers
    "providers.skip.enabled": "ENABLE_SKIPDB",
    "providers.skip.api_sync": "ENABLE_SKIPDB_API_SYNC",
    "providers.skip.aniskip_dump": "ENABLE_ANISKIP_DUMP",
    "providers.skip.dump_url": "SKIPDB_DUMP_URL",
    "providers.skip.api_url": "SKIPDB_API_URL",
    "providers.skip.aniskip_dump_url": "ANISKIP_DUMP_URL",
    # Catalog sync
    "sources.catalog_sync.enabled": "CATALOG_SYNC_ENABLED",
    "sources.catalog_sync.role": "CATALOG_SYNC_ROLE",
    "sources.catalog_sync.export_enabled": "CATALOG_SYNC_EXPORT_ENABLED",
    "sources.catalog_sync.import_enabled": "CATALOG_SYNC_IMPORT_ENABLED",
    "sources.catalog_sync.server_enabled": "CATALOG_SYNC_SERVER_ENABLED",
    "sources.catalog_sync.export_dir": "CATALOG_SYNC_EXPORT_DIR",
    "sources.catalog_sync.export_key": "CATALOG_SYNC_EXPORT_KEY",
    "sources.catalog_sync.export_key_prev": "CATALOG_SYNC_EXPORT_KEY_PREV",
    "sources.catalog_sync.source_url": "CATALOG_SYNC_SOURCE_URL",
    "sources.catalog_sync.source_key": "CATALOG_SYNC_SOURCE_KEY",
    "sources.catalog_sync.base_date": "CATALOG_SYNC_BASE_DATE",
    "sources.catalog_sync.base_seq": "CATALOG_SYNC_BASE_SEQ",
    "sources.catalog_sync.base_source_id": "CATALOG_SYNC_BASE_SOURCE_ID",
    "sources.catalog_sync.max_gap_hours": "CATALOG_SYNC_MAX_GAP_HOURS",
    "sources.catalog_sync.mirror_enabled": "CATALOG_SYNC_MIRROR_ENABLED",
    "sources.catalog_sync.import_interval_minutes": "CATALOG_SYNC_IMPORT_INTERVAL_MINUTES",
    "sources.catalog_sync.fetch_interval_seconds": "CATALOG_SYNC_FETCH_INTERVAL_SECONDS",
    "sources.catalog_sync.export_run_at": "CATALOG_SYNC_EXPORT_RUN_AT",
    "sources.catalog_sync.timezone": "CATALOG_SYNC_TIMEZONE",
    "sources.catalog_sync.tables": "CATALOG_SYNC_TABLES",
    "sources.catalog_sync.table_policies": "CATALOG_SYNC_TABLE_POLICIES",
    "sources.catalog_sync.excluded_columns": "CATALOG_SYNC_EXCLUDED_COLUMNS",
    "sources.catalog_sync.batch_size": "CATALOG_SYNC_BATCH_SIZE",
    "sources.catalog_sync.max_file_bytes": "CATALOG_SYNC_MAX_FILE_BYTES",
    "sources.catalog_sync.retention_days": "CATALOG_SYNC_RETENTION_DAYS",
    "sources.catalog_sync.retry_minutes": "CATALOG_SYNC_RETRY_MINUTES",
    "sources.catalog_sync.max_retries": "CATALOG_SYNC_MAX_RETRIES",
    # Legacy sync
    "sources.legacy_sync.enabled": "SYNC_ENABLED",
    "sources.legacy_sync.server_enabled": "SYNC_SERVER_ENABLED",
    "sources.legacy_sync.api_key": "SYNC_API_KEY",
    "sources.legacy_sync.target_url": "SYNC_TARGET_URL",
    "sources.legacy_sync.tables": "SYNC_TABLES",
    "sources.legacy_sync.timeout_seconds": "SYNC_TIMEOUT_SECONDS",
    "sources.legacy_sync.batch_size": "SYNC_BATCH_SIZE",
    # Public dump
    "public_dump.enabled": "PUBLIC_DUMP_ENABLED",
    "public_dump.interval_days": "PUBLIC_DUMP_INTERVAL_DAYS",
    "public_dump.retry_hours": "PUBLIC_DUMP_RETRY_HOURS",
    "public_dump.run_at": "PUBLIC_DUMP_RUN_AT",
    "public_dump.timezone": "PUBLIC_DUMP_TIMEZONE",
    "public_dump.dir": "PUBLIC_DUMP_DIR",
    "public_dump.tables": "PUBLIC_DUMP_TABLES",
    "public_dump.remote_user": "PUBLIC_DUMP_REMOTE_USER",
    "public_dump.remote_host": "PUBLIC_DUMP_REMOTE_HOST",
    "public_dump.remote_dir": "PUBLIC_DUMP_REMOTE_DIR",
    "public_dump.remote_staging": "PUBLIC_DUMP_REMOTE_STAGING",
    "public_dump.retention_count": "PUBLIC_DUMP_RETENTION_COUNT",
    "public_dump.keep_local": "PUBLIC_DUMP_KEEP_LOCAL",
    "public_dump.url": "PUBLIC_DUMP_URL",
    "public_dump.manifest_url": "PUBLIC_DUMP_MANIFEST_URL",
    "public_dump.updates_url": "PUBLIC_DUMP_UPDATES_URL",
    # Maintenance
    "maintenance.enabled": "MAINTENANCE_ENABLED",
    "maintenance.run_at": "MAINTENANCE_RUN_AT",
    "maintenance.timezone": "MAINTENANCE_TIMEZONE",
    "maintenance.backup_retention_days": "BACKUP_RETENTION_DAYS",
    "maintenance.backup_retention_count": "BACKUP_RETENTION_COUNT",
    "maintenance.backup_interval_days": "BACKUP_INTERVAL_DAYS",
}


@dataclass
class KinoConfig:
    """Разобранный конфиг и его производные значения."""

    path: Path
    data: dict[str, Any]
    mtime: float
    warnings: list[str] = field(default_factory=list)

    @property
    def version(self) -> int | None:
        value = self.data.get("version")
        return value if isinstance(value, int) else None

    def section(self, name: str) -> Mapping[str, Any]:
        value = self.data.get(name)
        return value if isinstance(value, Mapping) else {}

    def service_env(self) -> dict[str, str]:
        """Переменные окружения, общие для API и воркеров."""

        env: dict[str, str] = {}
        for path, key in ENV_MAP.items():
            _put(env, key, _get(self.data, path))

        # DATABASE_URL — основной формат для app и telegram-bot.
        host = env.get("DB_HOST")
        name = env.get("DB_NAME")
        user = env.get("DB_USER")
        password = env.get("DB_PASSWORD")
        port = env.get("DB_PORT", "5432")
        if host and name and user is not None:
            from urllib.parse import quote

            auth = quote(user, safe="")
            if password:
                auth += ":" + quote(password, safe="")
            env["DATABASE_URL"] = f"postgresql://{auth}@{host}:{port}/{name}"

        raw_env = self.data.get("env")
        if isinstance(raw_env, Mapping):
            for key, value in raw_env.items():
                _put(env, str(key), value)
        return env

    def apply_service_env(self, environ: Mapping[str, str] | None = None) -> None:
        """Записать значения конфига в ``os.environ``.

        YAML имеет приоритет над уже установленными переменными. Это позволяет
        начать с частичного конфига: незаполненные ключи продолжат работать из
        ``.env``.
        """

        target = os.environ if environ is None else environ
        for key, value in self.service_env().items():
            target[key] = value

    def enabled_provider(self, name: str) -> bool:
        providers = self.section("providers")
        provider = providers.get(name)
        if not isinstance(provider, Mapping):
            return True
        return bool(provider.get("enabled", True))

    def worker_config(self, job: str) -> Mapping[str, Any]:
        workers = self.section("workers")
        value = workers.get(job)
        return value if isinstance(value, Mapping) else {}

    def worker_defaults(self) -> Mapping[str, Any]:
        workers = self.section("workers")
        value = workers.get("defaults")
        return value if isinstance(value, Mapping) else {}


def _load_yaml(path: Path, environ: Mapping[str, str]) -> KinoConfig:
    if yaml is None:
        raise KinoConfigError(
            "для чтения kino.yml нужен PyYAML: pip install pyyaml"
        )
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise KinoConfigError(f"не удалось прочитать {path}: {error}") from error
    try:
        raw = yaml.safe_load(text)
    except Exception as error:  # noqa: BLE001 - YAML-парсер сообщает своё
        raise KinoConfigError(f"ошибка YAML в {path}: {error}") from error
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise KinoConfigError(f"{path}: корень файла должен быть объектом")
    if raw.get("version") not in (None, CONFIG_VERSION):
        raise KinoConfigError(
            f"{path}: поддерживается version={CONFIG_VERSION}, получено {raw.get('version')!r}"
        )
    warnings: list[str] = []
    expanded = _expand(raw, environ, warnings)
    if not isinstance(expanded, dict):
        raise KinoConfigError(f"{path}: корень файла должен быть объектом")
    return KinoConfig(path=path, data=expanded, mtime=path.stat().st_mtime, warnings=warnings)


def load_config(
    path: str | os.PathLike[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> KinoConfig | None:
    """Загрузить конфиг. ``None`` означает, что файла нет (режим совместимости)."""

    resolved = find_config_path(path)
    if resolved is None:
        return None
    return _load_yaml(resolved, os.environ if environ is None else environ)


_current: KinoConfig | None = None
_current_loaded = False
_yaml_previous: dict[str, str | None] = {}


def _restore_yaml_keys(target: MutableMapping[str, str], keep: set[str]) -> None:
    for key in list(_yaml_previous):
        if key in keep:
            continue
        previous = _yaml_previous.pop(key)
        if previous is None:
            target.pop(key, None)
        else:
            target[key] = previous


def _apply_yaml_env(config: KinoConfig, target: MutableMapping[str, str]) -> None:
    explicit = config.service_env()
    if target is os.environ:
        _restore_yaml_keys(target, set(explicit))
        apply_defaults(target, explicitly_set=explicit.keys())
        for key, value in explicit.items():
            if key not in _yaml_previous:
                _yaml_previous[key] = target.get(key)
            target[key] = value
    else:
        apply_defaults(target, explicitly_set=explicit.keys())
        config.apply_service_env(target)


def _clear_yaml_env(target: MutableMapping[str, str]) -> None:
    if target is os.environ:
        _restore_yaml_keys(target, set())
    apply_defaults(target)


def current_config() -> KinoConfig | None:
    return _current


def reset_for_tests() -> None:
    """Сбросить кэш между тестами (не используется в runtime)."""

    global _current, _current_loaded
    _current = None
    _current_loaded = False
    _yaml_previous.clear()


def load_into_env(
    path: str | os.PathLike[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> KinoConfig | None:
    """Загрузить конфиг и применить его к окружению процесса."""

    global _current, _current_loaded
    target: MutableMapping[str, str] = os.environ if environ is None else environ  # type: ignore[assignment]
    defaults = load_defaults()
    expanded_env = dict(defaults)
    expanded_env.update(target)
    config = load_config(path, environ=expanded_env)
    if config is not None:
        _apply_yaml_env(config, target)
    else:
        _clear_yaml_env(target)
    _current = config
    _current_loaded = True
    if config is not None and os.environ.get("KINO_CONFIG_VERBOSE", "").lower() in {"1", "true", "yes"}:
        print(
            f"[kino-config] loaded {config.path} ({len(config.service_env())} keys)",
            file=sys.stderr,
        )
    return config


def reload_if_changed() -> bool:
    """Перечитать файл, если он изменился. Возвращает ``True`` при перезагрузке."""

    global _current
    if _current is None:
        return False
    try:
        mtime = _current.path.stat().st_mtime
    except OSError:
        _clear_yaml_env(os.environ)
        _current = None
        return True
    if mtime == _current.mtime:
        return False
    config = _load_yaml(_current.path, os.environ)
    _apply_yaml_env(config, os.environ)
    _current = config
    return True


def parse_duration_seconds(value: Any) -> int | None:
    """Разобрать ``30s``, ``15m``, ``6h``, ``2d`` или число секунд."""

    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return max(1, int(value))
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"\s*(\d+)\s*([smhd]?)\s*", value)
    if not match:
        return None
    amount = int(match.group(1))
    unit = match.group(2) or "s"
    multiplier = {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
    return max(1, amount * multiplier)


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def _real_value(value: Any) -> bool:
    text = str(value).strip() if value is not None else ""
    if not text:
        return False
    lowered = text.lower()
    if "replace-with" in lowered or "change-me" in lowered or lowered.startswith("your_"):
        return False
    return True


def _real_env_value(name: str, extra: Mapping[str, Any] | None = None) -> bool:
    if extra is not None and name in extra:
        return _real_value(extra.get(name))
    return _real_value(os.environ.get(name, ""))


def worker_state(config: KinoConfig | None, job: Mapping[str, Any]) -> dict[str, Any]:
    """Собрать состояние воркера для supervisor-а.

    ``job`` — запись из ``worker_jobs.JOBS`` (обычный dict).  Возвращает
    ``enabled``, ``requires_ok``, ``reason``, ``env`` (переопределения) и
    ``fingerprint`` для обнаружения изменений.
    """

    name = str(job["name"])
    workers = config.section("workers") if config is not None else {}
    block_present = name in workers
    default_env_name = job.get("default_enabled_env")

    if config is not None:
        # При наличии kino.yml воркеры включаются только явно: отсутствующий
        # блок считается выключенным.
        default_enabled = block_present
    elif default_env_name:
        default_enabled = _as_bool(os.environ.get(str(default_env_name)), False)
    else:
        default_enabled = True

    cfg = config.worker_config(name) if config else {}
    defaults = config.worker_defaults() if config else {}
    enabled = _as_bool(cfg.get("enabled"), default_enabled)
    raw_job_env = cfg.get("env")
    job_env: Mapping[str, Any] = raw_job_env if isinstance(raw_job_env, Mapping) else {}

    requires = tuple(job.get("requires") or ())
    requires_ok = True
    missing: list[str] = []
    for provider in requires:
        provider = str(provider)
        if config is not None and not config.enabled_provider(provider):
            requires_ok = False
            missing.append(provider)
            continue
        key_names = PROVIDER_KEY_ENV.get(provider, ())
        if key_names and not any(_real_env_value(key, job_env) for key in key_names):
            requires_ok = False
            missing.append(f"{provider} key ({' / '.join(key_names)})")

    source_ok = True
    source_reason = ""
    source_name = job.get("source")
    if source_name:
        source_section: Mapping[str, Any] | None = None
        if config is not None:
            candidate = config.section("sources").get(str(source_name))
            if isinstance(candidate, Mapping):
                source_section = candidate
        if source_section is not None:
            source_enabled = _as_bool(source_section.get("enabled"), True)
            role = source_section.get("role")
        else:
            env_prefix = str(source_name).upper()
            source_enabled = _as_bool(os.environ.get(f"{env_prefix}_ENABLED"), False)
            role = os.environ.get(f"{env_prefix}_ROLE")
        if not source_enabled:
            source_ok = False
            source_reason = f"source disabled: {source_name}"
        source_roles = job.get("source_roles") or ()
        if source_roles and role is not None and str(role) not in {str(item) for item in source_roles}:
            source_ok = False
            source_reason = f"source role is {role}, expected {'/'.join(str(item) for item in source_roles)}"

    flag_name = job.get("requires_env_true")
    if flag_name and not _as_bool(os.environ.get(str(flag_name)), False):
        requires_ok = False
        missing.append(str(flag_name))

    overrides: dict[str, str] = {}
    job_env = cfg.get("env")
    if isinstance(job_env, Mapping):
        for key, value in job_env.items():
            _put(overrides, str(key), value)

    options = job.get("options") or {}
    for friendly, env_name in options.items():
        if friendly in cfg:
            _put(overrides, str(env_name), cfg.get(friendly))

    schedule = cfg.get("schedule", defaults.get("schedule"))
    if schedule is not None and job.get("run_at_env"):
        _put(overrides, str(job["run_at_env"]), schedule)

    timezone = cfg.get("timezone", defaults.get("timezone"))
    if timezone is None and config is not None:
        timezone = config.data.get("timezone")
    if timezone is not None and job.get("timezone_env"):
        _put(overrides, str(job["timezone_env"]), timezone)

    if "weekday" in cfg and job.get("weekday_env"):
        _put(overrides, str(job["weekday_env"]), cfg.get("weekday"))

    if "retry_minutes" in cfg and job.get("retry_env"):
        _put(overrides, str(job["retry_env"]), cfg.get("retry_minutes"))

    every = cfg.get("every")
    if every is not None and job.get("interval_env"):
        seconds = parse_duration_seconds(every)
        if seconds is None:
            raise KinoConfigError(
                f"workers.{name}.every: ожидается 30s/15m/6h/2d, получено {every!r}"
            )
        if job.get("interval_unit") == "minutes":
            seconds = max(1, round(seconds / 60))
        _put(overrides, str(job["interval_env"]), seconds)

    service_env = config.service_env() if config else {}
    fingerprint_source = json.dumps(
        {
            "job": name,
            "enabled": enabled,
            "requires_ok": requires_ok,
            "source_ok": source_ok,
            "overrides": overrides,
            "service_env": service_env,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    fingerprint = hashlib.sha256(fingerprint_source.encode("utf-8")).hexdigest()

    reason = ""
    if not enabled:
        reason = "disabled in config"
    elif not requires_ok:
        reason = "required setting disabled: " + ", ".join(missing)
    elif not source_ok:
        reason = source_reason

    return {
        "enabled": enabled and requires_ok and source_ok,
        "configured_enabled": enabled,
        "requires_ok": requires_ok,
        "source_ok": source_ok,
        "reason": reason,
        "env": overrides,
        "fingerprint": fingerprint,
    }


def validate_config(config: KinoConfig, job_names: Iterable[str] | None = None) -> tuple[list[str], list[str]]:
    """Проверить структуру. Возвращает ``(errors, warnings)``."""

    errors: list[str] = []
    warnings = list(config.warnings)

    if config.version not in (None, CONFIG_VERSION):
        errors.append(f"version: ожидается {CONFIG_VERSION}")

    database = config.section("database")
    if database:
        for key in ("host", "user", "name"):
            if not _scalar(database.get(key)):
                errors.append(f"database.{key}: обязательное значение")
        if _scalar(database.get("password")) in (None, ""):
            warnings.append("database.password: пустое значение")

    providers = config.section("providers")
    if not isinstance(providers, Mapping):
        errors.append("providers: должен быть объектом")
        providers = {}

    for name, provider in providers.items():
        if name in {"skip"} or not isinstance(provider, Mapping):
            continue
        if not _as_bool(provider.get("enabled"), True):
            continue
        if name == "anime":
            continue
        key_name = {
            "tmdb": "api_key",
            "kinopoisk": "api_key",
            "omdb": "api_key",
            "alloha": "token",
            "introdb": "api_keys",
            "imdb": None,
        }.get(str(name))
        if key_name and not _scalar(provider.get(key_name)):
            warnings.append(f"providers.{name}.{key_name}: пусто при enabled=true")

    workers = config.section("workers")
    if isinstance(workers, Mapping) and job_names is not None:
        known = set(job_names) | {"defaults"}
        for name in workers:
            if str(name) not in known:
                warnings.append(f"workers.{name}: неизвестный воркер (будет проигнорирован)")
        for name, value in workers.items():
            if name == "defaults":
                continue
            if not isinstance(value, Mapping):
                errors.append(f"workers.{name}: должен быть объектом")
                continue
            if "enabled" in value and not isinstance(value["enabled"], bool):
                errors.append(f"workers.{name}.enabled: ожидается true/false")
            if "schedule" in value and not isinstance(value["schedule"], (str, list)):
                errors.append(f"workers.{name}.schedule: ожидается строка или список")
            if "every" in value and parse_duration_seconds(value["every"]) is None:
                errors.append(f"workers.{name}.every: ожидается 30s/15m/6h/2d")
            if "env" in value and not isinstance(value["env"], Mapping):
                errors.append(f"workers.{name}.env: должен быть объектом")

    return errors, warnings


def _print_check(config: KinoConfig | None, errors: list[str], warnings: list[str]) -> int:
    if config is None:
        print("config: файл не найден — используются ENV и config/defaults.env")
        return 0 if not errors else 1
    print(f"config: {config.path}")
    enabled_providers = [
        name
        for name, value in config.section("providers").items()
        if isinstance(value, Mapping) and _as_bool(value.get("enabled"), True)
    ]
    print(f"providers enabled: {', '.join(enabled_providers) or '-'}")
    workers = config.section("workers")
    enabled_workers = [
        name
        for name, value in workers.items()
        if name != "defaults" and isinstance(value, Mapping) and _as_bool(value.get("enabled"), True)
    ]
    print(f"workers enabled: {', '.join(enabled_workers) or '-'}")
    for warning in warnings:
        print(f"warning: {warning}")
    for error in errors:
        print(f"error: {error}", file=sys.stderr)
    return 0 if not errors else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Kino API config")
    parser.add_argument("--check", action="store_true", help="проверить файл и выйти")
    parser.add_argument("--path", help="путь к kino.yml")
    args = parser.parse_args(argv)

    try:
        config = load_config(args.path)
    except KinoConfigError as error:
        print(f"config: {error}", file=sys.stderr)
        return 1

    if args.check:
        if config is None:
            return _print_check(None, [], [])
        from worker_jobs import JOBS  # локальный импорт, чтобы не тянуть supervisor

        errors, warnings = validate_config(config, JOBS)
        return _print_check(config, errors, warnings)

    if config is None:
        print("config: файл не найден — используются ENV и config/defaults.env")
        return 0
    print(f"config: {config.path}")
    print(f"keys: {len(config.service_env())}")
    for warning in config.warnings:
        print(f"warning: {warning}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
