# Воркеры

Все Python-воркеры и их общие модули находятся в `scripts/`; Telegram-бот — в `telegram_bot/`. Воркеры запускаются как `python scripts/<name>.py`, поэтому импорты общих модулей работают по имени файла.

Воркеры форка (`trackers-crawl`, `probes-inbox`, `introdb-dump`) лежат в пакете `kinogo/` и включаются так же, через `workers.<имя>` в `config/kino.yml`; они описаны в [docs/kinogo.md](kinogo.md).

## Управление через config/kino.yml

Включение и расписание задаются в секции `workers`:

```yaml
workers:
  kp-audit-worker:
    enabled: true
    schedule: "04:00"
    limit: 10000
  kp-stills-sync:
    enabled: false
  catalog-sync-import:
    enabled: true
    every: 60m
```

Изменения применяются без пересоздания контейнера. Без `config/kino.yml`
используются значения из `.env`, затем безопасные значения из
`config/defaults.env`.

Если `config/kino.yml` существует, воркеры работают только из списка
`workers`: отсутствующий блок считается выключенным. Воркер с обязательным
провайдером не запускается, если ключ провайдера не задан. Проверяются
`TMDB_API_KEY`, `KP_API_KEY`/`KP_API_KEYS`, `OMDB_API_KEY`,
`APBUGALL_TOKEN`, `INTRODB_API_KEYS`.

## Профили

Воркеры не запускаются вместе с API. Они включаются профилями Docker Compose:

```bash
docker compose --profile updater up -d
```

| Профиль | Назначение |
| --- | --- |
| `updater` | Пополнение каталога и связанные ежедневные задачи |
| `introdb-worker` | Отдельный непрерывный воркер IntroDB |
| `maintenance` | Очистка, резервные копии и метрики |
| `public-dump` | Публикация полного дампа |
| `sync-export` | Экспорт изменений каталога |
| `sync-import` | Импорт изменений каталога |

Профиль `updater` запускает все сервисы пополнения одновременно. Каждый сервис сам ждёт своего времени по расписанию, поэтому общий запуск не означает одновременную работу всех задач. Фактическое включение и время задаёт `config/kino.yml`; без файла используются значения из `.env`.

## Расписание

Значения ниже соответствуют `config/kino.example.yml` и `.env.example`. Проверьте фактические значения в своём `config/kino.yml`/`.env`.

| Сервис | Задача | По умолчанию |
| --- | --- | --- |
| `updater` | Новые релизы, текущие сериалы, рейтинги, общие обновления | `00:00`, повтор через 15 минут |
| `metadata-worker` | TMDB-обогащение длинного хвоста каталога | `06:00` и `18:00` |
| `people-enrichment` | Профили актёров и режиссёров | `19:30` |
| `imdb-dataset-worker` | Официальные датасеты IMDb | `04:30` |
| `imdb-dataset-resolver` | Поиск отсутствующих IMDb ID | понедельник `05:00`, дополнительно `05:30` |
| `imdb-graphql-audit` | Канонические IMDb ID | понедельник `06:00`, дополнительно `02:00` |
| `kp-description-worker` | Русские названия и описания Кинопоиска | `09:00` |
| `kp-audit-worker` | Аудит маппингов и рейтингов Кинопоиска | `04:00` |
| `kp-orphan-merge` | Поиск карточек только с КиноПоиска на TMDB (по IMDb, иначе по названию и году; таблица `kp_tmdb_links`, ненайденные перепроверяются через 14 дней) и слияние их с карточками TMDB | `08:00` |
| `kp-ignored-backfill` | Поиск игнорируемых тайтлов | `09:00` |
| `kp-imdb-bulk` | Массовое заполнение IMDb ID | `01:45` |
| `kp-stills-sync` | Кадры Кинопоиска | `23:00` |
| `kp-seasons-sync` | Сезоны и эпизоды Кинопоиска | `04:15` |
| `kp-rich-sync` | Факты, награды, сборы, премьеры, связи, видео, съёмочная группа | `05:30` |
| `kp-collections` | Подборки Кинопоиска | `04:00` |
| `kp-collection-ids` | Идентификаторы подборок | `04:45` |
| `tmdb-alias-backfill` | Альтернативные названия TMDB | `03:40` |
| `tmdb-links-pages` | Дополнительные страницы похожих/рекомендаций и заполнение отсутствующих `title_tmdb_links` | `11:00` |
| `tmdb-collections` | Франшизы TMDB в `kp_collections` (`tmdb-collection-<id>`) | `12:30` |
| `tmdb-reconcile` | Проверка подозрительных TMDB ID | `10:00` |
| `anime-metadata-worker` | Shikimori и MyAnimeList: ID и рейтинги | каждые 3600 секунд |
| `episode-backfill` | Недостающие эпизоды | `07:00` |
| `alloha-catalog` | Каталог Alloha | `05:00`, воскресенье |
| `alloha-kp-fallback` | Резервные данные Alloha для Кинопоиска | `06:00` |
| `alloha-kp-validate` | Проверка связей Alloha и Кинопоиска | `03:50` |
| `alloha-tmdb-backfill` | Связи Alloha и TMDB | `22:30` |
| `catalog-stats` | Пересчёт счётчиков каталога | каждые 900 секунд |
| `maintenance` | Очистка и резервные копии | `01:00` |
| `public-dump` | Полный дамп | `08:00`, раз в 14 дней |
| `catalog-sync-export` | Экспорт изменений | `09:00` и `23:30` |
| `catalog-sync-import` | Импорт изменений | сразу после запуска, затем каждые 60 минут |
| `introdb-worker` | Тайминги IntroDB | непрерывно |

Все времена указаны в часовом поясе соответствующей переменной, по умолчанию `Europe/Minsk`.

`catalog-sync-import` запускается сразу после старта и повторяется каждые `CATALOG_SYNC_IMPORT_INTERVAL_MINUTES` минут (по умолчанию 60). Отдельное время запуска не используется: интервал полностью задаёт расписание импорта.

`catalog-sync-export` запускается два раза в день: в `09:00` и `23:30` по часовому поясу `CATALOG_SYNC_TIMEZONE`.

## Основной updater

`updater` выполняет ежедневный проход:

- новые фильмы и сериалы;
- текущие сериалы, а также сериалы, закончившиеся за последний год: изменившиеся на TMDB и до `RECENT_ENDED_BATCH_SIZE` в день (по умолчанию 400) тех, у чьих серий ещё нет русского описания; русские названия и описания серий TMDB часто получает уже после выхода сезона;
- рейтинги и голоса;
- первичные метаданные;
- задачи, привязанные к `UPDATER_RUN_AT`.

Параметры:

```yaml
workers:
  daily-updater:
    enabled: true
    schedule: "00:00"
    timezone: Europe/Minsk
    retry_minutes: 15
```

`ENABLE_DAILY_UPDATER` и `ENABLE_INTRODB_WORKER` читаются supervisor-ом как значения по умолчанию, если в `config/kino.yml` нет соответствующих `workers.*.enabled`. Включайте профиль `updater` только на узле, который действительно должен пополнять каталог; выключенные воркеры останутся в ожидании.

## TMDB-обогащение

`metadata-worker` обрабатывает длинный хвост каталога и периодически обновляет старые карточки. Карточки, вышедшие за последний год (и будущие) без русского названия или описания, он перепроверяет раз в `METADATA_WORKER_NO_RU_DAYS` дней (по умолчанию 7) и берёт первыми: русский перевод на TMDB часто появляется уже после премьеры. Он не заменяет ежедневный updater: свежие релизы и текущие сериалы остаются за `updater`. Версия метаданных 2 добавляет в очередь однократный проход для заполнения колонок TMDB из миграции 128 (компании, сети, языки, ключевые слова, создатели и ссылка на франшизу). `tmdb-collections` затем забирает детали найденных франшиз и сохраняет их страницы в `kp_collections`; `tmdb-links-pages` дополнительно заполняет отсутствующие строки `title_tmdb_links` для популярных тайтлов (до `TMDB_LINKS_MISSING_LIMIT` за запуск).

Основные параметры:

```dotenv
METADATA_WORKER_BATCH=30000
METADATA_WORKER_CONCURRENCY=8
METADATA_WORKER_RPS=20
METADATA_WORKER_VERSION=2
METADATA_WORKER_REFRESH_DAYS=90
METADATA_WORKER_NOT_FOUND_DAYS=180
METADATA_WORKER_RUN_AT=06:00,18:00
TMDB_LINKS_MISSING_LIMIT=5000
TMDB_LINKS_BACKFILL_MISSING=true
TMDB_COLLECTIONS_LIMIT=5000
TMDB_COLLECTIONS_RPS=10
TMDB_COLLECTIONS_RECHECK_DAYS=30
TMDB_COLLECTIONS_RUN_AT=12:30
TMDB_COLLECTION_CACHE_TTL_SECONDS=21600
```

Воркер не перезаписывает непустые значения пустыми и сохраняет только проверенные изменения.

Запись в базу ограничена по времени: блокировку строки воркер ждёт `METADATA_WORKER_LOCK_TIMEOUT` секунд (по умолчанию 30), любой запрос — `METADATA_WORKER_COMMAND_TIMEOUT` (120). Если строку держит чужая долгая транзакция, эта карточка считается ошибкой записи, а прогон идёт дальше. Каждые 5000 карточек в лог пишется строка прогресса.

## Кинопоиск

Кинопоиск используется несколькими задачами:

| Сервис | Что делает |
| --- | --- |
| `updater` | Первичное заполнение и обновление карточек |
| `kp-description-worker` | Русские названия и описания |
| `kp-audit-worker` | Проверка маппингов, рейтингов и премьер |
| `kp-orphan-merge` | Слияние дублей |
| `kp-ignored-backfill` | Поиск пропущенных тайтлов |
| `kp-imdb-bulk` | Заполнение IMDb ID |
| `kp-stills-sync` | Кадры |
| `kp-seasons-sync` | Сезоны и эпизоды |
| `kp-rich-sync` | Расширенные блоки карточки |
| `kp-collections` | Подборки |
| `kp-collection-ids` | Идентификаторы подборок |

Общие ограничения:

```dotenv
KP_RPS=15
KP_DAILY_LIMIT=30000
KP_BACKGROUND_LIMIT=25000
```

`KP_BACKGROUND_LIMIT` оставляет часть дневной квоты для ежедневного updater. Не увеличивайте лимиты без запаса: несколько задач используют один пул ключей.

`kp-rich-sync` по умолчанию берёт карточки по одной и ждёт каждый ответ, поэтому упирается в задержку Кинопоиска, а не в `rps`. `workers.kp-rich-sync.concurrency` (`KP_RICH_CONCURRENCY`, по умолчанию 1) задаёт, сколько карточек обрабатывается одновременно. Запросы при этом идут через тот же ограничитель `rps` и тот же дневной лимит. Каждая карточка пишет только свои строки, поэтому параллельные потоки не ждут друг друга.

## IMDb

`imdb-dataset-worker` загружает официальные некоммерческие датасеты IMDb и аккуратно дополняет:

- IMDb ID эпизодов;
- рейтинги эпизодов;
- альтернативные названия.

`imdb-dataset-resolver` ищет отсутствующие IMDb ID по датасетам. `imdb-graphql-audit` проверяет канонические ID через внутренний GraphQL-интерфейс IMDb.

Параметры:

```dotenv
IMDB_DATASET_RUN_AT=04:30
IMDB_DATASET_REQUIRE_SEASON_COVERAGE=true
IMDB_DATASET_TITLE_RATINGS_ENABLED=false
IMDB_DATASET_RESOLVER_RUN_AT=05:00
IMDB_GRAPHQL_AUDIT_RUN_AT=06:00
```

Включение рейтингов IMDb для всех тайтлов сбрасывает кеш рекомендаций и может быть дорогим. Включайте `IMDB_DATASET_TITLE_RATINGS_ENABLED` осознанно.

## Аниме

`anime-metadata-worker` работает непрерывно небольшими партиями:

- проверяет Shikimori и MyAnimeList ID;
- обновляет рейтинги;
- не использует Kodik или `anime_mappings` как источник записи.

Параметры:

```dotenv
ANIME_ID_BATCH=200
ANIME_RATING_BATCH=500
ANIME_WORKER_INTERVAL_SECONDS=3600
```

## Тайминги

Источники таймингов:

- TheIntroDB;
- IntroDB;
- AniSkip;
- SkipDB.

Основной updater может синхронизировать IntroDB, SkipDB и AniSkip:

```dotenv
ENABLE_INTRODB_SYNC=true
ENABLE_SKIPDB_API_SYNC=true
ENABLE_ANISKIP_DUMP=true
```

Отдельный непрерывный воркер:

```dotenv
ENABLE_INTRODB_WORKER=true
INTRODB_RPS=2.5
INTRODB_BATCH_SIZE=20
```

Не включайте одновременно несколько источников таймингов без необходимости: они используют общие квоты.

## Обслуживание

```dotenv
MAINTENANCE_TIMEZONE=Europe/Minsk
MAINTENANCE_RUN_AT=01:00
BACKUP_INTERVAL_DAYS=2
BACKUP_RETENTION_DAYS=14
BACKUP_RETENTION_COUNT=3
```

`maintenance`:

- удаляет просроченные сессии, запросы авторизации и кеши;
- сбрасывает устаревшие статусы IntroDB и OMDb;
- создаёт резервную копию базы;
- экспортирует метрики.

Ручной запуск:

```bash
docker compose --profile maintenance run --rm \
  --entrypoint node maintenance scripts/maintenance.mjs
```

## Разовые запуски

Для отладки можно выполнить одну задачу без ожидания расписания.

```bash
# один батч TMDB-обогащения
docker compose --profile updater run --rm metadata-worker --once --limit 100

# один батч русских описаний Кинопоиска
docker compose --profile updater run --rm kp-description-worker --once --limit 500

# один батч расширенных данных Кинопоиска
docker compose --profile updater run --rm kp-rich-sync --limit 100

# проверка статуса синхронизации
docker compose --profile sync-export run --rm catalog-sync-export --role export --status
docker compose --profile sync-import run --rm catalog-sync-import --role import --status
```

Перед разовым запуском проверьте, что сервис не выполняется по расписанию: параллельные проходы могут конфликтовать за квоты и блокировки.

## Рекомендуемый порядок на источнике

1. `db`, `app`, `nginx`.
2. Восстановление дампа.
3. `updater` и `metadata-worker`.
4. Задачи Кинопоиска и IMDb.
5. `catalog-sync-export`.
6. `maintenance` и `public-dump`.

Не запускайте `catalog-sync-export` до установки триггеров захвата. Порядок настройки: [Развертывание](deployment.md).

## Логи

```bash
docker compose --profile updater logs -f updater
docker compose --profile updater logs -f metadata-worker
docker compose --profile updater logs -f kp-audit-worker
docker compose --profile maintenance logs -f maintenance
```

В примере Compose блоки `logging` с `max-size` и `max-file` заданы не для всех сервисов. У `db`, `telegram-bot`, `updater`, `maintenance` и `introdb-worker` их нет. Проверьте `docker-compose.yml` и добавьте ограничения или внешний logging driver.

## Ограничения

- Воркеры требуют ключи провайдеров; без ключей соответствующие задачи не работают.
- Квоты провайдеров общие для всех контейнеров.
- Воркеры источника и импорт каталога на цели не должны изменять одни и те же таблицы независимо друг от друга.
- При смене схемы базы сначала обновите схему (свежий дамп или релизный образ с миграциями), затем запускайте новые воркеры.
