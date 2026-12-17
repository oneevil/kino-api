# Эксплуатация

## Проверка состояния

| Проверка | Команда или адрес |
| --- | --- |
| Приложение | `GET /openapi.json` |
| Страница статуса | `GET /status` |
| nginx | `GET /nginx-health` |
| Контейнеры | `docker compose ps` |
| Ресурсы | `docker stats --no-stream` |
| База | `docker compose exec -T db sh -c 'pg_isready -U "$POSTGRES_USER"'` |

Пример:

```bash
curl -fsS http://127.0.0.1:3000/openapi.json >/dev/null && echo API_OK
curl -fsS http://127.0.0.1:3000/status >/dev/null && echo STATUS_OK
curl -fsS http://127.0.0.1:3000/nginx-health
```

`/status` проверяет доступность базы и состояние квот провайдеров. Страница не заменяет внешний мониторинг.

## Логи

```bash
docker compose logs -f app
docker compose logs -f nginx
docker compose logs -f db
docker compose --profile updater logs -f updater metadata-worker
docker compose --profile maintenance logs -f maintenance
docker compose --profile sync-import logs -f catalog-sync-import
```

В `docker-compose.example.yml` блоки `logging` с `max-size` и `max-file` заданы не для всех сервисов. У `db`, `telegram-bot`, `updater`, `maintenance` и `introdb-worker` их нет. Проверьте `docker-compose.yml` и добавьте ограничения или внешний logging driver для остальных контейнеров.

`updater` дополнительно пишет файл по `UPDATER_LOG_PATH` во временную файловую систему контейнера; после перезапуска он не сохраняется.

Для постоянного хранения логов настройте внешний сборщик или измените Docker logging driver.

## Метрики

`maintenance` периодически экспортирует метрики в `METRICS_PATH`:

```dotenv
METRICS_PATH=/data/metrics.json
```

В Compose каталог `./data` подключён к контейнеру. Файл содержит:

- количество пользователей и активных ключей;
- запросы за 24 часа;
- распределение по статусам;
- среднюю и максимальную задержку;
- количество `429` и `5xx`;
- состояние пула подключений;
- активность по ключам и методам.

Файл может содержать префиксы ключей и имена пользователей. Ограничьте доступ к каталогу `./data`.

Административные методы:

```bash
curl -s "$API_BASE/api/admin/provider-usage" \
  -H "Authorization: Bearer $MASTER_KEY"

curl -s "$API_BASE/api/admin/ips" \
  -H "Authorization: Bearer $MASTER_KEY"
```

`/api/admin/provider-usage` требует мастер-ключ. `/api/admin/ips` доступен по мастер-ключу или административной сессии. Веб-панель: `/account` (ключи) и `/admin/ips` (IP); доступ дают только `ADMIN_TELEGRAM_IDS`.

## Состояние базы

Размер базы:

```bash
docker compose exec -T db sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT pg_size_pretty(pg_database_size(current_database()));"'
```

Размер таблиц (выполните в `psql`):

```bash
docker compose exec db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

```sql
SELECT relname,
       pg_size_pretty(pg_total_relation_size(c.oid)) AS total_size
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public'
  AND c.relkind IN ('r', 'p')
ORDER BY pg_total_relation_size(c.oid) DESC
LIMIT 20;
```

Для выполнения SQL с параметрами удобнее открыть `psql`:

```bash
docker compose exec db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

Проверка активных запросов:

```sql
SELECT pid, state, wait_event_type, wait_event, now() - query_start AS duration, query
FROM pg_stat_activity
WHERE datname = current_database()
ORDER BY duration DESC;
```

Долгие транзакции и блокировки:

```sql
SELECT pid, state, wait_event_type, wait_event, query
FROM pg_stat_activity
WHERE datname = current_database() AND state <> 'idle';
```

## Обслуживание

`maintenance` запускается по расписанию и:

- удаляет просроченные сессии и запросы авторизации;
- очищает старые кеши;
- сбрасывает устаревшие статусы IntroDB и OMDb;
- создаёт резервную копию;
- экспортирует метрики.

Ручной запуск:

```bash
docker compose --profile maintenance run --rm \
  --entrypoint node maintenance scripts/maintenance.mjs
```

Ручной `VACUUM (ANALYZE)` в часы низкой нагрузки:

```bash
docker compose exec -T db sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "VACUUM (ANALYZE);"'
```

Не выполняйте `VACUUM FULL` на большой базе без окна обслуживания: он блокирует таблицы и требует дополнительное место на диске.

## Резервные копии

Параметры:

```dotenv
BACKUP_DIR=/backups
BACKUP_INTERVAL_DAYS=2
BACKUP_RETENTION_DAYS=14
BACKUP_RETENTION_COUNT=3
```

Файлы:

```
backups/kino-api-YYYYMMDDTHHMMSSZ.dump
```

Проверка:

```bash
ls -lh backups/
docker compose exec -T db sh -c \
  'pg_restore --list' < backups/kino-api-YYYYMMDDTHHMMSSZ.dump | head
```

Восстановление:

```bash
docker compose ps --services --status running \
  | grep -v '^db$' \
  | xargs -r -n1 docker compose stop

docker compose exec -T db sh -c \
  'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists' \
  < backups/kino-api-YYYYMMDDTHHMMSSZ.dump
docker compose start app nginx
```

Перед восстановлением обязательно сделайте копию текущего состояния. Кешевые таблицы в копию не входят и восстанавливаются по мере запросов.

## Обновление и откат

Порядок:

1. Создайте резервную копию.
2. Получите новую версию кода.
3. Проверьте `.env.example` на новые переменные.
4. Если обновление требует изменения схемы, используйте релизный образ: он применит недостающие миграции при старте. Если вы собираете образ вручную без каталога `migrations`, пересоздайте базу из свежего публичного дампа. catalog-sync меняет только данные.
5. Соберите образы.
6. Перезапустите сервисы.
7. Проверьте `/openapi.json`, `/status` и основные методы.

Пример:

```bash
docker tag kino-api:current kino-api:rollback
git pull
docker compose build app
docker compose --profile updater build
docker compose up -d --remove-orphans
docker compose --profile updater up -d
docker compose --profile telegram up -d   # только если нужен Telegram-бот
```

Если используется готовый образ приложения:

```bash
docker compose pull app
docker compose up -d app
```

Откат приложения:

```bash
docker tag kino-api:rollback kino-api:current
docker compose up -d --no-build app
```

Для готового образа откат делается сменой тега `app.image` на предыдущую версию, затем `docker compose pull app && docker compose up -d --no-deps app`.

Откат схемы выполняется из резервной копии. Подробнее: [Развертывание](deployment.md).

## Файл config/kino.yml и перезапуск

`config/kino.yml` — предпочтительный источник настроек. Файл смонтирован в
`/app/config/kino.yml` в app и воркерах. Значения из YAML имеют приоритет над
`.env`; отсутствующие ключи берутся из `.env`, затем из
`config/defaults.env`. Реплики (`APP_REPLICAS`) задаются только в
`.env`/compose.

| Что меняется | Действие |
| --- | --- |
| `workers.*.enabled`, `schedule`, `every`, `timezone`, `weekday`, опции и `env` | Ничего пересоздавать не нужно: supervisor перечитывает файл каждые 10–15 секунд и запускает/останавливает дочерний процесс |
| `providers.*`, `sources.catalog_sync.*`, `sources.legacy_sync.*` | Воркеры применят при следующем запуске дочернего процесса (supervisor перезапустит его при изменении конфига); app — в течение ~10 секунд |
| `app.api.*`, `app.public_url`, `telegram.*`, ключи и лимиты провайдеров | App перечитывает файл каждые 10 секунд; пересоздание не требуется |
| `database.*` | Пересоздать `app` и воркеры: пул создаётся при старте. Смена пользователя/пароля/имени на существующем томе PostgreSQL — через SQL, затем пересоздать сервисы |
| Порты, bind-адреса, volume, версия образа | Правка `docker-compose.yml` и пересоздание затронутого сервиса |
| `app.api.lazy_cache_enabled`, `providers.skip.enabled`, `providers.imdb.resolver` | Эти флаги читаются при инициализации модуля API: пересоздать `app` |

Проверка файла:

```bash
python3 -m pip install pyyaml
python3 scripts/kino_config.py --check
```

Если файла нет, используется режим обратной совместимости с `.env`.
Реальный `config/kino.yml` не коммитится и не публикуется; в Git хранится
только `config/kino.example.yml`.

## Изменение .env и пересоздание контейнеров

Режим `.env` остаётся полностью рабочим, но для новых установок
предпочтителен `config/kino.yml`. Если ключ задан в обоих местах, побеждает
YAML.

Compose читает `env_file` только при создании контейнера. `docker restart` **не применяет** новые значения из `.env`. Для одного сервиса используйте:

```bash
docker compose up -d --force-recreate --no-deps SERVICE
```

`--no-deps` обязателен на production: без него Compose может пересоздать `db`/`migrate` и дать лишний рестарт базы.

| Что меняется | Действие |
| --- | --- |
| `app`: `API_KEYS`, `PUBLIC_BASE_URL`, `TELEGRAM_BOT_USERNAME`, `ADMIN_*`, `COOKIE_SECURE`, `ALLOW_INSECURE_HTTP`, `DISABLE_API_AUTH`, `DB_POOL_MAX`, лимиты, ключи и base URL провайдеров, `LAZY_CACHE_*`, `ENABLE_*`, `SYNC_*`, `CATALOG_SYNC_SERVER_ENABLED`, `CATALOG_SYNC_EXPORT_KEY*`, `RUN_MIGRATIONS_ON_START` | Пересоздать app: `docker compose up -d --force-recreate --no-deps --scale app=2 app` (число реплик — своё) |
| `telegram-bot`: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_API_BASE`, `DATABASE_URL` | Пересоздать бота: `docker compose --profile telegram up -d --force-recreate --no-deps telegram-bot` |
| `catalog-sync-import`: `CATALOG_SYNC_SOURCE_URL/KEY`, `CATALOG_SYNC_BASE_*`, `MIRROR_ENABLED`, интервал, batch, политики | Пересоздать импортёр: `docker compose --profile sync-import up -d --force-recreate --no-deps catalog-sync-import` |
| `catalog-sync-export`: `CATALOG_SYNC_ROLE`, `EXPORT_*`, список таблиц, batch | Пересоздать экспортёр. Экспорт и импорт — разные сервисы и профили; смена роли не выполняется одним env |
| Другие воркеры (`updater`, `metadata-worker`, `people-enrichment`, `maintenance`, `public-dump`, `introdb-worker` и т.д.) | Пересоздать затронутый сервис с его профилем; для `maintenance`/`public-dump` также пересоздать при изменении `DATABASE_URL`; для `WORKER_UID/GID` дополнительно поправить владельца bind-каталогов на хосте |
| `docker-compose.yml`: порты, volume, `user`, `cap_drop`, healthcheck, профили | Пересоздать затронутый сервис; профильные сервисы запускать с `--profile` |
| `nginx`: `APP_BIND_ADDRESS`, `NGINX_HTTP_PORT` | Пересоздать nginx. Изменения `nginx/nginx.conf` применяются через `docker compose exec nginx nginx -s reload` или пересоздание |
| `db`: `POSTGRES_*`, `DB_USER`, `DB_PASSWORD`, `DB_NAME` на существующем томе | **Пересоздание не поможет**: `POSTGRES_*` действует только при первичной инициализации. Меняйте пользователя/пароль/имя базы через SQL (`ALTER USER`, `ALTER DATABASE`), затем пересоздайте app и воркеры. `DB_PORT`/`DB_BIND_ADDRESS` требуют пересоздания `db` с кратким рестартом базы |
| `APP_REPLICAS` | `docker compose up -d --no-deps --scale app=N app`. `docker restart` не добавляет и не убирает реплики |
| Код или новый образ | `docker compose pull app`/`docker compose build app`, затем `up -d --force-recreate --no-deps app`. Миграции применяются при старте app; `docker restart` оставит старый образ |
| Пути `CATALOG_SYNC_EXPORT_DIR`, `BACKUP_DIR`, каталоги `public-dump` | Если путь не смонтирован в контейнер, одного env недостаточно: обновите volume в compose и пересоздайте сервис |
| `PUBLIC_BASE_URL` | Пересоздать app. `robots.txt`, `sitemap.xml`, `/docs`, `/privacy`, `/terms` читают значение в runtime; пересборка нужна только для статических metadata крайних страниц (`/auth/*`, `_not-found`) |

Если меняется адрес или порт базы (`DB_HOST`, `DB_PORT`), пересоздайте все сервисы, которые ходят в PostgreSQL: `app`, воркеры, `maintenance`, `public-dump` и `telegram-bot`.

После правок compose проверьте конфигурацию:

```bash
docker compose config >/dev/null && echo OK
```

`docker compose up -d SERVICE` без `--force-recreate` может не заметить изменение `env_file`; для гарантии используйте `--force-recreate`.

## Синхронизация каталога

Источник:

```bash
docker compose --profile sync-export run --rm catalog-sync-export \
  --role export --status
```

Цель:

```bash
docker compose --profile sync-import run --rm catalog-sync-import \
  --role import --status
```

Проверки источника:

```sql
SELECT count(*) FROM catalog_sync_outbox;
SELECT source_id, last_export_seq, updated_at FROM catalog_sync_state;
```

Проверки цели:

```sql
SELECT count(*), max(export_seq) FROM catalog_sync_applied;
```

Файлы:

```bash
ls -lh catalog-sync-exports/
cat catalog-sync-exports/manifest.json
```

Признаки проблемы:

- `catalog_sync_outbox` растёт и не уменьшается — экспорт не запускается или падает;
- `latest_seq` не меняется — нет изменений или экспорт заблокирован;
- цель не применяет файлы — неверный ключ, `schema_hash`, `source_id` или `prev_seq`;
- цель отстала больше retention — нужен новый полный дамп;
- после удаления на источнике строка осталась на цели — проверьте политику таблицы.

Подробнее: [Данные и обновления](data.md).

## Публичный дамп

По умолчанию `PUBLIC_DUMP_KEEP_LOCAL=false`: воркер загружает файлы на узел публикации и удаляет рабочий каталог. Локальный `./public-dumps` на источнике в этом режиме пуст. `PUBLIC_DUMP_RETENTION_COUNT=1` оставляет на узле публикации только актуальный дамп; манифест всегда указывает на него.

Проверка на узле публикации (значения из `PUBLIC_DUMP_REMOTE_*`):

```bash
ssh deploy@public.example.com 'ls -lh /srv/public-dumps'
ssh deploy@public.example.com 'cat /srv/public-dumps/manifest.json'
ssh deploy@public.example.com 'sha256sum /srv/public-dumps/latest.sql.gz'
ssh deploy@public.example.com 'readlink /srv/public-dumps/latest.sql.gz'
```

Сравните сумму с манифестом и убедитесь, что `latest.sql.gz` указывает на актуальный файл.

Если включён `PUBLIC_DUMP_KEEP_LOCAL=true`, в `./public-dumps` остаётся только версионный `.sql.gz`. Манифест и символическая ссылка `latest.sql.gz` при этом локально не создаются.

Если дамп не публикуется:

- проверьте `PUBLIC_DUMP_ENABLED`;
- проверьте SSH-ключ и `known_hosts`;
- проверьте права на удалённые каталоги;
- проверьте свободное место;
- посмотрите `docker compose --profile public-dump logs -f public-dump`.

## Плановые задания

Результаты некоторых заданий хранятся в `scheduled_job_runs`:

```sql
SELECT job_name, run_date, status, started_at, finished_at, error_message
FROM scheduled_job_runs
ORDER BY run_date DESC, started_at DESC
LIMIT 20;
```

Записи создают `maintenance`, `public-dump`, `daily_updater`, `metadata_worker`, `kp_description_worker`, `kp_audit_worker`, `people_enrichment` и `imdb_dataset_worker`. Остальные воркеры пишут результаты в свои таблицы и логи.

## Мониторинг

Минимальный набор:

- доступность `/openapi.json` и `/status`;
- `5xx` и `429` в логах;
- свободное место на диске;
- размер `catalog_sync_outbox`;
- задержка импорта изменений;
- ошибки провайдеров и исчерпание квот;
- время выполнения тяжёлых запросов;
- количество подключений к PostgreSQL.

Для внешнего мониторинга используйте HTTP-проверки и файл метрик. Не открывайте `/api/admin/*` без мастер-ключа.

## Плановые окна

Тяжёлые операции лучше выполнять в часы низкой нагрузки:

- `VACUUM FULL`;
- `REINDEX`;
- восстановление дампа;
- массовые импорты;
- обновление схемы;
- пересоздание публичного дампа.

Ежедневные воркеры и импорт каталога не требуют остановки API.
