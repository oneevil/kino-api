import { endpoints, localizedEndpointIds } from "../../lib/api-catalog";
import { projectPayload } from "../../lib/resource-views";

type ParameterSchema = {
  type?: string;
  enum?: string[];
  format?: string;
  oneOf?: ParameterSchema[];
};

function bodySchema(endpointId: string): Record<string, unknown> {
  if (endpointId !== "titles-batch") return { type: "object" };
  return {
    type: "object",
    required: ["items"],
    additionalProperties: false,
    properties: {
      items: {
        type: "array",
        minItems: 1,
        maxItems: 50,
        items: {
          type: "object",
          required: ["source", "id"],
          additionalProperties: false,
          properties: {
            source: {
              type: "string",
              enum: ["tmdb", "kinopoisk", "imdb", "shikimori", "myanimelist", "tvdb", "anidb", "anilist"],
              description: "Система идентификаторов.",
            },
            id: { type: "string", description: "Внешний ID (числовой, для IMDb — формат tt..., для Кинопоиска допускается префикс kp)." },
            type: {
              type: "string",
              enum: ["movie", "tv"],
              description: "Тип контента. Обязателен только для source=tmdb; для Kinopoisk, IMDb, Shikimori, MyAnimeList, TVDB, AniDB и AniList его можно не передавать.",
            },
          },
        },
      },
    },
  };
}

function parameterExample(example: unknown, type: string): unknown {
  if (example === undefined) return undefined;
  if (type === "integer" && typeof example === "string" && /^-?\d+$/.test(example)) {
    return parseInt(example, 10);
  }
  if (type === "number" && typeof example === "string" && !isNaN(Number(example))) {
    return Number(example);
  }
  return example;
}

function parameterSchema(type: string): ParameterSchema {
  const choices = type.split("|").map((value) => value.trim());
  if (choices.length > 1 && !choices.some((value) => ["string", "integer", "number"].includes(value))) {
    // A comma-separated list (for example providers=theintrodb,skipdb) cannot
    // be represented as a closed enum; keep it a string and document values
    // in the parameter description.
    if (choices.some((value) => value === "comma-separated" || value.includes(","))) {
      return { type: "string" };
    }
    return { type: "string", enum: choices };
  }
  if (choices.length > 1) {
    return { oneOf: choices.map((choice) => parameterSchema(choice)) };
  }
  if (type === "integer") return { type: "integer" };
  if (type === "number") return { type: "number" };
  if (type === "date") return { type: "string", format: "date" };
  if (type === "date-time") return { type: "string", format: "date-time" };
  return { type: "string" };
}

export function GET() {
  const paths = Object.fromEntries(endpoints.map((endpoint) => {
    const localized = localizedEndpointIds.has(endpoint.id);
    return [endpoint.path, {
    [endpoint.method.toLowerCase()]: {
      operationId: endpoint.id,
      summary: endpoint.title,
      description: endpoint.description,
      tags: [endpoint.category],
      security: endpoint.public ? [{ bearerAuth: [] }, { apiKeyAuth: [] }, {}] : [{ bearerAuth: [] }, { apiKeyAuth: [] }],
      parameters: (endpoint.params ?? []).map((param) => ({
        name: param.name,
        in: param.in,
        required: param.in === "path" || (param.required ?? false),
        description: param.description,
        schema: parameterSchema(param.type),
        example: parameterExample(param.example, param.type),
        ...(param.xRequiredWhen ? { "x-required-when": param.xRequiredWhen } : {}),
      })),
      ...(endpoint.body ? {
        requestBody: {
          required: true,
          content: { "application/json": { schema: bodySchema(endpoint.id), example: endpoint.body } },
        },
      } : {}),
      responses: {
        "200": {
          description: "Successful response",
          headers: {
            "X-Request-Id": { description: "Request identifier for diagnostics", schema: { type: "string" } },
            "X-RateLimit-Limit": { description: "Requests allowed per second per IP; a short burst allowance is also applied", schema: { type: "integer" } },
            "X-RateLimit-Remaining": { description: "Requests remaining in the current window", schema: { type: "integer" } },
            "X-RateLimit-Scope": { description: "Rate limit scope (ip)", schema: { type: "string", enum: ["ip"] } },
            ...(localized ? {
              "Vary": { description: "Response varies by Accept-Language", schema: { type: "string", enum: ["Accept-Language"] } },
            } : {}),
          },
          content: {
            "application/json": endpoint.view ? {
              examples: {
                default: { summary: "Полный ответ", value: endpoint.response },
                compact: {
                  summary: "Ответ при view=compact",
                  value: projectPayload(endpoint.response, endpoint.view),
                },
              },
            } : { example: endpoint.response },
          },
        },
        "400": { description: "Invalid request", content: { "application/json": { schema: { $ref: "#/components/schemas/Error" } } } },
        ...(endpoint.public ? {} : { "401": { description: "Invalid API key", content: { "application/json": { schema: { $ref: "#/components/schemas/Error" } } } } }),
        "404": { description: "Resource not found", content: { "application/json": { schema: { $ref: "#/components/schemas/Error" } } } },
        "429": {
          description: "Rate limit exceeded: 8 requests per second per IP (a short burst allowance is included)",
          headers: { "Retry-After": { description: "Seconds before retrying", schema: { type: "integer" } } },
          content: { "application/json": { schema: { $ref: "#/components/schemas/Error" } } },
        },
        "413": { description: "Request body is too large", content: { "application/json": { schema: { $ref: "#/components/schemas/Error" } } } },
        "503": { description: "Service temporarily unavailable", content: { "application/json": { schema: { $ref: "#/components/schemas/Error" } } } },
      },
    },
  }];
  }));

  return Response.json({
    openapi: "3.1.0",
    info: {
      title: "Kino API",
      version: "1.0.0",
      license: { name: "AGPL-3.0-only", url: "https://github.com/oneevil/kino-api/blob/main/LICENSE" },
      description: "API каталога фильмов, сериалов, персон и таймингов.\n\nЛокализация: `Accept-Language` (`ru`/`en`, регион, q-веса) или `lang` выбирает язык карточки. Без заголовка возвращается двуязычный ответ. С заголовком возвращается одна языковая ветка и объект `language` с фактическим языком полей и признаком `fallback` для `title`/`description`/`tagline`; пустые `tagline`, `trailers` и `description.short` не включаются. Жанры и страны локализуются для `en`; страны нормализуются по ISO 3166-1 для `ru`. Поля `release.yearKinopoisk` и `release.dateKinopoisk` содержат данные Кинопоиска, если они известны.\n\nДля поддерживаемых эндпоинтов доступен `view=compact`: компактная проекция с ключевыми полями. По умолчанию или при `view=full` возвращается полный ответ. В компактном ответе добавляется `meta.view: \"compact\"`; `view=compact` не сочетается с `include`. В тайтлах остаются id, название, год/дата, жанры, страны, основной рейтинг и базовые постеры; в сезонах и эпизодах убираются описания и scene_names; в таймингах — providerData и variants; в подборках — description. У эндпоинтов без поддержки параметр `view` игнорируется.",
    },
    externalDocs: { description: "Source code", url: "https://github.com/oneevil/kino-api" },
    servers: [{ url: process.env.PUBLIC_BASE_URL! }],
    tags: [
      { name: "Тайтлы", description: "Поиск, фильтрация, карточки фильмов и сериалов, рекомендации и связанные данные." },
      { name: "Сериалы", description: "Сезоны, эпизоды, тайминги заставок и расписание выхода серий." },
      { name: "Аниме", description: "Каталог аниме, прямой поиск по MyAnimeList/Shikimori и маппинги TMDB ⟷ MAL." },
      { name: "Персоны", description: "Актёры, режиссёры, фильмография и карточки участников съемочной группы." },
      { name: "Каталог", description: "Справочники жанров, стран, годов, вариантов озвучки и календарь релизов." },
      { name: "Система", description: "Статистика базы данных и инкрементальная лента изменений (changes stream)." },
    ],
    paths,
    components: {
      securitySchemes: {
        bearerAuth: { type: "http", scheme: "bearer", bearerFormat: "API key" },
        apiKeyAuth: { type: "apiKey", in: "header", name: "X-API-Key" },
      },
      schemas: {
        Error: {
          type: "object",
          required: ["error"],
          properties: {
            error: {
              type: "object",
              required: ["code", "message"],
              properties: {
                code: { type: "string" },
                message: { type: "string" },
                details: {},
              },
            },
          },
        },
      },
    },
  }, {
    headers: {
      "Content-Disposition": 'inline; filename="openapi.json"',
    },
  });
}
