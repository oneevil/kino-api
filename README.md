# Kino API

Каталог фильмов, сериалов, аниме, персон, сезонов и эпизодов с публичным JSON API, PostgreSQL и фоновым обогащением данных.

Это форк [nikitagk22/kino-api](https://github.com/nikitagk22/kino-api): к каталогу добавлены раздачи с торрент-трекеров, дорожки раздач и сиды, панель администратора и методы для серверов KinoGo. Наш экземпляр — главный для форков: с него берут полный дамп и изменения каталога.

![Next.js](https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)

Проект состоит из API на Next.js, схемы PostgreSQL, набора Python-воркеров для пополнения каталога, Telegram-бота для авторизации, а также механизмов публикации полного дампа и обновлений каталога два раза в день.

## Главный экземпляр

- API: https://api.kinom.net
- Полный дамп: https://api.kinom.net/downloads/catalog/latest.sql.gz
- Манифест дампа: https://api.kinom.net/downloads/catalog/manifest.json
- Изменения каталога: https://api.kinom.net/downloads/catalog/updates
- Исходный код: https://github.com/oneevil/kino-api

Доступ к экземпляру открыт только с разрешённых IP-адресов. Для собственного экземпляра используйте инструкции ниже: база восстанавливается из полного дампа и дальше догоняет главный экземпляр файлами изменений.

Апстрим проекта: https://kinoapi.lampac.dev, исходный код https://github.com/nikitagk22/kino-api. Его дамп не содержит раздач и дорожек, а файлы изменений не подходят к базе, восстановленной из нашего дампа.

## Что добавлено в форке

- раздачи с трекеров (`releases`): обход rutor, megapeer, bitru, noname-club, selezen, rutracker, kinozal, lostfilm, tapochek, teamhd, pornolab, torrentby, ultradox — пакет `kinogo/`, воркер `trackers-crawl`;
- дорожки раздач (`probes`, `probe_tracks`, `probe_refs`): серверы KinoGo присылают разбор раздач, воркер `probes-inbox` публикует их в каталог;
- сиды раздач от серверов KinoGo;
- методы для серверов KinoGo: `/api/v1/kinogo/rpc/<fn>` и проксирование TMDB `/api/v1/kinogo/tmdb/<path>`;
- панель администратора `/admin`: настройки `config/kino.yml`, воркеры, провайдеры, синхронизация, трекеры, журнал изменений;
- миграции `migrations/kg_*.sql` для таблиц форка.
- ключ без лимита (`rate_limit` 0) и исключение своих серверов KinoGo из лимитов nginx по IP.

Подробно всё это описано в [docs/kinogo.md](docs/kinogo.md). Воркеры форка запускаются через тот же `worker_gate` (`kinogo/gate.py` добавляет их к списку задач); скрипты апстрима не меняются.

Свой сервер KinoGo, который ходит в API много и сразу (холодный экран — сотня запросов за секунду), упрётся не в ключ, а в защиту nginx: 30 запросов в секунду с IP. Его адрес впишите в `nginx/limit-exempt/<имя>.conf` строкой `<адрес> 1;` (пример: `nginx/limit-exempt/example.conf.example`) и перечитайте nginx: `docker compose exec nginx nginx -s reload`. Эти файлы в git не попадают.

## Возможности

- карточки фильмов и сериалов: названия, описания, жанры, страны, рейтинги, постеры, трейлеры, премьеры и сборы;
- сезоны, эпизоды, расписание выхода и тайминги заставок, рекапов и титров;
- персоны, фильмографии и состав съёмочных групп;
- аниме: Shikimori, MyAnimeList, AniDB, AniList, TVDB, Kitsu и маппинги сезонов;
- поиск, фильтры, подборки, рекомендации и лента изменений;
- локализация ответов на русский и английский язык;
- публичный PostgreSQL-дамп и инкрементальные обновления каталога;
- фоновые воркеры TMDB, Кинопоиска, IMDb, OMDb, IntroDB, SkipDB, AniSkip и Alloha;
- Telegram-авторизация; API-ключи в личном кабинете; админ-панель `/account` и `/admin/ips`.

## Документация

| Раздел | Содержание |
| --- | --- |
| [Быстрый старт](docs/quickstart.md) | Первый запрос к API и запуск собственного экземпляра |
| [Архитектура](docs/architecture.md) | Компоненты, роли узлов и потоки данных |
| [Развертывание](docs/deployment.md) | Подготовка сервера, восстановление дампа, запуск и обновление |
| [Конфигурация](docs/configuration.md) | `config/kino.yml`, переменные окружения и профили Docker Compose |
| [API](docs/api.md) | Авторизация, лимиты, локализация и список методов |
| [Форк для KinoGo](docs/kinogo.md) | Раздачи и дорожки, методы для серверов KinoGo, лимиты, панель `/admin` |
| [Данные и обновления](docs/data.md) | Дамп, манифест, инкрементальная синхронизация |
| [Воркеры](docs/workers.md) | Назначение, расписание и запуск фоновых задач |
| [Эксплуатация](docs/operations.md) | Проверка состояния, логи, резервные копии, обновление |
| [Разработка](docs/development.md) | Локальная среда, тесты и структура проекта |
| [Безопасность](docs/security.md) | Секреты, ключи, доступ к БД и публикация данных |
| [Решение проблем](docs/troubleshooting.md) | Типовые ошибки и способы диагностики |

Полный индекс документации: [docs/README.md](docs/README.md).

В работающем приложении доступны интерактивная документация `/docs` и OpenAPI 3.1 по адресу `/openapi.json`.

## Быстрый старт

### Для пользователя API

1. Получите API-ключ в личном кабинете после входа через Telegram. Бот используется только для авторизации и не управляет ключами.
2. Передайте ключ в заголовке `Authorization: Bearer <key>` или `X-API-Key: <key>`.
3. Выполните запрос:

```bash
curl -s "https://api.example.com/api/v1/titles/by/imdb/tt0137523" \
  -H "Authorization: Bearer $API_KEY" \
  -H "Accept-Language: ru"
```

Публичный поиск подсказок доступен без ключа:

```bash
curl -s "https://api.example.com/api/v1/search/suggest?q=matrix&limit=5"
```

### Для собственного экземпляра

Для установки нужен публичный дамп: в нём есть базовая схема и данные каталога. Миграции из репозитория только обновляют уже восстановленную базу и не создают схему с нуля.

```bash
git clone https://github.com/oneevil/kino-api.git
cd kino-api

cp .env.example .env
cp config/kino.example.yml config/kino.yml
cp docker-compose.example.yml docker-compose.yml
chmod 600 .env
chmod 640 config/kino.yml
sudo chgrp "${WORKER_GID:-1000}" config/kino.yml
# заполните config/kino.yml и .env: пароли, PUBLIC_BASE_URL, API_KEYS и ключи провайдеров

curl -fLO https://api.kinom.net/downloads/catalog/latest.sql.gz
curl -fLO https://api.kinom.net/downloads/catalog/manifest.json

docker compose up -d db
gunzip -c latest.sql.gz | docker compose exec -T db sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1'

docker compose up -d --build app nginx
curl -fsS http://127.0.0.1:3000/openapi.json >/dev/null && echo OK
```

Полная инструкция, включая воркеры, синхронизацию и публикацию дампа: [docs/deployment.md](docs/deployment.md).

## Развертывание

Минимальный порядок:

1. Подготовьте `config/kino.yml`, `.env` и `docker-compose.yml` из примеров.
2. Запустите PostgreSQL и восстановите публичный дамп.
3. Соберите и запустите `app` и `nginx`.
4. Проверьте `/openapi.json` и `/status`.
5. Для узла-источника включите воркеры и экспорт каталога.
6. Для целевого узла настройте импорт изменений каталога.

Не запускайте `docker compose up -d` без проверки `.env`: пример содержит заполнители. Сервис `telegram-bot` вынесен в профиль `telegram`; для входа через Telegram запускайте `docker compose --profile telegram up -d telegram-bot`. Для запуска только API используйте `docker compose up -d db app nginx`.

Подробности: [docs/deployment.md](docs/deployment.md), [docs/configuration.md](docs/configuration.md).

## Docker-образы

```bash
docker build -t kino-api:local .
docker build -f Dockerfile.updater -t kino-api-workers:local .
docker build -f Dockerfile.maintenance -t kino-api-maintenance:local .
docker build -f Dockerfile.introdb-worker -t kino-api-introdb:local .
docker build -f Dockerfile.telegram-bot -t kino-api-telegram:local .
```

`docker-compose.example.yml` собирает сервисы из этих Dockerfile. Для `app`, `catalog-sync-*` и `maintenance`/`public-dump` заданы теги `:current`. В runtime нужны `config/kino.yml` (рекомендуется) и `.env` как fallback; оба примера — только шаблоны.

Готовый образ апстрима (`ghcr.io/nikitagk22/kino-api`) не содержит изменений форка: панели, методов KinoGo и миграций `kg_*`. Собирайте образы из этого репозитория.

Готовый образ использует нейтральный `PUBLIC_BASE_URL=https://example.com`. Укажите в `.env` адрес, по которому доступен API: `https://domain` или `http://IP:PORT` (для HTTP включите `ALLOW_INSECURE_HTTP=true`). `robots.txt`, `sitemap.xml` и основные metadata читаются в runtime, пересборка не требуется.

Если нужно запечь другой адрес в служебные статические metadata, можно пересобрать:

```bash
docker build --build-arg PUBLIC_BASE_URL=https://example.com -t kino-api:local .
```

Образ приложения при старте применяет миграции из каталога `migrations` (`RUN_MIGRATIONS_ON_START=true` по умолчанию). Релизный workflow не публикует образ без `migrations/*.sql`; если образ собран вручную без миграций, entrypoint пропускает этот шаг.

## Данные

Полный дамп содержит схему API, данные каталога, раздачи и дорожки (`releases`, `probes`, `probe_tracks`, `probe_refs`). Пользовательские аккаунты, API-ключи, сессии, кеши, метрики, данные служебных таблиц синхронизации, а также учётные записи и cookies трекеров в дамп не попадают; соответствующие таблицы остаются пустыми.

| Файл | Назначение |
| --- | --- |
| `/downloads/catalog/latest.sql.gz` | Полный дамп для первоначальной установки или восстановления; для скриптов берите версионированный `download_url` из манифеста |
| `/downloads/catalog/manifest.json` | Контрольная сумма, размер, версия схемы и базовые параметры синхронизации |
| `/downloads/catalog/updates/manifest.json` | Манифест изменений каталога (каждые 6 часов) |
| `/downloads/catalog/updates/files/<name>` | Неизменяемые gzip-файлы изменений |

Полный дамп собирается раз в 14 дней, изменения каталога публикуются каждые 6 часов (00:00, 06:00, 12:00, 18:00 по Europe/Istanbul) и хранятся 30 дней. В изменения входят те же таблицы, что и в дамп, включая раздачи и дорожки.

Чтобы форк догонял главный экземпляр, после восстановления дампа включите импорт в `config/kino.yml`:

```yaml
sources:
  catalog_sync:
    enabled: true
    role: import
    import_enabled: true
    source_url: https://api.kinom.net/downloads/catalog/updates
    source_key: ""
    tables: "titles,seasons,episodes,cast_crew,movie_cast,title_kp_rich,item_title_aliases,title_tmdb_links,kp_collections,kp_external_ids,kp_season_cards,kp_persons,aniskip_segments,skip_timestamps,skip_timestamp_cuts,skip_timestamp_providers,anime_mappings,anime_fillers,xem_series,xem_episode_mappings,imdb_id_aliases,releases,probes,probe_tracks,probe_refs"
    base_source_id: <catalog_sync.source_id из manifest.json>
    base_seq: <catalog_sync.base_seq из manifest.json>
    base_date: <catalog_sync.base_date из manifest.json>
```

и `workers.catalog-sync-import.enabled: true`. Воркеры пополнения каталога и обход трекеров на форке держите выключенными: импорт перезаписывает строки целиком, и записи форка в те же таблицы конфликтуют с ним. Серверы KinoGo, подключённые к форку, должны отправлять сиды и дорожки на главный экземпляр — иначе они не попадут в каталог. Ключ не нужен; формат и порядок применения описаны в [docs/data.md](docs/data.md).

## Архитектура

```text
Клиент -> nginx -> Next.js API -> PostgreSQL
                         |
                         +-> внешние API (TMDB, Кинопоиск, IMDb, OMDb, IntroDB, SkipDB, AniSkip)
                         |
Фоновые воркеры --------> PostgreSQL
```

- `app` — API, сайт, `/docs`, `/openapi.json`, авторизация и личный кабинет.
- `db` — PostgreSQL 16, основной каталог.
- `nginx` — reverse proxy, кеш статики, ограничения и раздача файлов дампа.
- `updater` и остальные профили `updater` — пополнение каталога.
- `catalog-sync-export` / `catalog-sync-import` — обмен изменениями между узлами.
- `maintenance` — очистка, резервные копии и метрики.
- `public-dump` — сборка и публикация полного дампа.
- `telegram-bot` — вход в личный кабинет.

Подробнее: [docs/architecture.md](docs/architecture.md).

## Тесты

```bash
test -f .env || cp .env.example .env
python3 -m unittest discover -s tests -t .
npx vitest run
npx tsc --noEmit
npm run build
```

Dockerfile собирает приложение с временным `.env` из `.env.example`; в runtime нужны реальный `.env` и, при использовании, `config/kino.yml`. `npm run build` читает `.env`, поэтому для локальной проверки сборки нужен полный набор переменных. Для локальной разработки используйте [docs/development.md](docs/development.md).

## Безопасность

- Не коммитьте `.env`, `config/kino.yml`, API-ключи, пароли, SSH-ключи и токены. В Git попадает только `config/kino.example.yml`.
- Не публикуйте базу данных в интернет; по умолчанию порт PostgreSQL публикуется только на `127.0.0.1`.
- Для production используйте HTTPS, `COOKIE_SECURE=true` и `ALLOW_INSECURE_HTTP=false`.
- `DISABLE_API_AUTH=true` допустим только в локальной среде.
- Перед публикацией дампа проверьте список таблиц и столбцов: воркер исключает служебные данные, но конфигурация публикации остаётся ответственностью оператора.

Подробнее: [docs/security.md](docs/security.md).

## Структура проекта

| Путь | Назначение |
| --- | --- |
| `app/` | Страницы Next.js и маршруты API |
| `components/` | Интерфейс сайта и документации |
| `lib/` | Серверная логика: БД, авторизация, кеш, API, синхронизация |
| `scripts/` | Воркеры, общие модули, обслуживание, экспорт и публикация дампа |
| `docs/` | Документация |
| `telegram_bot/` | Telegram-бот авторизации |
| `nginx/` | Конфигурация reverse proxy |
| `tests/` | Поведенческие и контрактные тесты |
| `migrations/` | Схема базы и миграции |
| `docker-compose.example.yml` | Пример инфраструктуры без секретов |

## Ограничения

- Схема базы поставляется в дампе; для чистой установки нужен доступ к полному дампу.
- Часть данных зависит от внешних провайдеров и их квот.
- Тайминги и изображения могут отсутствовать для отдельных тайтлов.
- Публичный дамп не содержит пользовательских данных и не предназначен для восстановления аккаунтов или ключей.

## Атрибуция данных

This product uses the TMDB API but is not endorsed or certified by TMDB.

Данные Кинопоиска, IMDb, OMDb и других провайдеров используются по условиям соответствующих сервисов. Оператор собственного экземпляра отвечает за соблюдение этих условий и прав на публикацию дампа.

## Лицензия

Copyright (C) 2026 nikitagk22; изменения форка — Copyright (C) 2026 oneevil.

Проект распространяется под [GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0-only).

Исходный код: https://github.com/oneevil/kino-api (апстрим: https://github.com/nikitagk22/kino-api)
