# Разработка

## Требования

- Node.js 22;
- Python 3.12+;
- PostgreSQL 16;
- Docker и Docker Compose для проверки контейнеров;
- доступ к полному дампу каталога или к тестовой базе.

## Локальная среда

```bash
git clone https://github.com/oneevil/kino-api.git
cd kino-api
npm ci
cp .env.example .env
cp docker-compose.example.yml docker-compose.yml
chmod 600 .env
```

Для запуска приложения на хосте укажите локальные адреса:

```dotenv
DATABASE_URL=postgresql://postgres:<password>@localhost:5432/movies
PUBLIC_BASE_URL=http://localhost:3000
ALLOW_INSECURE_HTTP=true
COOKIE_SECURE=false
```

Запустите PostgreSQL и восстановите дамп:

```bash
docker compose up -d db
curl -fLO https://api.example.com/downloads/catalog/latest.sql.gz
gunzip -c latest.sql.gz | docker compose exec -T db sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1'
```

Запуск Next.js:

```bash
npm run dev
```

Приложение будет доступно на `http://localhost:3000`, документация — на `/docs`.

## Проверки

Перед отчётом о готовности:

```bash
test -f .env || cp .env.example .env
python3 -m unittest discover -s tests -t .
npx vitest run
npx tsc --noEmit
npm run build
```

Дополнительно:

```bash
npm run lint
npm run check
```

`npm run check` выполняет lint, typecheck, тесты и сборку.

`next build` читает `.env` и требует полный набор переменных, который используется в `lib/lazy-cache.ts` и других модулях. Если локальный `.env` сокращён, для проверки сборки можно временно использовать `.env.example`. Не коммитьте временный `.env`.

## Docker

```bash
docker build -t kino-api:local .
docker build -f Dockerfile.updater -t kino-api-workers:local .
docker build -f Dockerfile.maintenance -t kino-api-maintenance:local .
docker build -f Dockerfile.introdb-worker -t kino-api-introdb:local .
docker build -f Dockerfile.telegram-bot -t kino-api-telegram:local .
```

`Dockerfile` собирает приложение с временным `.env` из `.env.example`. В runtime нужен реальный `.env`.

## Структура кода

| Путь | Содержимое |
| --- | --- |
| `app/` | Страницы Next.js и маршруты `/api` |
| `app/api/v1/[...path]/route.ts` | Основной обработчик публичного API |
| `app/docs/` | Интерактивная документация |
| `app/openapi.json/` | Генерация OpenAPI 3.1 |
| `components/` | Интерфейс сайта, документации и кабинета |
| `lib/api-catalog.ts` | Каталог методов API и примеры ответов |
| `lib/db.ts` | Подключение к PostgreSQL |
| `lib/http.ts` | Авторизация, ошибки, JSON и CORS |
| `lib/rate-limit.ts` | Лимиты и блокировки IP |
| `lib/catalog-sync.ts` | Отдача файлов синхронизации |
| `lib/lazy-cache.ts` | Ленивое обогащение |
| `lib/resource-views.ts` | Проекции `view=full` и `view=compact` |
| `scripts/` | Воркеры, общие модули, обслуживание, экспорт и публикация дампа |
| `docs/` | Документация |
| `telegram_bot/` | Бот авторизации |
| `nginx/` | Конфигурация reverse proxy |
| `tests/` | Поведенческие и контрактные тесты |

## Добавление метода API

1. Добавьте описание в `lib/api-catalog.ts`:

- `id`;
- `category`;
- `title`;
- `description`;
- `method`;
- `path`;
- `examplePath`;
- параметры;
- пример ответа.

2. Добавьте обработку в `app/api/v1/[...path]/route.ts`.
3. Проверьте авторизацию и лимиты.
4. Добавьте тест в `tests/api-catalog.test.ts` или отдельный тест поведения.
5. Проверьте `/docs` и `/openapi.json`.
6. Убедитесь, что пример ответа не содержит реальных ключей и персональных данных.

Каталог методов используется одновременно сайтом, OpenAPI и интерактивной документацией. Дублировать описания в других местах не нужно.

## Добавление воркера

1. Создайте модуль в `scripts/`: там лежат и воркеры, и общие библиотеки.
2. Читайте конфигурацию из переменных окружения.
3. Поддержите `--once` и `--daemon`, если задача работает по расписанию.
4. Добавьте сервис в `docker-compose.example.yml` с профилем.
5. Опишите переменные в `.env.example`.
6. Добавьте поведенческий тест в `tests/`.
7. Обновите [Воркеры](workers.md) и [Конфигурация](configuration.md).

Воркеры запускаются как `python scripts/<name>.py`. При таком запуске каталог `scripts/` попадает в `sys.path`, поэтому общие модули импортируются по имени файла.

Воркеры не должны писать в базу без проверки входных данных и не должны перезаписывать непустые значения пустыми.

## Миграции и локальные файлы

Каталог `migrations/` входит в репозиторий: образ применяет недостающие миграции при старте к базе, восстановленной из публичного дампа. Миграции не создают базовую схему с нуля. Новую миграцию добавляйте отдельным файлом с последовательным номером и покрывайте изменение поведенческим тестом.

Не коммитьте:

- `.env` и другие файлы с секретами;
- локальный `docker-compose.yml`;
- скрипты деплоя и другие файлы конкретного сервера.

Для чистой установки используйте публичный дамп: он уже содержит схему и таблицу `api_migrations`, поэтому старые миграции к нему не применяются. Пустая база не является baseline: миграции не создают базовую схему с нуля.

## Стиль документации

- Документация на русском языке.
- Сухой технический стиль, без рекламных формулировок.
- Команды должны быть воспроизводимыми.
- Примеры используют условные домены и заполнители.
- Секреты, реальные IP и внутренние имена хостов в документацию не попадают.
- После изменения поведения обновляйте README и соответствующий документ в `docs/`.

## Проверка перед Pull Request

- [ ] `python3 -m unittest discover -s tests -t .`
- [ ] `npx vitest run`
- [ ] `npx tsc --noEmit`
- [ ] `npm run build`
- [ ] `npm run lint`
- [ ] нет секретов и локальных файлов в diff;
- [ ] документация обновлена;
- [ ] примеры API проверены;
- [ ] новые переменные добавлены в `.env.example`.

## Отладка

API:

```bash
npm run dev
curl -s http://localhost:3000/openapi.json | head
```

База:

```bash
docker compose exec db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

Контейнеры:

```bash
docker compose ps
docker compose logs -f app
docker compose --profile updater logs -f metadata-worker
```

Типовые ошибки: [Решение проблем](troubleshooting.md).
