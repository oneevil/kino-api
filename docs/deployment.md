# Развертывание

Документ описывает установку с Docker Compose, восстановление каталога, запуск воркеров, обновление и откат. Все команды выполняются из корня репозитория.

## Сценарии

### Один узел

На одной машине работают PostgreSQL, API, nginx, воркеры и обслуживание. Подходит для небольшой или средней установки.

### Источник и целевой узел

- **Источник** запускает воркеры, хранит эталонный каталог и формирует изменения.
- **Целевой узел** принимает изменения и обслуживает API.

Пользовательские аккаунты, ключи, сессии, кеши и метрики остаются локальными для каждого узла. Синхронизируется только каталог.

## Требования

- Linux-сервер с Docker Engine 24+ и Docker Compose v2.
- Не менее 4 ядер и 16 ГБ RAM для параметров PostgreSQL из примера. При меньшем объёме уменьшите `shared_buffers`, `effective_cache_size`, `work_mem` и `maintenance_work_mem` в `docker-compose.yml`.
- Свободное место под базу, дампы, резервные копии и файлы изменений.
- Доступ к полному дампу каталога.
- Домен и TLS-терминация на внешнем reverse proxy или балансировщике.

Проверка версий:

```bash
docker --version
docker compose version
```

## Способы установки

Есть два равнозначных способа.

### 1. Свой Docker Compose из репозитория

Вы клонируете репозиторий, копируете `docker-compose.example.yml` в `docker-compose.yml`, собираете образы локально и запускаете сервисы. Этот способ даёт полный контроль над воркерами и обновлениями.

```bash
git clone https://github.com/oneevil/kino-api.git
cd kino-api
cp .env.example .env
cp config/kino.example.yml config/kino.yml
cp docker-compose.example.yml docker-compose.yml
chmod 600 .env
chmod 640 config/kino.yml
sudo chgrp "${WORKER_GID:-1000}" config/kino.yml
docker compose build
docker compose up -d db app nginx
```

### 2. Готовый Docker-образ

Можно не собирать приложение, а скачать опубликованный образ:

```bash
docker pull ghcr.io/nikitagk22/kino-api:latest
```

В `docker-compose.yml` замените сборку `app` на готовый образ:

```yaml
services:
  app:
    image: ghcr.io/nikitagk22/kino-api:latest
```

`latest` указывает на последний стабильный релиз. Для воспроизводимой установки используйте точную версию, например `:1.2.3`. Готовый образ использует нейтральный `PUBLIC_BASE_URL=https://example.com`; укажите свой адрес в runtime `.env` — `https://domain` или `http://IP:PORT` (+ `ALLOW_INSECURE_HTTP=true` для HTTP). `robots.txt`, `sitemap.xml` и основные metadata читаются в runtime; пересборка не требуется.

База данных и каталог всё равно нужны отдельно: сначала восстановите публичный дамп. Миграции не создают базовую схему с нуля. Релизный образ должен содержать каталог `migrations`: при старте он применяет недостающие миграции до запуска Next.js (`RUN_MIGRATIONS_ON_START=true`). Если вы собираете образ вручную без каталога `migrations`, entrypoint пропускает шаг; тогда используйте свежий публичный дамп. Release workflow проверяет наличие `migrations/*.sql` и не публикует образ без них.

## Подготовка

```bash
git clone https://github.com/oneevil/kino-api.git
cd kino-api

cp .env.example .env
cp config/kino.example.yml config/kino.yml
cp docker-compose.example.yml docker-compose.yml
chmod 600 .env
chmod 640 config/kino.yml
sudo chgrp "${WORKER_GID:-1000}" config/kino.yml
```

`config/kino.yml` — основной файл настроек. `.env` — для Compose и как
fallback; при совпадении ключей побеждает YAML. Незаполненные обязательные
значения приведут к ошибке запуска. Реальный `config/kino.yml` не коммитится.

Воркеры запускаются от UID/GID из `WORKER_UID`/`WORKER_GID` (по умолчанию `1000`). Создайте каталоги и выдайте им права:

```bash
mkdir -p backups data public-dumps catalog-sync-exports audit
sudo chown -R "${WORKER_UID:-1000}:${WORKER_GID:-1000}" backups data public-dumps catalog-sync-exports audit
```

Для `public-dump` SSH-ключ должен быть читаем этим UID, а `public-dumps` — доступен на запись. Если воркеры не используются, эти каталоги можно не создавать.

Проверьте конфигурацию:

```bash
docker compose config >/dev/null && echo OK
```

## Переменные окружения

Полный список с пояснениями: [Конфигурация](configuration.md). Минимально проверьте:

| Переменная | Назначение |
| --- | --- |
| `DB_PASSWORD` | Пароль PostgreSQL |
| `DB_NAME` | Имя базы, по умолчанию `movies` |
| `DB_BIND_ADDRESS` | Адрес публикации PostgreSQL; по умолчанию `127.0.0.1` |
| `API_KEYS` | Мастер-ключи API через запятую |
| `PUBLIC_BASE_URL` | Адрес API, например `https://example.com` |
| `APP_BIND_ADDRESS` | Адрес, на котором nginx слушает порт |
| `NGINX_HTTP_PORT` | Порт nginx, по умолчанию `3000` |
| `APP_REPLICAS` | Количество реплик API |
| `DB_POOL_MAX` | Размер пула подключений на реплику |
| `TELEGRAM_BOT_USERNAME` | Имя бота без `@` |
| `TELEGRAM_BOT_TOKEN` | Токен бота |
| `TMDB_API_KEY`, `KP_API_KEY`, `OMDB_API_KEY`, `INTRODB_API_KEYS` | Ключи провайдеров |

Сгенерируйте мастер-ключ и пароль:

```bash
openssl rand -hex 32
```

Не используйте значения из `.env.example` в production.

## Запуск PostgreSQL

```bash
docker compose up -d db
```

Проверка:

```bash
docker compose exec -T db sh -c \
  'pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

По умолчанию порт PostgreSQL публикуется только на `127.0.0.1`. Не открывайте его в интернет.

## Восстановление дампа

Полный дамп содержит схему API, данные каталога, таблицу `api_migrations` и безопасные recommendation-функции/триггеры. Для чистой установки используется дамп; каталог `migrations` в репозитории нужен для обновления существующей базы и сборки образа. Дамп — снимок состояния, а не baseline миграций; применять к нему старые миграции не нужно.

### 1. Скачайте файлы

```bash
curl -fLO https://kinoapi.lampac.dev/downloads/catalog/latest.sql.gz
curl -fLO https://kinoapi.lampac.dev/downloads/catalog/manifest.json
```

### 2. Проверьте контрольную сумму

```bash
sha256sum latest.sql.gz
# macOS:
# shasum -a 256 latest.sql.gz
```

Сравните результат с полем `sha256` в `manifest.json`. Не восстанавливайте файл, если сумма не совпадает.

### 3. Восстановите в пустую базу

Остановите API и все сервисы, которые могут писать в базу, кроме `db`:

```bash
docker compose ps --services --status running \
  | grep -v '^db$' \
  | xargs -r -n1 docker compose stop
```

Восстановление:

```bash
gunzip -c latest.sql.gz | docker compose exec -T db sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1'
```

Если база уже содержит таблицы, `psql` завершится ошибкой `relation ... already exists`. Для новой установки можно пересоздать том:

```bash
docker compose down
rm -rf postgres_data
docker compose up -d db
```

Команда `rm -rf postgres_data` удаляет данные. Не выполняйте её на действующей установке без резервной копии.

### 4. Проверьте данные

```bash
docker compose exec -T db sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT count(*) FROM titles;"'
docker compose exec -T db sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT max(name) FROM api_migrations;"'
```

Число тайтлов должно быть больше нуля. Значение `max(name)` показывает последнюю миграцию источника; это снимок состояния, а не baseline для применения старых миграций.

## Запуск API

```bash
docker compose up -d --build app nginx
```

Проверка готовности:

```bash
curl -fsS http://127.0.0.1:3000/openapi.json >/dev/null && echo OK
curl -fsS http://127.0.0.1:3000/status >/dev/null && echo OK
```

Проверка API с ключом:

```bash
curl -fsS "http://127.0.0.1:3000/api/v1/stats" \
  -H "Authorization: Bearer $API_KEY"
```

`nginx` публикуется на `APP_BIND_ADDRESS:NGINX_HTTP_PORT`. Значение по умолчанию — `127.0.0.1:3000`; для внешнего доступа используйте reverse proxy с TLS.

## TLS и внешний адрес

Пример не содержит TLS-сертификатов. Рекомендуемая схема:

1. Внешний reverse proxy или балансировщик принимает HTTPS.
2. Он передаёт запросы на `127.0.0.1:3000`.
3. Передаются заголовки `Host`, `X-Real-IP`, `X-Forwarded-For`, `X-Forwarded-Proto`.
4. В `.env` установлены:

```dotenv
PUBLIC_BASE_URL=https://example.com
COOKIE_SECURE=true
ALLOW_INSECURE_HTTP=false
```

Без HTTPS приложение не сможет корректно выставлять защищённые cookie сессии. `ALLOW_INSECURE_HTTP=true` допустим только для локальной разработки.

## Воркеры источника

Воркеры запускаются профилем `updater`:

```bash
docker compose --profile updater up -d
```

Для этого на источнике должно быть:

```yaml
workers:
  daily-updater:
    enabled: true
```

`ENABLE_DAILY_UPDATER` читается supervisor-ом как значение по умолчанию,
если в `config/kino.yml` нет `workers.daily-updater.enabled`. Включайте
профиль `updater` только на узле, который должен пополнять каталог.

Обслуживание:

```bash
docker compose --profile maintenance up -d
```

Публикация полного дампа:

```bash
docker compose --profile public-dump up -d
```

Включайте `public-dump` только на источнике и только после настройки SSH-доступа к узлу публикации.

Назначение и расписание задач: [Воркеры](workers.md).

## Синхронизация каталога

Синхронизация работает по схеме «источник экспортирует — цель импортирует». Подробный формат: [Данные и обновления](data.md).

### Источник

```dotenv
CATALOG_SYNC_ENABLED=true
CATALOG_SYNC_ROLE=export
CATALOG_SYNC_EXPORT_ENABLED=true
CATALOG_SYNC_SERVER_ENABLED=true
CATALOG_SYNC_EXPORT_KEY=<длинный случайный ключ>
CATALOG_SYNC_EXPORT_DIR=/data/catalog-sync
```

Установите триггеры захвата изменений и включите capture:

```bash
docker compose --profile sync-export run --rm catalog-sync-export \
  --role export --install-triggers

docker compose --profile sync-export run --rm catalog-sync-export \
  --role export --enable-capture
```

Запуск экспорта:

```bash
docker compose --profile sync-export up -d
```

Сервис публикует файлы в `CATALOG_SYNC_EXPORT_DIR`. nginx источника должен разрешать доступ к `/api/v1/catalog-sync/` только доверенной сети. В `nginx/nginx.conf` по умолчанию разрешены приватные сети `10.0.0.0/8`, `172.16.0.0/12` и `192.168.0.0/16`; другие адреса без правки получат `403`.

### Целевой узел: публичное зеркало без ключа

Если промежуточный узел публикует полученные файлы статически, ключ не нужен:

```dotenv
CATALOG_SYNC_ENABLED=true
CATALOG_SYNC_ROLE=import
CATALOG_SYNC_IMPORT_ENABLED=true
CATALOG_SYNC_SOURCE_URL=https://api.example.com/downloads/catalog/updates
CATALOG_SYNC_SOURCE_KEY=
CATALOG_SYNC_BASE_DATE=<base_date из манифеста>
CATALOG_SYNC_BASE_SEQ=<base_seq из манифеста>
CATALOG_SYNC_BASE_SOURCE_ID=<source_id из манифеста>
```

Публичный экземпляр проекта доступен по адресу `https://kinoapi.lampac.dev/downloads/catalog/updates` — без ключа.

Импортёр сначала запрашивает `version`. У статического зеркала его нет (`404`), поэтому используется `manifest.json`; при каждом запуске манифест перепроверяется, а скачиваются только недостающие файлы. Публичная раздача идёт через nginx (`/downloads/catalog/updates/`), `CATALOG_SYNC_SERVER_ENABLED` на таком узле не требуется.

### Целевой узел: приватный API по ключу

```dotenv
CATALOG_SYNC_ENABLED=true
CATALOG_SYNC_ROLE=import
CATALOG_SYNC_IMPORT_ENABLED=true
CATALOG_SYNC_SOURCE_URL=http://source.internal:3000/api/v1/catalog-sync
CATALOG_SYNC_SOURCE_KEY=<ключ источника>
CATALOG_SYNC_BASE_DATE=<base_date из манифеста>
CATALOG_SYNC_BASE_SEQ=<base_seq из манифеста>
CATALOG_SYNC_BASE_SOURCE_ID=<source_id из манифеста>
```

Доступ к `/api/v1/catalog-sync/*` можно дополнительно ограничить на reverse proxy или network ACL. Это необязательно: маршрут уже защищён `X-Sync-Key`. По умолчанию nginx разрешает только приватные сети; если цель находится в другой сети, настройте `allow`/`deny` под свою инфраструктуру. Укажите в `CATALOG_SYNC_SOURCE_URL` адрес, доступный цели.

Запуск импорта:

```bash
docker compose --profile sync-import up -d
```

На целевом узле не запускайте экспорт и воркеры пополнения, если источник уже является эталоном каталога.

## Публикация дампа

Сервис `public-dump` собирает полный дамп и публикует его на отдельный узел по SSH. Он не предназначен для запуска на каждом целевом узле.

Основные параметры:

```dotenv
PUBLIC_DUMP_ENABLED=true
PUBLIC_DUMP_INTERVAL_DAYS=14
PUBLIC_DUMP_RUN_AT=08:00
PUBLIC_DUMP_TIMEZONE=Europe/Minsk
PUBLIC_DUMP_REMOTE_USER=deploy
PUBLIC_DUMP_REMOTE_HOST=public.example.com
PUBLIC_DUMP_REMOTE_DIR=/srv/public-dumps
PUBLIC_DUMP_REMOTE_STAGING=/srv/public-dump-staging
PUBLIC_DUMP_SSH_KEY_HOST=/path/on/host/id_ed25519
PUBLIC_DUMP_KNOWN_HOSTS_HOST=/path/on/host/known_hosts
PUBLIC_DUMP_URL=https://api.example.com/downloads/catalog/latest.sql.gz
PUBLIC_DUMP_MANIFEST_URL=https://api.example.com/downloads/catalog/manifest.json
PUBLIC_DUMP_UPDATES_URL=https://api.example.com/downloads/catalog/updates
```

Воркер:

- собирает SQL-дамп;
- удаляет служебные триггеры, функции и объекты, оставляя безопасные
  recommendation-функции и их триггеры;
- исключает данные пользователей, ключей, сессий, кешей, метрик и таблиц синхронизации;
- сжимает файл gzip;
- считает SHA-256;
- загружает файл и манифест через staging;
- атомарно переключает `latest.sql.gz`;
- хранит заданное число предыдущих версий.

Если публикация не нужна, не включайте профиль `public-dump`.

## Обновление

1. Сохраните резервную копию базы.
2. Получите новую версию кода.
3. Проверьте изменения в `.env.example`, `config/kino.example.yml` и при необходимости обновите `.env`/`config/kino.yml`. После изменения env пересоздайте затронутые сервисы с `--force-recreate --no-deps`: `docker restart` новые значения не применяет. Изменения `config/kino.yml` для воркеров и динамических настроек app применяются без пересоздания; матрица — в [operations.md](operations.md).
4. Если в обновлении есть миграции схемы, используйте релизный образ: он применит недостающие миграции при старте. Если вы собираете образ вручную без каталога `migrations`, пересоздайте базу из свежего публичного дампа. `catalog-sync` переносит только данные и не меняет схему. Для миграции `128` (новые поля TMDB) сначала примените миграцию на базе источника, затем обновляйте app и воркеры: новый API и `metadata_worker` читают новые колонки сразу. Старые target-базы без `128` при этом продолжают принимать catalog-sync: миграция и optional-колонки скрыты из legacy manifest, а новые файлы с дополнительными ключами совместимы со старым импортёром. Добавьте `tmdb-collections` в `config/kino.yml` на источнике и пересоздайте этот воркер (или используйте профиль `updater` в `docker-compose.example.yml`).
5. Соберите образы.
6. Перезапустите сервисы.
7. Проверьте `/openapi.json` и основные методы.

Пример:

```bash
git pull
docker compose build app
docker compose --profile updater build
docker compose up -d --remove-orphans
docker compose --profile updater up -d
docker compose --profile telegram up -d   # только если нужен Telegram-бот
```

Если `app` использует готовый образ:

```bash
docker compose pull app
docker compose up -d app
```

Перед обновлением сделайте резервную копию. Entrypoint образа применяет недостающие миграции при старте. Если миграций в образе нет, восстановите свежий дамп; не запускайте новый код на старой схеме.

Если используется синхронизация:

```bash
docker compose --profile sync-export up -d
docker compose --profile sync-import up -d
```

## Откат

Перед обновлением сохраните текущий образ:

```bash
docker tag kino-api:current kino-api:rollback
```

Если новая версия не прошла проверку:

```bash
docker tag kino-api:rollback kino-api:current
docker compose up -d --no-build app
```

Для отката схемы базы используйте резервную копию, снятую перед обновлением. Откат приложения без отката схемы возможен только при совместимых изменениях.

Если `app` запускается из готового образа, откат делается сменой тега в `docker-compose.yml`:

```yaml
services:
  app:
    image: ghcr.io/nikitagk22/kino-api:<предыдущая-версия>
```

Затем:

```bash
docker compose pull app
docker compose up -d --no-deps app
```

## Резервные копии

Сервис `maintenance` создаёт резервные копии в `./backups`:

```dotenv
BACKUP_DIR=/backups
BACKUP_RETENTION_DAYS=14
BACKUP_RETENTION_COUNT=3
BACKUP_INTERVAL_DAYS=2
```

Формат — `pg_dump --format=custom`. Кешевые таблицы исключаются и восстанавливаются по мере запросов.

Ручной запуск:

```bash
docker compose --profile maintenance run --rm \
  --entrypoint node maintenance scripts/maintenance.mjs
```

Восстановление копии:

```bash
docker compose ps --services --status running \
  | grep -v '^db$' \
  | xargs -r -n1 docker compose stop

docker compose exec -T db sh -c \
  'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists' \
  < backups/kino-api-YYYYMMDDTHHMMSSZ.dump
docker compose start app nginx
```

`--clean` удаляет существующие объекты. Перед восстановлением убедитесь, что копия корректна.

## Чек-лист

- [ ] `.env` заполнен, значения из примеров заменены.
- [ ] `config/kino.yml` создан из примера и проверен `python3 scripts/kino_config.py --check` (если используется).
- [ ] `DB_BIND_ADDRESS` не публикует PostgreSQL в интернет.
- [ ] `PUBLIC_BASE_URL` использует HTTPS.
- [ ] `COOKIE_SECURE=true`, `ALLOW_INSECURE_HTTP=false`.
- [ ] `API_KEYS` содержит длинные случайные ключи.
- [ ] Дамп восстановлен, `titles` не пуста.
- [ ] `/openapi.json` и `/status` отвечают.
- [ ] На источнике включены нужные профили воркеров.
- [ ] На цели настроены `CATALOG_SYNC_BASE_*` из манифеста.
- [ ] Резервные копии создаются и проверены.
- [ ] Служебные маршруты синхронизации недоступны из интернета.
