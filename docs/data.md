# Данные и обновления

## Модель данных

Основная таблица каталога — `titles`. В ней хранятся фильмы и сериалы, их названия, описания, рейтинги, изображения, внешние идентификаторы и служебные статусы.

Дополнительные JSONB/скалярные поля TMDB (`tmdb_collection`, `production_companies`, `networks`, `spoken_languages`, `original_language`, `keywords`, `creators`) появляются миграцией `128`. Они additive: manifest catalog-sync скрывает эти колонки и саму миграцию, поэтому старые target-базы без 128 продолжают импортировать legacy-колонки, а новые цели принимают файлы как со старыми, так и с новыми ключами. При обновлении приложения/воркеров миграцию `128` нужно применить до их запуска: новый код читает эти колонки напрямую; на время обновления старые цели без миграции продолжают получать данные по legacy-колонкам.

Связанные таблицы:

| Таблица | Содержимое |
| --- | --- |
| `seasons` | Сезоны сериалов |
| `episodes` | Эпизоды |
| `cast_crew` | Персоны TMDB |
| `movie_cast` | Связи тайтлов и персон |
| `title_kp_rich` | Расширенные данные Кинопоиска |
| `item_title_aliases` | Альтернативные названия |
| `title_tmdb_links` | Похожие и рекомендованные TMDB |
| `kp_collections` | Сохранённые страницы подборок: Кинопоиск и франшизы TMDB (`tmdb-collection-<id>`) |
| `kp_external_ids` | Внешние ID Кинопоиска |
| `kp_season_cards` | Сезонные карточки Кинопоиска |
| `kp_persons` | Персоны Кинопоиска |
| `skip_timestamps` | Тайминги эпизодов |
| `skip_timestamp_cuts` | Варианты таймингов |
| `skip_timestamp_providers` | Данные провайдеров таймингов |
| `aniskip_segments` | Сегменты AniSkip |
| `anime_mappings` | Маппинги аниме |
| `anime_fillers` | Филлеры |
| `xem_series` | Сериалы TheXEM |
| `xem_episode_mappings` | Маппинги эпизодов TheXEM |
| `imdb_id_aliases` | Старые и новые IMDb ID |

Технические таблицы — пользователи, ключи, сессии, кеши, метрики, квоты, очередь синхронизации — не содержат данных в публичном дампе и не синхронизируются между узлами. Их схема может присутствовать в дампе пустой. Динамические списки TMDB (`/api/v1/collections/tmdb/lists/{list}`) лениво кэшируются в `api_response_cache` и в catalog-sync не участвуют; франшизы TMDB хранятся в `kp_collections` и синхронизируются как обычная страница подборки.

## Идентификаторы

| Система | Поле |
| --- | --- |
| TMDB | `titles.id` |
| Кинопоиск | `titles.kp_id` |
| IMDb | `titles.imdb_id` |
| Shikimori | `titles.shikimori_id` |
| MyAnimeList | `titles.myanimelist_id` |
| TVDB, AniDB, AniList, Kitsu | `anime_mappings` |

Для `source=tmdb` в API обязателен `type`: `movie` или `tv`. Для остальных источников тип можно не передавать.

## Полный дамп

Полный дамп — gzip-сжатый SQL-файл. Он содержит:

- схему публичных таблиц;
- индексы, первичные и внешние ключи;
- данные каталога;
- таблицу `api_migrations`;
- таблицу `catalog_stats`;
- безопасные recommendation-функции `refresh_recommendation_features`,
  `set_recommendation_updated_at` и их триггеры на `titles`.

Данные следующих таблиц в дамп не попадают (схема может остаться пустой):

- пользователи, ключи, сессии и служебные таблицы авторизации;
- кеши ответов и рекомендаций;
- метрики и квоты провайдеров;
- очередь и журнал синхронизации.

`recommendation_features` включается в дамп, чтобы рекомендации работали сразу после restore. Функции `refresh_recommendation_features` / `set_recommendation_updated_at` и триггеры `trg_refresh_recommendation_features` / `trg_set_recommendation_updated_at` остаются в дампе: после restore и после catalog-sync изменённые рейтинги, жанры и популярность обновляют `recommendation_features`. Guard из миграции 125 сохраняет source-значения `recommendation_updated_at` / `recommendation_cache_valid` во время импорта. `recommendation_person_cache` остаётся исключённым и прогревается на цели по запросам.

Дампы, опубликованные до появления этого поведения, могут не содержать recommendation-функций и триггеров. После restore такого дампа рекомендации работают по снимку `recommendation_features`, но не обновляются при catalog-sync; пересоберите features или возьмите новый дамп.

Остальные триггеры и функции (outbox, кеши, метрики) из дампа удаляются: они пишут в служебные таблицы, которых в публичном дампе нет.

Дамп предназначен для первоначальной установки и восстановления. Не восстанавливайте его поверх действующей базы: `CREATE TABLE` завершится ошибкой. Используйте пустую базу или новый том.

Дамп — снимок состояния, а не baseline миграций. `api_migrations` содержит историю источника, но служебные объекты вне allowlist (outbox, кеши) намеренно вырезаны. Не применяйте к восстановленному дампу старые миграции: для обновления схемы используйте новый дамп или релизный образ с миграциями, для данных — catalog-sync. На цели для мониторинга используйте `catalog_sync_applied`, а не `catalog_sync_state`: таблица состояния обновляется на источнике.

### Манифест

```json
{
  "version": 1,
  "format": "postgresql-sql-gzip",
  "generated_at": "2026-01-01T08:00:00.000Z",
  "file": "kino-catalog-public-20260101T080000Z.sql.gz",
  "sha256": "…",
  "bytes": 123456789,
  "uncompressed_bytes": 987654321,
  "download_url": "https://api.example.com/downloads/catalog/kino-catalog-public-20260101T080000Z.sql.gz?v=…",
  "latest_url": "https://api.example.com/downloads/catalog/latest.sql.gz",
  "manifest_url": "https://api.example.com/downloads/catalog/manifest.json",
  "updates_url": "https://api.example.com/downloads/catalog/updates",
  "attribution": {
    "tmdb": "This product uses the TMDB API but is not endorsed or certified by TMDB.",
    "source": "https://github.com/oneevil/kino-api",
    "license": "AGPL-3.0-only"
  },
  "interval_days": 14,
  "schema_version": "127_drop_users_is_admin.sql",
  "schema_columns": 611,
  "database_version": "16.x",
  "tables": ["titles", "seasons", "episodes"],
  "data_tables": ["titles", "seasons", "episodes", "api_migrations", "catalog_stats", "recommendation_features"],
  "schema_tables": ["titles", "seasons", "episodes"],
  "catalog_sync": {
    "source_id": "00000000-0000-0000-0000-000000000000",
    "base_seq": 42,
    "base_date": "2026-01-01T08:00:00.000Z"
  },
  "estimated_rows": {
    "titles": 1000000,
    "seasons": 300000,
    "episodes": 6000000,
    "api_migrations": 127,
    "catalog_stats": 1,
    "recommendation_features": 1026293
  },
  "excluded": ["users", "user_api_keys", "user_sessions"]
}
```

Списки `tables`, `data_tables`, `schema_tables` и `excluded` в примере сокращены. В актуальном дампе `tables` содержит 21 каталоговую таблицу, `data_tables` — 24 (21 + `api_migrations`, `catalog_stats`, `recommendation_features`), `schema_tables` — 55 таблиц схемы.

`download_url` указывает на неизменяемый файл с версией в имени; `latest_url` — на плавающий `latest.sql.gz`. Для воспроизводимой установки используйте `download_url` из манифеста и проверяйте `sha256`.

Поля `catalog_sync` используются при первой настройке импорта:

```dotenv
CATALOG_SYNC_BASE_SOURCE_ID=<source_id>
CATALOG_SYNC_BASE_SEQ=<base_seq>
CATALOG_SYNC_BASE_DATE=<base_date>
```

Файлы с `export_seq <= base_seq` уже содержатся в дампе и не применяются повторно.

### Проверка

```bash
sha256sum latest.sql.gz
```

Сравните значение с `sha256` из `manifest.json`. Для скачивания используйте `download_url`: имя файла версионировано и содержит `?v=<sha>`. `latest_url` — стабильная ссылка на последний дамп; nginx отдаёт её с `no-store`, но для воспроизводимой установки лучше брать `download_url` из манифеста.

## Изменения каталога

Синхронизация по умолчанию выключена (`CATALOG_SYNC_ENABLED=false`).
Публичный экземпляр проекта раздаёт готовые файлы изменений без ключа:

```dotenv
CATALOG_SYNC_SOURCE_URL=https://kinoapi.lampac.dev/downloads/catalog/updates
CATALOG_SYNC_SOURCE_KEY=
```

Это то же статическое зеркало, что и `updates_url` в манифесте дампа. Приватный `/api/v1/catalog-sync/` для публичного синка не нужен.

Источник формирует gzip-файлы с операциями:

```json
{
  "version": 1,
  "generated_at": "2026-01-02T09:00:00.000Z",
  "source_id": "…",
  "export_seq": 43,
  "prev_seq": 42,
  "schema_hash": "…",
  "tables": {
    "titles": {
      "upserts": [],
      "deletes": [{"id": 123, "media_type": "movie"}]
    }
  }
}
```

Правила:

- удаления выгружаются первыми, дочерние таблицы раньше родительских;
- вставки и обновления выгружаются после удалений, родительские таблицы раньше дочерних;
- имя файла неизменяемо и содержит `export_seq`;
- манифест содержит `sha256`, размер, число строк и `prev_seq`;
- файлы хранятся `CATALOG_SYNC_RETENTION_DAYS` дней;
- цель применяет файлы по порядку и фиксирует результат в `catalog_sync_applied`.

`CATALOG_SYNC_BATCH_SIZE` (по умолчанию 5000, максимум 5000) задаёт число строк в одном файле, а `CATALOG_SYNC_MAX_FILE_BYTES` (16 MB) дополнительно дробит слишком большой пакет. При 5000 строках поток из ~400 тысяч изменений даёт около 80–100 файлов вместо 400+ при старом значении 1000.

Экспорт запускается два раза в день: в `09:00` и `23:30` по часовому поясу `CATALOG_SYNC_TIMEZONE`. Цель может проверять манифест чаще, но новые файлы появляются только по этому расписанию.

### Манифест обновлений

```json
{
  "version": 1,
  "generated_at": "2026-01-02T09:00:00.000Z",
  "source_id": "…",
  "schema": {},
  "schema_hash": "…",
  "latest_seq": 43,
  "min_seq": 1,
  "files": [
    {
      "name": "catalog-20260102T090000Z-43-0-ab12cd.json.gz",
      "sha256": "…",
      "bytes": 2048,
      "rows": 100,
      "export_seq": 43,
      "prev_seq": 42,
      "created_at": "2026-01-02T09:00:00.000Z"
    }
  ]
}
```

`latest_seq` — последнее опубликованное изменение, `min_seq` — самое старое из доступных. Если цель отстала сильнее, чем позволяет retention, восстановите свежий полный дамп.

### Импорт

Цель:

1. Скачивает манифест.
2. Сравнивает `schema_hash` с локальной схемой.
3. Проверяет `source_id` и непрерывность `prev_seq`.
4. Скачивает отсутствующие файлы.
5. Применяет их в транзакции.
6. Записывает применённые файлы в `catalog_sync_applied`.

Во время применения устанавливается `kino.catalog_sync_applying=true`, чтобы триггеры не создавали новые записи outbox на цели.

Первый импорт требует корректных `CATALOG_SYNC_BASE_*`. Без них импорт откажется применять файлы, чтобы не пропустить историю.

Если источник отвечает `429 Too Many Requests`, импортёр повторяет запрос с учётом `Retry-After` и экспоненциальной паузой. При постоянных `429` увеличьте `API_RATE_LIMIT_PER_SECOND` на источнике; для быстрой локальной цели лимит источника может срабатывать чаще, чем при импорте через интернет.

Валидный `X-Sync-Key` не расходует общий IP-бакет `/catalog-sync/`: несколько целей за одним NAT и первичный seed не упираются в 8 rps. Запросы без валидного ключа по-прежнему ограничиваются по IP до ответа `401`.

Минимальная пауза между файлами задаётся `CATALOG_SYNC_FETCH_INTERVAL_SECONDS` (по умолчанию 5 секунд). Это распределяет нагрузку, когда к источнику подключено несколько целей; для разового первичного наполнения паузу можно временно уменьшить до 0.

Недостающие миграции блокируют JSON-импорт, кроме явного allowlist воркера (`DATA_UNRELATED_MIGRATIONS`, сейчас `124` и `127` — миграции таблицы `users`). Любая другая миграция может менять триггер, unique-индекс, default или NOT NULL синкаемых таблиц, поэтому её нужно применить до импорта. Форма синкаемых таблиц (колонки/PK) проверяется отдельно.

### Удаления

Обычное `DELETE` на источнике попадает в `catalog_sync_outbox` как `operation='delete'` и доезжает до цели.

Не используйте `TRUNCATE` на каталоговых таблицах:

- триггер `trg_catalog_sync_block_truncate` блокирует его;
- при принудительном разрешении через `kino.catalog_sync_truncate_allowed=true` записи в outbox не создаются, и цель не очистится;
- после контролируемого повторного заполнения цель нужно пересоздать из свежего дампа.

### Политики таблиц

`CATALOG_SYNC_TABLE_POLICIES` задаёт поведение для отдельных таблиц:

| Политика | Поведение |
| --- | --- |
| `source_wins` | Источник является истиной, включая удаления |
| `target_wins` | Локальные данные цели сохраняются |
| `newer_wins` | Применяется более новая запись |
| `ignore` | Таблица не синхронизируется |

По умолчанию используется `source_wins`. Политики `target_wins`, `newer_wins` и `ignore` могут пропускать удаления источника. Не применяйте их к таблицам, где удаления должны доезжать.

### Исключённые столбцы

`CATALOG_SYNC_EXCLUDED_COLUMNS` позволяет оставить отдельные столбцы локальными:

```dotenv
CATALOG_SYNC_EXCLUDED_COLUMNS={"titles":["local_note"]}
```

Используйте осторожно: исключённый столбец не будет обновляться с источника.

`CATALOG_SYNC_MIRROR_ENABLED` включает режим зеркала файлов на промежуточном узле. Узел-зеркало импортирует изменения и сохраняет полученные файлы в `CATALOG_SYNC_EXPORT_DIR`; nginx раздаёт их по `/downloads/catalog/updates/` без ключа. `CATALOG_SYNC_SERVER_ENABLED` на таком узле не нужен: публичная раздача идёт статикой, а не через API. Keyless-синк использует тот же манифест и файлы, что и API источника.

## Публикация дампа

Сервис `public-dump`:

1. Выбирает список таблиц.
2. Проверяет отсутствие чувствительных столбцов.
3. Делает `pg_dump`.
4. Удаляет служебные триггеры, функции, политики и комментарии, оставляя
   allowlist recommendation-объектов.
5. Оставляет только разрешённые типы объектов.
6. Сжимает SQL в gzip.
7. Считает SHA-256.
8. Загружает файл и манифест на узел публикации.
9. Атомарно обновляет `latest.sql.gz`.
10. Удаляет старые версии сверх `PUBLIC_DUMP_RETENTION_COUNT`; по умолчанию остаётся только последний дамп.

Расписание по умолчанию: раз в 14 дней в 08:00 `Europe/Minsk`, повтор через 6 часов после ошибки.

Публикация выполняется по SSH. Ключ и `known_hosts` монтируются в контейнер:

```dotenv
PUBLIC_DUMP_SSH_KEY_HOST=/path/on/host/id_ed25519
PUBLIC_DUMP_KNOWN_HOSTS_HOST=/path/on/host/known_hosts
```

Внутри контейнера используются пути `/ssh/id_ed25519` и `/ssh/known_hosts`.

## API changes и обновления БД

Это разные механизмы:

| Механизм | Назначение |
| --- | --- |
| `GET /api/v1/changes` | Лента изменений карточек для клиентов API |
| `catalog-sync` | Полная синхронизация таблиц PostgreSQL между узлами |
| Полный дамп | Первоначальная установка и восстановление |

`/api/v1/changes` не содержит SQL и не заменяет импорт каталога. `catalog-sync` не предназначен для клиентов, которые работают только с JSON API.

## Проверка синхронизации

На источнике:

```bash
docker compose --profile sync-export run --rm catalog-sync-export \
  --role export --status
```

На цели:

```bash
docker compose --profile sync-import run --rm catalog-sync-import \
  --role import --status
```

Проверьте:

- в `catalog_sync_outbox` появляются записи после изменения каталога;
- в каталоге экспорта есть `manifest.json` и файлы;
- на цели в `catalog_sync_applied` есть применённые файлы;
- публичный `updates/manifest.json` обновляется;
- удалённая запись отсутствует в целевой базе.

## Ограничения

- Схема должна совпадать: импорт проверяет `schema_hash`.
- Цель не должна иметь собственных триггеров захвата изменений.
- При смене `source_id` история считается новой: требуется новый базовый дамп.
- При разрыве последовательности импорт останавливается, а не пропускает файлы.
- Публичный дамп не содержит пользовательских данных и не предназначен для восстановления аккаунтов.
