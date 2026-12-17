# API

## Базовый адрес

```
https://api.example.com
```

Интерактивная документация: `/docs`. Спецификация OpenAPI 3.1: `/openapi.json`.

## Авторизация

Все методы, кроме `GET /api/v1/search/suggest` и служебных маршрутов `/api/v1/catalog-sync/*` (у них отдельный `X-Sync-Key`), требуют ключ. Поддерживаются заголовки:

```http
Authorization: Bearer <key>
```

```http
X-API-Key: <key>
```

Типы ключей:

| Ключ | Источник | Доступ |
| --- | --- | --- |
| Мастер-ключ | `API_KEYS` | Обычные методы API и административные маршруты |
| Пользовательский ключ | Личный кабинет | Обычные методы API |

Пользовательский ключ имеет префикс `kino_live_`, хранится в базе в виде хеша и может быть отозван. Мастер-ключ не следует использовать в браузере или мобильном приложении.

При отсутствии или неверном ключе возвращается:

```json
{
  "error": {
    "code": "UNAUTHORIZED",
    "message": "Pass a valid Bearer token or X-API-Key header"
  }
}
```

## Лимиты

По умолчанию:

- 8 запросов в секунду на IP;
- короткий burst до 2 дополнительных запросов;
- после 200 превышений за 10 минут IP блокируется на 30 минут;
- для отдельных пользовательских ключей может быть задан собственный лимит от 1 до 30 запросов в секунду.

Заголовки ответа:

| Заголовок | Значение |
| --- | --- |
| `X-RateLimit-Limit` | Базовый лимит |
| `X-RateLimit-Remaining` | Остаток в текущем окне |
| `X-RateLimit-Scope` | Область лимита, `ip` |
| `Retry-After` | Секунды до повтора при `429` |
| `X-Request-Id` | Идентификатор запроса для диагностики |

При превышении:

```json
{
  "error": {
    "code": "RATE_LIMITED",
    "message": "Too many requests"
  }
}
```

Дополнительные ограничения применяются на уровне nginx. Они защищают приложение от массовых запросов, но не заменяют клиентский backoff.

Ключ с лимитом 0 не ограничивается приложением, а свои адреса можно вывести из-под лимитов nginx; методы для серверов KinoGo (`/api/v1/kinogo/…`) описаны в [docs/kinogo.md](kinogo.md).

## CORS

API возвращает `Access-Control-Allow-Origin: *`. Разрешены заголовки `Authorization`, `X-API-Key`, `Content-Type`, `X-Request-Id`. Предварительный запрос `OPTIONS` возвращает `204`.

## Локализация

Язык задаётся заголовком `Accept-Language` или параметром `lang`.

```http
Accept-Language: ru
```

```http
Accept-Language: en-US,en;q=0.9
```

```http
GET /api/v1/titles/by/imdb/tt0137523?lang=ru
```

Правила:

- `lang` имеет приоритет над `Accept-Language`;
- поддерживаются `ru` и `en`;
- без языкового заголовка возвращается двуязычный ответ;
- с заголовком возвращается одна языковая ветка и объект `language` с фактическим языком и признаком `fallback`;
- пустые `tagline`, `trailers` и `description.short` не включаются;
- ответ содержит `Vary: Accept-Language`.

## Компактный ответ

Параметр `view=compact` включает компактную проекцию для поддерживаемых методов:

```http
GET /api/v1/titles?type=movie&limit=24&view=compact
```

В компактном ответе:

- у тайтлов остаются идентификаторы, название, год, жанры, страны, основной рейтинг и базовые постеры;
- у сезонов и эпизодов убираются описания и `scene_names`;
- у таймингов убираются `providerData` и `variants`;
- у подборок убирается `description`.

`view=compact` не сочетается с `include` на методах карточки. Для неподдерживаемых методов параметр игнорируется.

## Дополнительные блоки

Для карточки тайтла доступен `include`:

```
images,economics,facts,awards,premieres,relations,videos,staff
```

Пример:

```bash
curl -s "$API_BASE/api/v1/titles/by/kinopoisk/447301?include=images,economics,facts,awards,premieres,relations,videos,staff" \
  -H "Authorization: Bearer $API_KEY"
```

Для пакетного метода доступен `include=credits`.

## Пагинация

Списки используют `page` и `limit`:

```http
GET /api/v1/titles?page=2&limit=24
```

`limit` обычно ограничен 100 записями. Для ленты изменений используется курсор:

```http
GET /api/v1/changes?limit=500
```

Следующая страница:

```http
GET /api/v1/changes?cursor=<nextCursor>&limit=500
```

Курсор устойчив к изменению данных и не требует `OFFSET` на глубоких страницах.

## Ошибки

Формат:

```json
{
  "error": {
    "code": "INVALID_REQUEST",
    "message": "Parameter q must contain from 2 to 100 characters",
    "details": {}
  }
}
```

| Код | HTTP | Причина |
| --- | --- | --- |
| `UNAUTHORIZED` | 401 | Нет ключа или ключ недействителен |
| `FORBIDDEN` | 403 | Недостаточно прав |
| `NOT_FOUND` | 404 | Ресурс не найден |
| `INVALID_REQUEST` | 400 | Ошибка параметров |
| `RATE_LIMITED` | 429 | Превышен лимит |
| `IP_BANNED` | 403 | IP временно заблокирован |
| `DATABASE_UNAVAILABLE` | 503 | База недоступна |
| `UPSTREAM_UNAVAILABLE` | 503 | Внешний провайдер недоступен |
| `INTERNAL_ERROR` | 500 | Внутренняя ошибка |

Успешные и ошибочные ответы методов API содержат `X-Request-Id`. Указывайте его при обращении в поддержку.

## Методы

### Тайтлы

| Метод | Путь | Назначение |
| --- | --- | --- |
| GET | `/api/v1/titles` | Список тайтлов с фильтрами и сортировкой |
| GET | `/api/v1/titles/search` | Поиск по названию |
| GET | `/api/v1/search/suggest` | Подсказки поиска; без ключа |
| GET | `/api/v1/titles/latest` | Последние релизы |
| GET | `/api/v1/collections/{collection}` | Подборки Кинопоиска |
| GET | `/api/v1/collections/{source}/{id}` | Коллекция фильма (франшиза TMDB) |
| GET | `/api/v1/collections/tmdb/lists/{list}` | Динамический список TMDB |
| GET | `/api/v1/titles/by/{source}/{id}` | Карточка по внешнему ID |
| GET | `/api/v1/titles/by/{source}/{id}/credits` | Актёры и съёмочная группа |
| GET | `/api/v1/titles/by/{source}/{id}/skip-markers` | Тайминги фильма |
| POST | `/api/v1/titles/batch` | До 50 карточек за запрос |
| GET | `/api/v1/titles/{type}/{id}/similar` | Похожие тайтлы |
| GET | `/api/v1/titles/{type}/{id}/recommendations` | Рекомендации |
| GET | `/api/v1/titles/by/{source}/{id}/facts` | Факты и ляпы |
| GET | `/api/v1/titles/by/{source}/{id}/awards` | Награды и номинации |
| GET | `/api/v1/titles/by/{source}/{id}/box-office` | Бюджет и сборы |
| GET | `/api/v1/titles/by/{source}/{id}/premieres` | Премьеры и дистрибьюторы |
| GET | `/api/v1/titles/by/{source}/{id}/relations` | Связанные тайтлы |
| GET | `/api/v1/titles/by/{source}/{id}/videos` | Трейлеры и видео |
| GET | `/api/v1/titles/by/{source}/{id}/staff` | Съёмочная группа |

### Похожие и рекомендации

`/similar` и `/recommendations` сначала используют список TMDB, сохранённый в `title_tmdb_links`. Если TMDB вернул меньше `limit`, недостающие позиции добираются локальным скорингом по каталогу — максимум 60. Повторы исключаются, исходный тайтл в выдачу не попадает. `meta.source` показывает `tmdb`, `tmdb+local` или `local`; `meta.scoring` — использованную формулу. Параметр `limit` — от 1 до 60, по умолчанию 20.

`source`: `tmdb`, `kinopoisk`, `imdb`, `shikimori`, `myanimelist`, `tvdb`, `anidb`, `anilist`.

Для `source=tmdb` параметр `type` обязателен: `movie` или `tv`. Для остальных источников его можно не передавать. В путях `/api/v1/titles/{type}/{id}` и `/api/v1/tv/{id}` используется TMDB ID.

`collection`: `top250-movies`, `top250-tv`, `popular-movies`, `popular-tv`, `popular`.

TMDB-подборки:

- `/api/v1/collections/{source}/{id}` — коллекция (франшиза) фильма по внешнему идентификатору. Поддерживаются `source`: `tmdb`, `kinopoisk`, `imdb`, `shikimori`, `myanimelist`, `tvdb`, `anidb`, `anilist`. Для `source=tmdb` обязателен параметр `type=movie`; коллекции доступны только для фильмов. Возвращает упорядоченный список фильмов серии; для фильмов из каталога заполняются локальные названия, рейтинги, постеры, описание и идентификаторы.
- `/api/v1/collections/tmdb/lists/{list}` — динамические списки `trending-*`, `popular-movies`, `top-rated-movies`, `now-playing-movies`, `upcoming-movies`, `popular-tv`, `top-rated-tv`, `on-the-air-tv`, `airing-today-tv`; параметр `page` — от 1 до 500.

Для `GET /api/v1/titles` доступны фильтры `type`, `year`, `yearFrom`, `yearTo`, `genre`, `country`, `minRating`, `minVotes`, сортировка `sort`, направление `order` и пагинация `page`, `limit`. Полный список параметров с примерами — в `/docs`.

### Сериалы

| Метод | Путь | Назначение |
| --- | --- | --- |
| GET | `/api/v1/tv/by/{source}/{id}/seasons` | Сезоны сериала |
| GET | `/api/v1/tv/by/{source}/{id}/seasons/{season}/episodes` | Эпизоды сезона |
| GET | `/api/v1/tv/by/{source}/{id}/seasons/{season}/episodes/{episode}` | Отдельный эпизод |
| GET | `/api/v1/tv/by/{source}/{id}/seasons/{season}/episodes/{episode}/skip-markers` | Тайминги эпизода |
| GET | `/api/v1/tv/by/{source}/{id}/seasons/{season}/skip-markers` | Тайминги сезона пакетом |
| GET | `/api/v1/tv/{id}/next-episode` | Ближайший эпизод |
| GET | `/api/v1/tv/{id}/schedule` | Расписание выхода |

Параметр `providers` для таймингов: `auto`, `theintrodb`, `introdb_app`, `aniskip`, `skipdb`, `all` или список через запятую. `duration_ms` помогает выбрать вариант для конкретного релиза. `refresh=true` доступен только с мастер-ключом.

### Аниме

| Метод | Путь | Назначение |
| --- | --- | --- |
| GET | `/api/v1/anime` | Каталог аниме |
| GET | `/api/v1/titles/by/shikimori/{id}` | Карточка по Shikimori ID |
| GET | `/api/v1/titles/by/myanimelist/{id}` | Карточка по MyAnimeList ID |
| GET | `/api/v1/anime/mappings/by/{source}/{id}` | Маппинг TMDB, MAL, TVDB, AniDB, AniList, Kitsu |
| GET | `/api/v1/anime/mappings/by/{source}/{id}/episodes` | Серии с маппингом сцены |

Для `source=tmdb` в маппингах доступен фильтр `?type=movie|tv`.

### Персоны

| Метод | Путь | Назначение |
| --- | --- | --- |
| GET | `/api/v1/people` | Поиск персон по имени |
| GET | `/api/v1/people/by/{source}/{id}` | Персона по TMDB или Кинопоиску |
| GET | `/api/v1/people/{id}` | Персона по TMDB ID |
| GET | `/api/v1/people/{id}/filmography` | Фильмография |

`/api/v1/people?q=` ищет по началу имени, `q` — от 2 до 100 символов; `%` и `_` в нём обычные символы. Персона Кинопоиска, которой там нет, запоминается на сутки, а запросы к Кинопоиску идут из общей дневной квоты (`KP_DAILY_LIMIT`): когда она кончилась, ответ берётся из кэша или приходит 503.

### Каталог

| Метод | Путь | Назначение |
| --- | --- | --- |
| GET | `/api/v1/catalog/genres` | Жанры и количество тайтлов |
| GET | `/api/v1/catalog/countries` | Страны |
| GET | `/api/v1/catalog/years` | Годы выпуска |
| GET | `/api/v1/catalog/voiceovers` | Озвучки |
| GET | `/api/v1/catalog/filters` | Сводный справочник фильтров |
| GET | `/api/v1/releases/calendar` | Календарь релизов |

### Система

| Метод | Путь | Назначение |
| --- | --- | --- |
| GET | `/api/v1/stats` | Счётчики каталога |
| GET | `/api/v1/changes` | Лента изменений |
| GET | `/api/v1/catalog-sync/version` | Версия источника синхронизации |
| GET | `/api/v1/catalog-sync/manifest.json` | Манифест изменений |
| GET | `/api/v1/catalog-sync/files/{name}` | Файл изменений |

Маршруты `/api/v1/catalog-sync/*` предназначены для служебной синхронизации. Они требуют `X-Sync-Key` (`CATALOG_SYNC_EXPORT_KEY`); при пустом или placeholder-ключе доступ запрещён. `/version` и `/manifest.json` возвращают JSON, а `/files/{name}` отдаёт gzip-файл без `Content-Encoding`.

## Примеры

### Карточка

```bash
curl -s "$API_BASE/api/v1/titles/by/imdb/tt0137523" \
  -H "Authorization: Bearer $API_KEY" \
  -H "Accept-Language: ru"
```

### Поиск

```bash
curl -s "$API_BASE/api/v1/titles/search?q=matrix&type=movie&limit=10" \
  -H "Authorization: Bearer $API_KEY"
```

### Подсказки без ключа

```bash
curl -s "$API_BASE/api/v1/search/suggest?q=matrix&limit=5"
```

### Пакет

```bash
curl -s -X POST "$API_BASE/api/v1/titles/batch" \
  -H "Authorization: Bearer $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "items": [
      {"source": "tmdb", "id": "550", "type": "movie"},
      {"source": "kinopoisk", "id": "301"},
      {"source": "imdb", "id": "tt0110912"}
    ]
  }'
```

Порядок карточек в ответе соответствует порядку `items`. Максимум — 50 элементов.

### Изменения

```bash
curl -s "$API_BASE/api/v1/changes?limit=100" \
  -H "Authorization: Bearer $API_KEY"
```

Ответ содержит `data` и `meta.nextCursor`. Передавайте курсор в следующем запросе, пока `meta.hasMore` равно `true`.

## OpenAPI

Спецификация доступна по `/openapi.json` и содержит:

- пути и параметры;
- схемы ошибок;
- примеры ответов;
- информацию о локализации и `view=compact`;
- сервер из `PUBLIC_BASE_URL`.

Спецификация генерируется из `lib/api-catalog.ts`. При добавлении метода обновляйте каталог и тесты.
