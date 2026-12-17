# Конфигурация

## Файл конфигурации (рекомендуется)

Все основные настройки хранятся в `config/kino.yml`: база, провайдеры,
источники, воркеры и расписания. API и воркеры читают файл автоматически.
В Git попадает только пример `config/kino.example.yml`.

```bash
cp config/kino.example.yml config/kino.yml
chmod 640 config/kino.yml
sudo chgrp "${WORKER_GID:-1000}" config/kino.yml
```

В compose из репозитория доступ к файлу уже настроен. Для своего compose
смонтируйте его в `/app/config/kino.yml:ro`.

Реальный `config/kino.yml` не коммитится и исключён из Docker-контекста.
Никогда не публикуйте его: в нём могут быть ключи провайдеров, токены и
пароли. Для публикации и помощи используйте только `kino.example.yml` с
placeholder-значениями. Путь по умолчанию — `config/kino.yml` (в контейнерах
`/app/config/kino.yml`); переопределить его можно переменной
`KINO_CONFIG_FILE`.

### Приоритет значений

1. ключ, указанный в `config/kino.yml`;
2. переменная окружения из `.env`;
3. `config/defaults.env` — безопасные значения по умолчанию;
4. встроенное значение в коде.

Если строки или блока в `kino.yml` нет, берётся ENV, затем значение из
`config/defaults.env`. Секреты в defaults пустые: пароли, токены и ключи
нужно задать явно. `defaults.env` не является runtime-конфигом и не содержит
секретов.

Обратная совместимость сохранена: `.env` работает, если файла нет или в нём
не указан ключ. Переносить настройки можно постепенно. Секреты можно писать в
YAML или подставлять из окружения:

```yaml
database:
  password: "${DB_PASSWORD}"
providers:
  tmdb:
    api_key: "${TMDB_API_KEY}"
```

Поддерживаются `${VAR}` и `${VAR:-default}`. Значения из YAML имеют приоритет
над ENV.

### Что уже описано

| Секция | Что настраивает |
| --- | --- |
| `app` | публичный URL, мастер-ключи, лимиты, cookie, lazy cache |
| `telegram` | бот, username, администраторы |
| `database` | host, port, user, password, name, pool |
| `providers` | TMDB, Kinopoisk, OMDb, Alloha, IntroDB, IMDb, anime, skip |
| `sources` | catalog sync, legacy sync |
| `maintenance` | расписание очистки и резервных копий |
| `public_dump` | публичный установочный дамп |
| `workers` | включение, расписание, часовой пояс и опции каждого воркера |
| `env` | escape hatch для настроек, которых пока нет в структурных секциях |
| `config/defaults.env` | безопасные значения для отсутствующих ключей; секреты пустые |

`providers.*.enabled` выключает провайдера и зависимые воркеры.
`workers.*.enabled` выключает конкретный воркер. Если `config/kino.yml`
существует, воркеры включаются только явно: отсутствующий блок выключен.
Воркер с обязательным провайдером не запускается без ключа провайдера.

Реплики API (`APP_REPLICAS`), порты и bind-адреса указываются только в
`.env` или `docker-compose.yml`; в `config/kino.yml` их нет.

Пример фрагмента:

```yaml
version: 1
timezone: Europe/Minsk

providers:
  kinopoisk:
    enabled: true
    api_key: "${KP_API_KEY}"
    daily_limit: 30000

workers:
  kp-audit-worker:
    enabled: true
    schedule: "04:00"
    limit: 10000
    rps: 50
  kp-stills-sync:
    enabled: false
  metadata-worker:
    enabled: true
    version: 2
  tmdb-links-pages:
    enabled: true
    schedule: "11:00"
    missing_limit: 5000
    backfill_missing: true
  tmdb-collections:
    enabled: true
    schedule: "12:30"
    limit: 5000
    rps: 10
    recheck_days: 30
  catalog-sync-import:
    enabled: true
    every: 60m
```

Полный список полей с комментариями — в
[`config/kino.example.yml`](../config/kino.example.yml).

### Что применяется автоматически

| Изменение в `config/kino.yml` | Как применяется |
| --- | --- |
| `workers.*.enabled`, `schedule`, `every`, `timezone`, `weekday`, опции и `env` | Supervisor воркера перечитывает файл каждые 10–15 секунд; контейнер пересоздавать не нужно |
| `providers.*`, `sources.catalog_sync.*`, `sources.legacy_sync.*` | Воркеры получают новые значения при следующем запуске/перезапуске дочернего процесса; API — в течение ~10 секунд |
| `app.api.*`, `app.public_url`, `telegram.*`, лимиты, ключи провайдеров для lazy enrichment | API перечитывает файл каждые 10 секунд; пересоздание app не требуется |
| `database.*` | Требуется пересоздание `app` и воркеров: пул подключений создаётся при старте. Пароль/пользователь/имя на существующем томе PostgreSQL меняются через SQL |
| порты, bind-адреса, volume, версия образа | Только `docker-compose.yml` и пересоздание сервиса |

Некоторые модульные флаги API (`ENABLE_SKIPDB`, `ENABLE_IMDB_RESOLVER`,
`LAZY_CACHE_ENABLED`) читаются при инициализации модуля. Для их смены
пересоздайте `app`; остальные ключи и лимиты применяются на лету.

### Проверка

```bash
python3 -m pip install pyyaml
python3 scripts/kino_config.py --check
```

Команда проверяет YAML, типы, обязательные поля, воркеры и провайдеров.
Секреты не печатаются.

### Миграция с .env

1. Скопируйте `config/kino.example.yml` в `config/kino.yml`.
2. Заполните `database`, `providers`, `sources` и `workers`. Можно перенести
   только часть: остальные ключи продолжат работать из `.env`.
3. Оставьте в `.env` `POSTGRES_*`, порты, bind-адреса и всё, что нужно
   Compose до запуска контейнеров.
4. Выполните `python3 scripts/kino_config.py --check` и пересоздайте
   контейнеры, чтобы они получили новый volume `./config`.
5. После проверки удалите из `.env` перенесённые ключи. Если ключ остался в
   обоих местах, побеждает YAML, но дублирование усложняет поддержку.

Обратная совместимость не требует немедленной миграции: без
`config/kino.yml` всё работает по-старому.

## Переменные окружения (совместимый режим)

`.env` остаётся поддержанным и используется как fallback. Полный список
переменных с комментариями находится в [`.env.example`](../.env.example).
Ниже описаны основные группы.

`docker-compose.example.yml` не содержит секретов и fallback-значений: если
обязательная переменная не задана, соответствующий сервис завершится с
ошибкой. После изменения `.env` пересоздайте затронутые контейнеры:
`docker restart` не применяет новый `env_file`. Какие переменные требуют
пересоздания app, воркера, nginx или базы — в [operations.md](operations.md).

## Основные параметры

| Переменная | Значение по умолчанию | Назначение |
| --- | --- | --- |
| `DB_HOST` | `localhost` | Хост PostgreSQL для воркеров и утилит |
| `DB_PORT` | `5432` | Порт PostgreSQL |
| `DB_USER` | `postgres` | Пользователь базы |
| `DB_PASSWORD` | — | Пароль базы; замените |
| `DB_NAME` | `movies` | Имя базы |
| `DB_BIND_ADDRESS` | `127.0.0.1` | Адрес публикации порта PostgreSQL |
| `DATABASE_URL` | — | Строка подключения для `maintenance` и `public-dump` |
| `DB_POOL_MAX` | `16` | Пул подключений на реплику API |
| `APP_PORT` | `3000` | Порт для внешних скриптов; контейнер `app` слушает `3000` |
| `APP_BIND_ADDRESS` | `127.0.0.1` | Адрес публикации nginx |
| `NGINX_HTTP_PORT` | `3000` | Порт nginx на хосте |
| `APP_REPLICAS` | `2` | Количество реплик API |
| `WORKER_UID` / `WORKER_GID` | `1000` | UID/GID для воркеров; должны иметь доступ к `backups`, `data`, `public-dumps`, `catalog-sync-exports` и `audit` |
| `RUN_MIGRATIONS_ON_START` | `true` | Применять миграции из образа при старте |
| `PUBLIC_BASE_URL` | `https://example.com` | Адрес, по которому доступен API; `example.com` — placeholder |
| `NODE_ENV` | `production` | Режим Node.js |
| `LOG_LEVEL` | `INFO` | Уровень логирования Python-воркеров |

`https://example.com` — только placeholder. Укажите адрес, по которому доступен API: `https://domain` или `http://IP:PORT` (для HTTP включите `ALLOW_INSECURE_HTTP=true`). `robots.txt`, `sitemap.xml` и основные metadata читаются из `PUBLIC_BASE_URL` в runtime; пересборка для своего домена не требуется.

`DATABASE_URL` должен указывать на ту же базу, что и `DB_*`. В Compose для `app`, `maintenance` и `public-dump` строка подключения формируется автоматически; Python-воркеры используют `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`, `DB_NAME`.

`DB_POOL_MAX` умножается на число реплик API. Убедитесь, что суммарное число подключений не превышает `max_connections` PostgreSQL.

## Авторизация и доступ

| Переменная | Значение по умолчанию | Назначение |
| --- | --- | --- |
| `API_KEYS` | — | Мастер-ключи через запятую |
| `DISABLE_API_AUTH` | `false` | Отключение проверки ключей для обычных API и админ-маршрутов; только для локальной среды |
| `COOKIE_SECURE` | `true` | Cookie сессии только по HTTPS |
| `ALLOW_INSECURE_HTTP` | `false` | Разрешить HTTP в production |
| `API_RATE_LIMIT_PER_SECOND` | `8` | Базовый лимит запросов на IP в секунду |
| `IP_RATE_LIMIT_BURST` | `2` | Кратковременный burst |
| `IP_AUTO_BAN_AFTER` | `200` | Число превышений лимита до блокировки IP |
| `IP_AUTO_BAN_WINDOW_MINUTES` | `10` | Окно подсчёта превышений |
| `IP_AUTO_BAN_MINUTES` | `30` | Длительность блокировки IP |
| `TELEGRAM_BOT_USERNAME` | `your_bot_username` | Имя бота без `@` |
| `TELEGRAM_BOT_TOKEN` | — | Токен бота |
| `ADMIN_TELEGRAM_IDS` | — | Telegram ID администраторов через запятую |
| `ADMIN_USERNAMES` | — | Не действует: администраторы задаются только по Telegram ID |

Мастер-ключи дают полный доступ к обычным методам API и административным маршрутам. Пользовательские ключи выпускаются в личном кабинете и хранятся в базе в виде хеша.

`ADMIN_TELEGRAM_IDS` — единственный источник веб-админки (`/account`, `/admin/ips`).

`TELEGRAM_BOT_TOKEN` и `TELEGRAM_BOT_USERNAME` читаются в runtime. После изменения `.env` пересоздайте `telegram-bot` (и `app`, если менялся username или списки админов): `docker restart` не применяет новый `env_file`. Пересборка образа не требуется.

В production используйте:

```dotenv
PUBLIC_BASE_URL=https://example.com
COOKIE_SECURE=true
ALLOW_INSECURE_HTTP=false
DISABLE_API_AUTH=false
```

`DISABLE_API_AUTH=true` и `ALLOW_INSECURE_HTTP=true` допустимы только в локальной среде.

## Провайдеры

| Переменная | Назначение |
| --- | --- |
| `TMDB_API_KEY` | Ключ TMDB |
| `TMDB_API_BASE` | Базовый URL TMDB; можно указать прокси-совместимый адрес |
| `TMDB_PROXY` | HTTP-прокси для TMDB; пусто — без прокси |
| `TMDB_LINKS_MISSING_LIMIT` | Сколько отсутствующих `title_tmdb_links` добирать за запуск (по умолчанию `5000`) |
| `TMDB_LINKS_BACKFILL_MISSING` | Добирать отсутствующие TMDB-связи для популярных тайтлов (по умолчанию `true`) |
| `TMDB_COLLECTION_CACHE_TTL_SECONDS` | TTL ленивого кэша динамических списков TMDB в `api_response_cache` (по умолчанию `21600`) |
| `TMDB_COLLECTIONS_LIMIT` | Лимит коллекций TMDB за запуск `tmdb-collections` (по умолчанию `5000`) |
| `TMDB_COLLECTIONS_RPS` | Лимит запросов TMDB для `tmdb-collections` (по умолчанию `10`) |
| `TMDB_COLLECTIONS_RECHECK_DAYS` | Через сколько дней перепроверять сохранённые франшизы (по умолчанию `30`) |
| `KP_API_KEY` | Ключ Кинопоиска для основных воркеров |
| `KP_API_KEYS` | Пул ключей для отдельных задач; через запятую |
| `KP_API_BASE` | Базовый URL Кинопоиска |
| `KP_RPS` | Лимит запросов Кинопоиска в секунду |
| `KP_DAILY_LIMIT` | Дневной лимит Кинопоиска; `0` — без лимита |
| `KP_LAZY_DAILY_LIMIT` | Сколько запросов персон к Кинопоиску за сутки может сделать само API (по умолчанию 3000); персоны, которых нет в каталоге, у Кинопоиска не запрашиваются |
| `KP_LAZY_PER_IP_DAILY_LIMIT` | То же на один адрес за сутки (по умолчанию 300) |
| `KP_BACKGROUND_LIMIT` | Порог, после которого фоновые воркеры останавливаются |
| `OMDB_API_KEY` | Ключ OMDb |
| `OMDB_API_BASE` | Базовый URL OMDb; по умолчанию `https://www.omdbapi.com` |
| `OMDB_LAZY_DAILY_LIMIT` | Дневной лимит OMDb для ленивого обогащения |
| `OMDB_COOLDOWN_MINUTES` | Пауза после исчерпания квоты OMDb |
| `INTRODB_API_KEYS` | Ключи IntroDB через запятую |
| `INTRODB_API_BASE` | Базовый URL TheIntroDB |
| `INTRODB_APP_API_BASE` | Базовый URL IntroDB |
| `MAL_CLIENT_ID` | Client ID MyAnimeList |
| `APBUGALL_TOKEN` | Токен Apbugall |

Пустые ключи отключают интеграцию, но при `LAZY_CACHE_ENABLED=true` в production отсутствие `KP_API_KEY` или `INTRODB_API_KEYS` считается ошибкой конфигурации. Если ключей нет, установите `LAZY_CACHE_ENABLED=false`; остальной API работает без ленивого обогащения.

## Ленивое обогащение

| Переменная | Значение по умолчанию | Назначение |
| --- | --- | --- |
| `LAZY_CACHE_ENABLED` | `false` | Включить обогащение при запросе |
| `LAZY_CACHE_TIMEOUT_MS` | `15000` | Общий таймаут |
| `LAZY_ENRICH_TIMEOUT_MS` | `2000` | Таймаут одного провайдера |
| `OMDB_RATE_LIMIT_COOLDOWN_HOURS` | `24` | Пауза после rate limit OMDb |

Если провайдер не ответил вовремя, API возвращает сохранённые данные. Ошибка провайдера не должна превращаться в ошибку всего запроса.

## Расписания и часовые пояса

Все расписания задаются в формате `HH:MM` и применяются в часовом поясе IANA из соответствующей переменной. Для недельных задач `*_WEEKDAY`: `0` — понедельник, `6` — воскресенье.

| Переменная | Значение по умолчанию | Назначение |
| --- | --- | --- |
| `UPDATER_TIMEZONE` | `Europe/Minsk` | Часовой пояс ежедневного обновления |
| `UPDATER_RUN_AT` | `00:00` | Время запуска |
| `UPDATER_RETRY_MINUTES` | `15` | Интервал повтора |
| `METADATA_WORKER_RUN_AT` | `06:00,18:00` | Запуск TMDB-обогащения |
| `TMDB_LINKS_RUN_AT` | `11:00` | Дополнительные страницы и backfill `title_tmdb_links` |
| `TMDB_COLLECTIONS_RUN_AT` | `12:30` | Синхронизация франшиз TMDB в `kp_collections` |
| `KP_DESCRIPTION_RUN_AT` | `09:00` | Русские описания Кинопоиска |
| `KP_AUDIT_RUN_AT` | `04:00` | Аудит Кинопоиска |
| `KP_RICH_RUN_AT` | `05:30` | Расширенные данные Кинопоиска |
| `KP_STILLS_RUN_AT` | `23:00` | Кадры Кинопоиска |
| `IMDB_DATASET_RUN_AT` | `04:30` | Официальные датасеты IMDb |
| `MAINTENANCE_RUN_AT` | `01:00` | Очистка и резервные копии |
| `PUBLIC_DUMP_RUN_AT` | `08:00` | Публикация полного дампа |
| `CATALOG_SYNC_EXPORT_RUN_AT` | `09:00,23:30` | Экспорт изменений (несколько раз через запятую) |
| `CATALOG_SYNC_IMPORT_INTERVAL_MINUTES` | `60` | Интервал повторного импорта; `>0` — сразу после старта |

Полное расписание воркеров: [Воркеры](workers.md).

## Включение воркеров

В новом файле конфигурации используйте `workers.<name>.enabled`. Переменные
ниже остаются для обратной совместимости и как значения по умолчанию, если
ключа нет в YAML.

| Переменная | Значение по умолчанию | Назначение |
| --- | --- | --- |
| `ENABLE_DAILY_UPDATER` | `false` | Значение по умолчанию для `workers.daily-updater.enabled` |
| `ENABLE_INTRODB_WORKER` | `false` | Отдельный воркер IntroDB (читается как значение по умолчанию) |
| `ENABLE_INTRODB_SYNC` | `false` | Синхронизация IntroDB в updater |
| `ENABLE_SKIPDB` | `false` | Данные SkipDB |
| `ENABLE_SKIPDB_API_SYNC` | `false` | API-синхронизация SkipDB |
| `ENABLE_ANISKIP_DUMP` | `false` | Дамп AniSkip |
| `ENABLE_IMDB_RESOLVER` | `false` | Разрешение IMDb ID |

Включайте только те задачи, для которых есть ключи и квоты. Несколько воркеров используют общие лимиты провайдеров.

`ENABLE_DAILY_UPDATER` и `ENABLE_INTRODB_WORKER` читаются supervisor-ом как
значения по умолчанию, если в `config/kino.yml` нет
`workers.daily-updater.enabled` / `workers.introdb-worker.enabled`. Профиль
`updater` запускает контейнеры, но фактическую работу определяет конфиг:
выключенный воркер остаётся в режиме ожидания и включается без пересоздания.

## Синхронизация каталога

Синхронизация по умолчанию выключена: `CATALOG_SYNC_ENABLED=false` и
`sources.catalog_sync.enabled: false`. Включайте её только на нужном узле.

| Переменная | Значение по умолчанию | Назначение |
| --- | --- | --- |
| `CATALOG_SYNC_ENABLED` | `false` | Включить синхронизацию |
| `CATALOG_SYNC_ROLE` | `export` | `export` для источника, `import` для цели |
| `CATALOG_SYNC_EXPORT_ENABLED` | `true` | Разрешить экспорт |
| `CATALOG_SYNC_IMPORT_ENABLED` | `true` | Разрешить импорт |
| `CATALOG_SYNC_SERVER_ENABLED` | `false` | Отдавать файлы через API; не нужен на публичном зеркале |
| `CATALOG_SYNC_EXPORT_DIR` | `/data/catalog-sync` | Каталог файлов изменений |
| `CATALOG_SYNC_EXPORT_KEY` | — | Ключ доступа к экспорту |
| `CATALOG_SYNC_EXPORT_KEY_PREV` | — | Предыдущий ключ при ротации |
| `CATALOG_SYNC_SOURCE_URL` | — | URL источника: API или статическое зеркало |
| `CATALOG_SYNC_SOURCE_KEY` | — | Ключ источника; пусто для публичного зеркала |
| `CATALOG_SYNC_BASE_DATE` | `1970-01-01T00:00:00Z` | Дата базового дампа |
| `CATALOG_SYNC_BASE_SEQ` | `0` | Номер базового изменения |
| `CATALOG_SYNC_BASE_SOURCE_ID` | нулевой UUID | Идентификатор источника |
| `CATALOG_SYNC_MAX_GAP_HOURS` | `4` | Допустимый разрыв истории |
| `CATALOG_SYNC_TABLES` | — | Список таблиц; пусто — встроенный |
| `CATALOG_SYNC_EXCLUDED_COLUMNS` | — | JSON с исключёнными столбцами |
| `CATALOG_SYNC_TABLE_POLICIES` | — | JSON с политиками таблиц |
| `CATALOG_SYNC_BATCH_SIZE` | `5000` | Размер пакета (максимум 5000) |
| `CATALOG_SYNC_FETCH_INTERVAL_SECONDS` | `5` | Минимальная пауза между скачиванием файлов |
| `CATALOG_SYNC_MAX_FILE_BYTES` | `16777216` | Максимальный размер файла |
| `CATALOG_SYNC_RETENTION_DAYS` | `30` | Хранение файлов |
| `CATALOG_SYNC_RETRY_MINUTES` | `15` | Пауза перед повтором |
| `CATALOG_SYNC_MAX_RETRIES` | `3` | Число повторов |
| `CATALOG_SYNC_MIRROR_ENABLED` | `false` | Режим зеркала файлов |

Политики таблиц: `source_wins` (по умолчанию), `target_wins`, `newer_wins`, `ignore`. Политики, отличные от `source_wins`, могут пропускать удаления источника. Не применяйте их к таблицам, где удаления должны доезжать до цели.

Импорт запускается сразу после старта контейнера и повторяется каждые `CATALOG_SYNC_IMPORT_INTERVAL_MINUTES` минут. Это единственный рабочий режим расписания импорта. Значение `0` оставлено только для обратной совместимости и использует устаревший `CATALOG_SYNC_IMPORT_RUN_AT`; в новых установках его задавать не нужно.

`CATALOG_SYNC_EXCLUDED_COLUMNS` задаётся JSON-объектом:

```dotenv
CATALOG_SYNC_EXCLUDED_COLUMNS={"titles":["some_local_column"]}
```

`CATALOG_SYNC_TABLE_POLICIES`:

```dotenv
CATALOG_SYNC_TABLE_POLICIES={"titles":"source_wins"}
```

Подробнее: [Данные и обновления](data.md).

## Публичный дамп

| Переменная | Значение по умолчанию | Назначение |
| --- | --- | --- |
| `PUBLIC_DUMP_ENABLED` | `false` | Включить публикацию |
| `PUBLIC_DUMP_INTERVAL_DAYS` | `14` | Интервал полного дампа |
| `PUBLIC_DUMP_RETRY_HOURS` | `6` | Пауза после ошибки |
| `PUBLIC_DUMP_RUN_AT` | `08:00` | Время запуска |
| `PUBLIC_DUMP_TABLES` | — | Список таблиц; пусто — встроенный |
| `PUBLIC_DUMP_REMOTE_USER` | `deploy` | SSH-пользователь узла публикации |
| `PUBLIC_DUMP_REMOTE_HOST` | — | Хост публикации |
| `PUBLIC_DUMP_REMOTE_DIR` | — | Каталог готовых файлов |
| `PUBLIC_DUMP_REMOTE_STAGING` | — | Каталог staging |
| `PUBLIC_DUMP_SSH_KEY_HOST` | — | Путь к SSH-ключу на хосте |
| `PUBLIC_DUMP_KNOWN_HOSTS_HOST` | — | Путь к `known_hosts` на хосте |
| `PUBLIC_DUMP_RETENTION_COUNT` | `1` | Число хранимых дампов; `1` — только последний |
| `PUBLIC_DUMP_KEEP_LOCAL` | `false` | Оставлять файл локально |
| `PUBLIC_DUMP_URL` | — | Публичный URL `latest.sql.gz` |
| `PUBLIC_DUMP_MANIFEST_URL` | — | Публичный URL манифеста |
| `PUBLIC_DUMP_UPDATES_URL` | — | Публичный URL обновлений |
| `PUBLIC_DUMP_MEM_LIMIT` | `1g` | Лимит памяти |
| `PUBLIC_DUMP_CPUS` | `1.0` | Лимит CPU |

`PUBLIC_DUMP_SSH_KEY_HOST` и `PUBLIC_DUMP_KNOWN_HOSTS_HOST` — пути на хосте. Внутри контейнера используются `PUBLIC_DUMP_SSH_KEY=/ssh/id_ed25519` и `PUBLIC_DUMP_KNOWN_HOSTS=/ssh/known_hosts`.

Воркер исключает данные пользователей, ключей, сессий, кешей, метрик и служебных таблиц синхронизации. Перед публикацией проверьте `PUBLIC_DUMP_TABLES`, если вы изменяли список: он должен включать `titles`, а технические таблицы добавлять нельзя. `api_migrations`, `catalog_stats` и `recommendation_features` добавляются автоматически; указывать их вручную не требуется.

## Обслуживание и резервные копии

| Переменная | Значение по умолчанию | Назначение |
| --- | --- | --- |
| `MAINTENANCE_TIMEZONE` | `Europe/Minsk` | Часовой пояс обслуживания |
| `MAINTENANCE_RUN_AT` | `01:00` | Время запуска |
| `BACKUP_DIR` | `/backups` | Каталог резервных копий |
| `BACKUP_RETENTION_DAYS` | `14` | Хранение по возрасту |
| `BACKUP_RETENTION_COUNT` | `3` | Хранение по количеству |
| `BACKUP_INTERVAL_DAYS` | `2` | Интервал создания копии |
| `METRICS_PATH` | `/data/metrics.json` | Файл метрик |

## Профили Docker Compose

| Профиль | Сервисы | Когда включать |
| --- | --- | --- |
| без профиля | `db`, `app`, `nginx`, `telegram-bot` | Базовый запуск API |
| `updater` | `updater`, `catalog-stats`, `metadata-worker`, `people-enrichment`, `imdb-dataset-worker`, `imdb-dataset-resolver`, `imdb-graphql-audit`, `kp-*`, `anime-metadata-worker`, `tmdb-*`, `alloha-*`, `episode-backfill` | Пополнение каталога на источнике |
| `maintenance` | `maintenance` | Очистка и резервные копии |
| `public-dump` | `public-dump` | Публикация полного дампа |
| `introdb-worker` | `introdb-worker` | Отдельный непрерывный воркер IntroDB |
| `sync-export` | `catalog-sync-export` | Экспорт изменений на источнике |
| `sync-import` | `catalog-sync-import` | Импорт изменений на цели |

Пример:

```bash
docker compose --profile updater --profile maintenance up -d
```

Не запускайте все профили одновременно без необходимости: воркеры конкурируют за квоты провайдеров и ресурсы базы.

## Частые ошибки

- `PUBLIC_BASE_URL` указан с HTTP в production — сессионные cookie не будут защищены.
- `API_KEYS` оставлен значением из примера — ключ легко подобрать.
- `DB_BIND_ADDRESS=0.0.0.0` без firewall — база доступна из сети.
- `APP_REPLICAS` увеличено без изменения `DB_POOL_MAX` и `max_connections`.
- Профиль `updater` запущен на цели — возможны конфликты каталога.
- `CATALOG_SYNC_BASE_*` не заполнены после восстановления дампа — импорт откажется применять файлы.
- `TELEGRAM_BOT_TOKEN` оставлен заполнителем — бот не запустится.
