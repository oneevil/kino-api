import type { ViewKind } from "./resource-views";
import { kinogoEndpoints } from "./kinogo/api-catalog";

export type ApiCategory = "Тайтлы" | "Сериалы" | "Аниме" | "Персоны" | "Каталог" | "Система" | "KinoGo";
export interface ApiParam { name: string; in: "path" | "query" | "header"; type: string; required?: boolean; description: string; example?: string; xRequiredWhen?: string }
export interface ApiEndpoint { id: string; category: ApiCategory; title: string; description: string; method: "GET" | "POST"; path: string; examplePath: string; params?: ApiParam[]; body?: unknown; response: unknown; public?: boolean; view?: ViewKind }

const sourceParam: ApiParam = { name: "source", in: "path", type: "tmdb | kinopoisk | imdb | shikimori | myanimelist | tvdb | anidb | anilist", required: true, description: "Система идентификаторов: tmdb, kinopoisk, imdb, shikimori, myanimelist, tvdb, anidb, anilist.", example: "imdb" };
const externalIdParam: ApiParam = { name: "id", in: "path", type: "string | integer", required: true, description: "Идентификатор в выбранной системе (числовой ID, для IMDb — формат tt..., для Кинопоиска допускается префикс kp).", example: "tt0137523" };
const kpSourceParam: ApiParam = { ...sourceParam, example: "kinopoisk" };
const kpIdParam: ApiParam = { ...externalIdParam, example: "447301" };
const typeParam: ApiParam = { name: "type", in: "query", type: "movie | tv", description: "Тип контента: movie или tv. Обязателен только при source=tmdb; для kinopoisk, imdb и остальных источников его можно не передавать.", example: "movie", xRequiredWhen: "source=tmdb" };
const relationTypeParam: ApiParam = { name: "relation_type", in: "query", type: "string", description: "Типы связей через запятую: SEQUEL, PREQUEL, SIMILAR, SPIN_OFF и другие. Не путать с type — type задаёт movie/tv для source=tmdb.", example: "SEQUEL,PREQUEL" };
const pathTypeParam: ApiParam = { name: "type", in: "path", type: "movie | tv", required: true, description: "Тип тайтла.", example: "movie" };
const pathIdParam: ApiParam = { name: "id", in: "path", type: "integer", required: true, description: "TMDB ID тайтла.", example: "27205" };
const seasonParam: ApiParam = { name: "season", in: "path", type: "integer", required: true, description: "Номер сезона, начиная с 1.", example: "1" };
const episodeParam: ApiParam = { name: "episode", in: "path", type: "integer", required: true, description: "Номер эпизода внутри сезона.", example: "1" };
const pagination: ApiParam[] = [
  { name: "page", in: "query", type: "integer", description: "Номер страницы, начиная с 1.", example: "1" },
  { name: "limit", in: "query", type: "integer", description: "Количество записей: от 1 до 100.", example: "24" },
];

const localizationParams: ApiParam[] = [
  {
    name: "Accept-Language",
    in: "header",
    type: "string",
    description: "Язык ответа: ru или en. Поддерживаются региональные теги и q-веса; при отсутствии поддержки используется en. Без заголовка возвращается двуязычный ответ.",
    example: "ru",
  },
  {
    name: "lang",
    in: "query",
    type: "ru | en",
    description: "Явный язык ответа; имеет приоритет над Accept-Language.",
    example: "ru",
  },
];

const titleExample = {
  id: { tmdb: 550, kinopoisk: 361, imdb: "tt0137523", shikimori: null, myAnimeList: null },
  type: "movie",
  title: { ru: "Бойцовский клуб", en: "Fight Club", original: "Fight Club" },
  description: {
    ru: "Сотрудник страховой компании страдает хронической бессонницей и отчаянно пытается вырваться из мучительно скучной жизни. Однажды в очередной командировке он встречает некоего Тайлера Дёрдена...",
    en: "A ticking-time-bomb insomniac and a slippery soap salesman channel primal male aggression into a shocking new form of therapy...",
    short: "Бессонница, драки и мыло. Контркультурный шедевр Дэвида Финчера, который можно пересматривать бесконечно"
  },
  tagline: { ru: "«Интриги. Хаос. Мыло»", en: "Mischief. Mayhem. Soap." },
  release: { year: 1999, date: "1999-10-15", yearKinopoisk: 1999, status: "Released", runtimeMinutes: 139, ageRating: "18+", ageRatingKinopoisk: "18+", mpaa: "R", hasImax: false, has3D: false, startYear: null, endYear: null, completed: true },
  genres: ["триллер", "драма", "криминал"],
  countries: ["США", "Германия"],
  ratings: {
    tmdb: { value: 8.438, votes: 32360 },
    kinopoisk: { value: 8.7, votes: 1260679 },
    imdb: { value: 8.8, votes: 2600000 },
    shikimori: null,
    myAnimeList: null,
    rfCritics: { value: 8.1, votes: 21 },
    goodReview: { value: 85, votes: 1344, scale: 100 },
    reviewsCount: 1692,
    omdb: [{ Source: "Rotten Tomatoes", Value: "81%" }, { Source: "Metacritic", Value: "67/100" }]
  },
  images: {
    poster: "https://image.tmdb.org/t/p/original/66RvLrRJTm4J8l3uHXWF09AICol.jpg",
    posterW342: "https://image.tmdb.org/t/p/w342/66RvLrRJTm4J8l3uHXWF09AICol.jpg",
    posterOriginal: "https://image.tmdb.org/t/p/original/66RvLrRJTm4J8l3uHXWF09AICol.jpg",
    backdrop: null,
    cover: "https://avatars.mds.yandex.net/get-ott/1672343/2a0000019a2f250a8bae21fe92f261982c91/orig",
    logo: "https://avatars.mds.yandex.net/get-ott/374297/2a0000019a2f24f48244ffdec9ae6ab58868/orig",
    posters: ["https://image.tmdb.org/t/p/original/66RvLrRJTm4J8l3uHXWF09AICol.jpg"],
    backdrops: ["https://image.tmdb.org/t/p/original/tGnaqIcbS32YctvxIQuzt3IubV8.jpg"],
    kinopoisk: {
      poster: "https://kinopoiskapiunofficial.tech/images/posters/kp/361.jpg",
      poster_preview: "https://kinopoiskapiunofficial.tech/images/posters/kp_small/361.jpg",
      cover: "https://avatars.mds.yandex.net/get-ott/1672343/2a0000019a2f250a8bae21fe92f261982c91/orig",
      logo: "https://avatars.mds.yandex.net/get-ott/374297/2a0000019a2f24f48244ffdec9ae6ab58868/orig"
    },
    stills: [
      {
        url: "https://avatars.mds.yandex.net/get-kinopoisk-image/1600647/bb974336-fc3c-4b6f-a542-d7770c398b60/orig",
        previewUrl: "https://avatars.mds.yandex.net/get-kinopoisk-image/1600647/bb974336-fc3c-4b6f-a542-d7770c398b60/300x"
      }
    ]
  },
  trailers: { ru: "wPiyAoTY8Ys", en: null },
  voiceovers: ["Дублированный", "Гаврилов", "Сербин", "Субтитры"],
  originalLanguage: "en",
  productionCompanies: [{ id: 508, name: "Regency Enterprises" }],
  spokenLanguages: [{ code: "en", name: "English" }],
  keywords: [{ id: 825, name: "support group" }],
  anime: null,
  updatedAt: "2026-08-06T21:48:36.387Z"
};

const matrixExample = {
  ...titleExample,
  id: { tmdb: 603, kinopoisk: 301, imdb: "tt0133093", shikimori: null, myAnimeList: null },
  title: { ru: "Матрица", en: "The Matrix", original: "The Matrix" },
  description: {
    ru: "Жизнь Томаса Андерсона разделена на две части: днём он — самый обычный офисный работник...",
    en: "Set in the 22nd century, The Matrix tells the story of a computer hacker...",
    short: "Хакер Нео узнает, что его мир — виртуальный. Выдающийся экшен, доказавший, что зрелищное кино может быть умным"
  },
  tagline: { ru: "Добро пожаловать в реальный мир", en: "Believe the unbelievable." },
  release: { year: 1999, date: "1999-03-31", yearKinopoisk: 1999, status: "Released", runtimeMinutes: 136, ageRating: "18+", ageRatingKinopoisk: "18+", mpaa: "R", hasImax: false, has3D: false, startYear: null, endYear: null, completed: true },
  genres: ["фантастика", "боевик"],
  countries: ["США", "Австралия"],
  ratings: {
    tmdb: { value: 8.251, votes: 28203 },
    kinopoisk: { value: 8.5, votes: 803501 },
    imdb: { value: 8.7, votes: 2200000 },
    shikimori: null,
    myAnimeList: null,
    rfCritics: null,
    goodReview: null,
    reviewsCount: null,
    omdb: [{ Source: "Rotten Tomatoes", Value: "83%" }, { Source: "Metacritic", Value: "73/100" }]
  },
  images: {
    ...titleExample.images,
    poster: "https://image.tmdb.org/t/p/original/kEDbym5htJgDQNenjUtSJxAHysB.jpg",
    posterW342: "https://image.tmdb.org/t/p/w342/kEDbym5htJgDQNenjUtSJxAHysB.jpg",
    posterOriginal: "https://image.tmdb.org/t/p/original/kEDbym5htJgDQNenjUtSJxAHysB.jpg",
    cover: "https://avatars.mds.yandex.net/get-ott/2419418/2a0000017c27e0e090b55381c1b06e5c5b0b/orig",
    posters: ["https://image.tmdb.org/t/p/original/kEDbym5htJgDQNenjUtSJxAHysB.jpg"],
    backdrops: ["https://image.tmdb.org/t/p/original/ctRZiUH6ai9TGG8PiG5aaYavV4f.jpg"],
    kinopoisk: {
      poster: "https://kinopoiskapiunofficial.tech/images/posters/kp/301.jpg",
      poster_preview: "https://kinopoiskapiunofficial.tech/images/posters/kp_small/301.jpg",
      cover: "https://avatars.mds.yandex.net/get-ott/2419418/2a0000017c27e0e090b55381c1b06e5c5b0b/orig",
      logo: null
    }
  },
  trailers: { ru: "4fFWDyOzW6o", en: null },
  collection: { id: 10, name: "The Matrix Collection", poster: "https://image.tmdb.org/t/p/original/collection.jpg", backdrop: null },
  voiceovers: ["Дублированный", "Гоблин", "Субтитры", "Оригинальный"],
  anime: null,
  updatedAt: "2026-08-06T21:33:04.387Z"
};

const pulpFictionExample = {
  ...titleExample,
  id: { tmdb: 680, kinopoisk: 342, imdb: "tt0110912", shikimori: null, myAnimeList: null },
  title: { ru: "Криминальное чтиво", en: "Pulp Fiction", original: "Pulp Fiction" },
  description: {
    ru: "Пути двух наемных убийц, профессионального бойца, двух бандитов и жены гангстера пересекаются...",
    en: "A burger-loving hit man, his philosophical partner, a drug-addled gangster's moll and a washed-up boxer converge...",
    short: "Несколько связанных историй из жизни бандитов. Шедевр Квентина Тарантино, который изменил мировое кино"
  },
  tagline: { ru: "Just because you are a character doesn't mean you have character", en: "You won’t know the facts until you’ve seen the fiction." },
  release: { year: 1994, date: "1994-09-10", yearKinopoisk: 1994, status: "Released", runtimeMinutes: 154, ageRating: "18+", ageRatingKinopoisk: "18+", mpaa: "R", hasImax: false, has3D: false, startYear: null, endYear: null, completed: true },
  genres: ["криминал", "драма"],
  countries: ["США"],
  ratings: {
    tmdb: { value: 8.481, votes: 30441 },
    kinopoisk: { value: 8.7, votes: 859398 },
    imdb: { value: 8.8, votes: 2400000 },
    shikimori: null,
    myAnimeList: null,
    rfCritics: null,
    goodReview: null,
    reviewsCount: null,
    omdb: [{ Source: "Rotten Tomatoes", Value: "92%" }, { Source: "Metacritic", Value: "95/100" }]
  },
  images: {
    ...titleExample.images,
    poster: "https://image.tmdb.org/t/p/original/dzkW0SKRUaQ46PruMA9lQscgQl4.jpg",
    posterW342: "https://image.tmdb.org/t/p/w342/dzkW0SKRUaQ46PruMA9lQscgQl4.jpg",
    posterOriginal: "https://image.tmdb.org/t/p/original/dzkW0SKRUaQ46PruMA9lQscgQl4.jpg",
    cover: "https://avatars.mds.yandex.net/get-ott/374297/2a0000017c07a0d5fb7317c327d00289ff07/orig",
    posters: ["https://image.tmdb.org/t/p/original/dzkW0SKRUaQ46PruMA9lQscgQl4.jpg"],
    backdrops: ["https://image.tmdb.org/t/p/original/a8Oe2slL7criGNgQavqOfx2PD1i.jpg"],
    kinopoisk: {
      poster: "https://kinopoiskapiunofficial.tech/images/posters/kp/342.jpg",
      poster_preview: "https://kinopoiskapiunofficial.tech/images/posters/kp_small/342.jpg",
      cover: "https://avatars.mds.yandex.net/get-ott/374297/2a0000017c07a0d5fb7317c327d00289ff07/orig",
      logo: null
    }
  },
  trailers: { ru: "1DfiJBxTEkA", en: null },
  voiceovers: ["Дублированный", "Гоблин", "Кубик в Кубе", "Субтитры", "Оригинальный"],
  anime: null,
  updatedAt: "2026-08-06T21:55:17.259Z"
};

const animeTitleExample = {
  ...titleExample,
  id: { tmdb: 372058, kinopoisk: 958722, imdb: "tt5311514", shikimori: 32281, myAnimeList: 32281 },
  type: "movie",
  title: { ru: "Твоё имя", en: "Your Name.", original: "Kimi no na wa." },
  description: {
    ru: "Токийский парень Таки и провинциальная девушка Мицуха обнаруживают, что между ними существует странная связь...",
    en: "High schoolers Mitsuha and Taki are complete strangers living separate lives. But one night, they suddenly switch places...",
    short: "Нежная сказка о первой любви, которая преодолевает пространство и время. Аниме — рекордсмен бокс-офиса"
  },
  tagline: { ru: "Я ищу тебя, хотя не знаю, кто ты", en: "Separated by distance, connected by fate." },
  release: { year: 2016, date: "2016-07-01", yearKinopoisk: 2016, status: "Released", runtimeMinutes: 110, ageRating: "12+", ageRatingKinopoisk: "12+", mpaa: null, hasImax: false, has3D: false, startYear: null, endYear: null, completed: true },
  genres: ["аниме", "мультфильм", "фэнтези", "драма", "мелодрама"],
  countries: ["Япония"],
  ratings: {
    tmdb: { value: 8.481, votes: 12700 },
    kinopoisk: { value: 8.4, votes: 326309 },
    imdb: { value: 8.4, votes: 387000 },
    shikimori: 8.82,
    myAnimeList: 8.82,
    rfCritics: null,
    goodReview: null,
    reviewsCount: null,
    omdb: [{ Source: "Rotten Tomatoes", Value: "98%" }, { Source: "Metacritic", Value: "81/100" }]
  },
  images: {
    ...titleExample.images,
    poster: "https://image.tmdb.org/t/p/original/iH2WDCYLIUjc7oPWRT7Kxgxza6k.jpg",
    posterW342: "https://image.tmdb.org/t/p/w342/iH2WDCYLIUjc7oPWRT7Kxgxza6k.jpg",
    posterOriginal: "https://image.tmdb.org/t/p/original/iH2WDCYLIUjc7oPWRT7Kxgxza6k.jpg",
    backdrop: "https://image.tmdb.org/t/p/original/mMtUybQ6hL24FXo0F3Z4j2KG7kZ.jpg",
    cover: "https://avatars.mds.yandex.net/get-ott/1534341/2a0000017c2876c1b99ba3fe82b2ab5b6b0f/orig",
    logo: "https://avatars.mds.yandex.net/get-ott/224348/2a000001722748afd22b6cd005ea5059c8a4/orig",
    posters: ["https://image.tmdb.org/t/p/original/iH2WDCYLIUjc7oPWRT7Kxgxza6k.jpg"],
    backdrops: [],
    kinopoisk: {
      poster: "https://kinopoiskapiunofficial.tech/images/posters/kp/958722.jpg",
      poster_preview: "https://kinopoiskapiunofficial.tech/images/posters/kp_small/958722.jpg",
      cover: "https://avatars.mds.yandex.net/get-ott/1534341/2a0000017c2876c1b99ba3fe82b2ab5b6b0f/orig",
      logo: "https://avatars.mds.yandex.net/get-ott/224348/2a000001722748afd22b6cd005ea5059c8a4/orig"
    }
  },
  trailers: { ru: "qtJ7B08mUFE", en: null },
  voiceovers: ["AlexFilm", "Anilibria", "Дублированный", "Сербин", "Субтитры", "SHIZA Project"],
  anime: { genres: ["Драма", "Сверхъестественное"], studios: ["CoMix Wave Films"] },
  updatedAt: "2026-08-06T22:07:23.634Z"
};

export const endpoints: ApiEndpoint[] = [
  // --- ТАЙТЛЫ ---
  { id: "titles-list", category: "Тайтлы", title: "Список тайтлов", description: "Список фильмов и сериалов с фильтрацией, сортировкой и пагинацией.", method: "GET", path: "/api/v1/titles", examplePath: "/api/v1/titles?type=movie&yearFrom=2024&sort=popularity&limit=24", params: [
    { name: "type", in: "query", type: "movie | tv", description: "Тип контента.", example: "movie" }, { name: "year", in: "query", type: "integer", description: "Точный год выпуска." }, { name: "yearFrom", in: "query", type: "integer", description: "Год выпуска от.", example: "2024" }, { name: "yearTo", in: "query", type: "integer", description: "Год выпуска до." }, { name: "genre", in: "query", type: "string", description: "Жанр: русское или английское название.", example: "Драма" }, { name: "country", in: "query", type: "string", description: "Страна производства: название или ISO-код.", example: "США" }, { name: "minRating", in: "query", type: "number", description: "Минимальный рейтинг среди доступных источников.", example: "7" }, { name: "minVotes", in: "query", type: "integer", description: "Минимальное число оценок у рейтинга (TMDB, IMDb или Кинопоиск).", example: "1000" }, { name: "sort", in: "query", type: "popularity | year | updated | tmdb | kinopoisk | imdb", description: "Поле сортировки.", example: "popularity" }, { name: "order", in: "query", type: "asc | desc", description: "Направление сортировки.", example: "desc" }, ...pagination,
  ], response: { data: [titleExample], meta: { page: 1, limit: 24, count: 24, hasNext: true } } },
  { id: "titles-search", category: "Тайтлы", title: "Поиск по названию", description: "Поиск тайтлов по названию с фильтрацией по году и типу контента.", method: "GET", path: "/api/v1/titles/search", examplePath: "/api/v1/titles/search?q=The%20Matrix&year=1999&type=movie&exact=true&limit=10", params: [{ name: "q", in: "query", type: "string", required: true, description: "Поисковая строка, минимум 2 символа.", example: "The Matrix" }, { name: "year", in: "query", type: "integer", description: "Год выпуска (1870–2200).", example: "1999" }, { name: "type", in: "query", type: "movie | tv", description: "Тип контента.", example: "movie" }, { name: "exact", in: "query", type: "true | false", description: "Только точные совпадения без префиксных результатов.", example: "true" }, ...pagination], response: { data: [matrixExample], meta: { page: 1, limit: 10, count: 1, hasNext: false } } },
  { id: "search-suggest", category: "Тайтлы", title: "Подсказки поиска", description: "Подсказки поисковой строки по названию с фильтрацией по году и типу. Не требует обязательного API-ключа (публичный доступ с ограничением 8 запросов в секунду на IP и кратковременным burst). Поле rating представляет собой среднее арифметическое оценок из всех доступных источников (Кинопоиск, IMDb, TMDB).", method: "GET", path: "/api/v1/search/suggest", examplePath: "/api/v1/search/suggest?q=Матри&year=1999&type=movie&limit=8", public: true, params: [{ name: "q", in: "query", type: "string", description: "Поисковая строка (от 2 до 100 символов; при длине меньше 2 возвращается пустой список).", example: "Матри" }, { name: "year", in: "query", type: "integer", description: "Год выпуска (1870–2200).", example: "1999" }, { name: "type", in: "query", type: "movie | tv", description: "Тип контента.", example: "movie" }, { name: "limit", in: "query", type: "integer", description: "От 1 до 20.", example: "8" }], response: { data: [{ id: 603, type: "movie", title_ru: "Матрица", title_en: "The Matrix", original_title: "The Matrix", year: 1999, poster: "https://image.tmdb.org/t/p/original/kEDbym5htJgDQNenjUtSJxAHysB.jpg", rating: 8.5, votes: 3031704 }], meta: { count: 1 } } },
  { id: "titles-latest", category: "Тайтлы", title: "Последние релизы", description: "Недавно вышедшие фильмы и сериалы по дате релиза.", method: "GET", path: "/api/v1/titles/latest", examplePath: "/api/v1/titles/latest?limit=20", params: [pagination[1]], response: { data: [titleExample], meta: { limit: 20, count: 20 } } },
  { id: "collections", category: "Тайтлы", title: "Подборки Кинопоиска", description: "Топ-250 фильмов и сериалов, популярные фильмы и сериалы Кинопоиска. Каждая страница сохраняется в БД; если Кинопоиск недоступен, отдаётся последняя сохранённая версия с meta.stale=true и meta.fetchedAt. Для связанных карточек приоритет у канонических tmdb/imdb id из нашей базы. Если локальной карточки нет, IMDb показывается только после проверки через официальный IMDb API; иначе imdb=null.", method: "GET", path: "/api/v1/collections/{collection}", examplePath: "/api/v1/collections/top250-movies?page=1", params: [{ name: "collection", in: "path", type: "top250-movies | top250-tv | popular-movies | popular-tv | popular", required: true, description: "Подборка: топ-250 фильмов, топ-250 сериалов, популярные фильмы, популярные сериалы или общий популярный список.", example: "top250-movies" }, { name: "page", in: "query", type: "integer", description: "Номер страницы, от 1 до 50.", example: "1" }], response: { data: [{ id: { kinopoisk: 301, imdb: "tt0133093", tmdb: 603 }, type: "movie", title: { ru: "Матрица", en: "The Matrix", original: "The Matrix" }, year: 1999, ratings: { kinopoisk: 8.5, imdb: 8.7 }, poster: "https://kinopoiskapiunofficial.tech/images/posters/kp/301.jpg", description: "Хакер Нео узнает, что его мир — виртуальный." }], meta: { collection: "top250-movies", page: 1, count: 20, total: 250, totalPages: 13 } } },
  { id: "tmdb-collection", category: "Тайтлы", title: "Коллекция фильма", description: "Коллекция (франшиза) TMDB для фильма по внешнему идентификатору. Возвращает упорядоченный список фильмов серии. Для source=tmdb обязателен type=movie. Для фильмов из каталога возвращаются локальные названия, рейтинги, постеры, описание и идентификаторы.", method: "GET", path: "/api/v1/collections/{source}/{id}", examplePath: "/api/v1/collections/kinopoisk/301", params: [{ name: "source", in: "path", type: "tmdb | kinopoisk | imdb | shikimori | myanimelist | tvdb | anidb | anilist", required: true, description: "Система идентификаторов фильма.", example: "kinopoisk" }, { name: "id", in: "path", type: "string | integer", required: true, description: "Идентификатор фильма в выбранной системе.", example: "301" }, { name: "type", in: "query", type: "movie | tv", description: "Тип контента. Обязателен только при source=tmdb; коллекции доступны только для фильмов (movie).", example: "movie", xRequiredWhen: "source=tmdb" }], response: { data: [{ id: { tmdb: 603, imdb: "tt0133093", kinopoisk: 301 }, type: "movie", title: { ru: "Матрица", en: "The Matrix", original: "The Matrix" }, year: 1999, releaseDate: "1999-03-31", ratings: { tmdb: 8.2, imdb: 8.7, kinopoisk: 8.5 }, poster: "https://image.tmdb.org/t/p/original/poster.jpg", backdrop: null, description: "Хакер Нео узнает, что его мир — виртуальный." }], meta: { collection: "tmdb-collection-10", collectionId: 10, source: "tmdb", name: "The Matrix Collection", page: 1, count: 1, total: 1, totalPages: 1, fetchedAt: "2026-12-16T12:30:00.000Z" } } },
  { id: "tmdb-lists", category: "Тайтлы", title: "Динамические подборки TMDB", description: "Динамический список TMDB. Доступные значения параметра list: trending-all-day, trending-all-week, trending-movie-day, trending-movie-week, trending-tv-day, trending-tv-week, popular-movies, top-rated-movies, now-playing-movies, upcoming-movies, popular-tv, top-rated-tv, on-the-air-tv, airing-today-tv.", method: "GET", path: "/api/v1/collections/tmdb/lists/{list}", examplePath: "/api/v1/collections/tmdb/lists/trending-all-day?page=1", params: [{ name: "list", in: "path", type: "string", required: true, description: "Алиас динамического списка.", example: "trending-all-day" }, { name: "page", in: "query", type: "integer", description: "Номер страницы: от 1 до 500.", example: "1" }], response: { data: [{ id: { tmdb: 603, imdb: "tt0133093", kinopoisk: 301 }, type: "movie", title: { ru: "Матрица", en: "The Matrix", original: "The Matrix" }, year: 1999, releaseDate: "1999-03-31", ratings: { tmdb: 8.2, imdb: 8.7, kinopoisk: 8.5 }, poster: "https://image.tmdb.org/t/p/original/poster.jpg", backdrop: null, description: "Хакер Нео узнает, что его мир — виртуальный." }], meta: { collection: "trending-all-day", source: "tmdb", page: 1, count: 20, total: 20000, totalPages: 1000 } } },
  { id: "title-by-id", category: "Тайтлы", title: "Тайтл по внешнему ID", description: "Карточка фильма или сериала по внешнему идентификатору (TMDB, Кинопоиск, IMDb, Shikimori, MyAnimeList, TheTVDB, AniDB, AniList). Кадры из фильма или сериала возвращаются отдельно в images.stills — до 20 уникальных. Блоки facts, awards, premieres, relations, videos и staff можно запросить одним include. Премьеры и экономика берут Кинопоиск первым, затем TMDB; staff объединяет Кинопоиск и TMDB. При наличии в карточке возвращаются коллекция TMDB, компании, сети, языки, ключевые слова и создатели.", method: "GET", path: "/api/v1/titles/by/{source}/{id}", examplePath: "/api/v1/titles/by/imdb/tt0137523?include=images,economics,facts,awards,premieres,relations", params: [sourceParam, externalIdParam, typeParam, { name: "include", in: "query", type: "string", description: "Дополнительные блоки через запятую: images, economics, facts, awards, premieres, relations, videos, staff. Все блоки можно запросить одним вызовом.", example: "images,economics,facts,awards,premieres,relations" }], response: { data: { ...titleExample, economics: { budget: "63000000", revenue: "100853753", boxOffice: [{ type: "BUDGET", amount: 63000000, currencyCode: "USD", name: "US Dollar", symbol: "$", source: "kinopoisk" }], sources: { budget: "kinopoisk", revenue: "kinopoisk", boxOffice: "kinopoisk" } }, facts: [{ text: "Эдвард Нортон и Брэд Питт были утверждены на главные роли.", type: "FACT", spoiler: false }], awards: [{ name: "Оскар", nominationName: "Лучший звук", year: 2000, win: false, imageUrl: null, persons: [] }], premieres: { world: "1999-09-10", russia: "1999-11-25", digital: null, dvd: "2000-05-23", bluray: "2009-11-17", physical: null, distributors: [], sources: { world: "kinopoisk", russia: "kinopoisk", digital: null, dvd: "kinopoisk", bluray: "kinopoisk", physical: null }, tmdb: { world: null, theatrical: null, russia: null, digital: null, digitalRu: null, physical: null, physicalRu: null, tv: null } }, relations: [{ kinopoiskId: 361, nameRu: "Бойцовский клуб", nameEn: "Fight Club", nameOriginal: "Fight Club", posterUrl: null, posterUrlPreview: null, relationType: "SIMILAR" }], relationCounts: { SIMILAR: 1 } }, meta: { included: ["images", "economics", "facts", "awards", "premieres", "relations"] } } },
  { id: "credits-by-id", category: "Тайтлы", title: "Актёры и режиссёры", description: "Состав съёмочной группы и актёрский состав тайтла. Для TMDB это полный список (для сериалов — aggregate_credits по всем сезонам), для KP-only карточек без TMDB-состава возвращается сохранённый состав Кинопоиска с source=kinopoisk и отрицательным id (это не TMDB person id).", method: "GET", path: "/api/v1/titles/by/{source}/{id}/credits", examplePath: "/api/v1/titles/by/imdb/tt0137523/credits", params: [sourceParam, externalIdParam, typeParam], response: { data: [{ id: 819, name_ru: "Эдвард Нортон", name_en: "Edward Norton", profile_path: "https://image.tmdb.org/t/p/original/8nytsqL59SFJTVYVrN72k6qkGgJ.jpg", birth_date: "1969-08-18", profession: "actor", character_ru: null, character_en: "Narrator", order_index: 0, source: "tmdb" }, { id: 287, name_ru: "Брэд Питт", name_en: "Brad Pitt", profile_path: "https://image.tmdb.org/t/p/original/cckcYc2v0yh1tc9QjRelptsqNft.jpg", birth_date: "1963-12-18", profession: "actor", character_ru: null, character_en: "Tyler Durden", order_index: 1, source: "tmdb" }], meta: { count: 61 } } },
  { id: "movie-markers-by-id", category: "Тайтлы", title: "Тайминги фильма", description: "Интервалы заставки (интро), рекапа и финальных титров фильма в секундах. Источники: TheIntroDB, IntroDB (introdb.app) и SkipDB. duration_ms позволяет выбрать вариант для конкретного релиза; providerData показывает данные каждого источника и время их получения; meta.updatedAt — когда данные получены, meta.status — found/not_found/pending, meta.retryAfter — когда повторить запрос, meta.noIntro/noRecap/noCredits — подтверждённое отсутствие сегмента. Живой алиас: /api/v1/titles/{type}/{id}/skip-markers.", method: "GET", path: "/api/v1/titles/by/{source}/{id}/skip-markers", examplePath: "/api/v1/titles/by/imdb/tt0137523/skip-markers?providers=theintrodb,introdb_app,skipdb&duration_ms=8348000", params: [sourceParam, externalIdParam, typeParam, { name: "providers", in: "query", type: "auto | theintrodb | introdb_app | skipdb | all | comma-separated", description: "Источники таймингов фильма: auto, theintrodb, introdb_app, skipdb, all или их комбинация. introdb — legacy-алиас TheIntroDB. AniSkip для фильмов недоступен.", example: "theintrodb,introdb_app,skipdb" }, { name: "duration_ms", in: "query", type: "integer", description: "Длительность файла в миллисекундах. Выбирает вариант под конкретный релиз.", example: "8348000" }], response: {"data":{"introStart":0,"introEnd":89,"recapStart":null,"recapEnd":null,"creditsStart":8177,"creditsEnd":8348,"previewStart":null,"previewEnd":null},"providerData":[{"provider":"theintrodb","name":"TheIntroDB","url":"https://theintrodb.org","status":"done","retryAfter":null,"markers":{"introStart":0,"introEnd":89,"recapStart":null,"recapEnd":null,"creditsStart":8177,"creditsEnd":8348,"previewStart":null,"previewEnd":null},"flags":{"noIntro":false,"noRecap":true,"noCredits":false,"noPreview":true},"updatedAt":"2026-11-10T12:00:00.000Z"},{"provider":"introdb_app","name":"IntroDB","url":"https://introdb.app","status":"done","retryAfter":null,"markers":{"introStart":0,"introEnd":87,"recapStart":null,"recapEnd":null,"creditsStart":8175,"creditsEnd":8350,"previewStart":null,"previewEnd":null},"flags":{"noIntro":false,"noRecap":true,"noCredits":false,"noPreview":true},"updatedAt":"2026-11-10T12:01:00.000Z"},{"provider":"skipdb","name":"SkipDB","url":"https://skipdb.tv","status":"done","retryAfter":null,"markers":{"introStart":1,"introEnd":88,"recapStart":null,"recapEnd":null,"creditsStart":8178,"creditsEnd":8349,"previewStart":null,"previewEnd":null},"flags":{"noIntro":false,"noRecap":true,"noCredits":false,"noPreview":true},"updatedAt":"2026-11-10T12:02:00.000Z"}],"meta":{"found":true,"status":"found","retryAfter":null,"providers":{"theintrodb":"done","introdb_app":"done","skipdb":"done"},"sources":{"intro":"theintrodb","recap":null,"credits":"theintrodb","preview":null},"partial":false,"noIntro":false,"noRecap":true,"noCredits":false,"noPreview":true,"durationMs":8348000,"resolved":null,"updatedAt":"2026-11-10T12:00:00.000Z"}} },
  { id: "titles-batch", category: "Тайтлы", title: "Пакет карточек", description: "Возвращает до 50 карточек за один запрос с сохранением порядка входного массива. Поддерживает TMDB, Kinopoisk, IMDb, Shikimori, MyAnimeList, TVDB, AniDB, AniList. Поле type обязательно только для source=tmdb; для остальных источников его можно не передавать. С include=credits каждая карточка содержит актёров и съёмочную группу.", method: "POST", path: "/api/v1/titles/batch", examplePath: "/api/v1/titles/batch?include=credits", params: [{ name: "include", in: "query", type: "string", description: "Дополнительные блоки: credits — актёры и съёмочная группа.", example: "credits" }], body: { items: [{ source: "tmdb", id: "550", type: "movie" }, { source: "kinopoisk", id: "301", type: "movie" }, { source: "imdb", id: "tt0110912", type: "movie" }] }, response: { data: [{ ...titleExample, credits: [{ id: 819, name_ru: "Эдвард Нортон", name_en: "Edward Norton", profession: "actor", character_en: "Narrator", order_index: 0, source: "tmdb" }] }, matrixExample, pulpFictionExample], meta: { requested: 3, found: 3, included: ["credits"] } } },
  { id: "titles-similar", category: "Тайтлы", title: "Похожие тайтлы", description: "Похожие фильмы и сериалы. Сначала список TMDB, при нехватке — локальный каталог: до 60, без повторов и без самого тайтла. Источник возвращается в meta.source.", method: "GET", path: "/api/v1/titles/{type}/{id}/similar", examplePath: "/api/v1/titles/movie/550/similar?limit=20", params: [{ name: "type", in: "path", type: "movie | tv", required: true, description: "Тип тайтла.", example: "movie" }, { ...externalIdParam, type: "integer", description: "TMDB ID тайтла.", example: "550" }, { name: "limit", in: "query", type: "integer", description: "Количество тайтлов в ответе: от 1 до 60. По умолчанию 20.", example: "20" }], response: { data: [{ ...titleExample, recommendationScore: 11.8341 }], meta: { count: 20, source: "tmdb+local", scoring: "tmdb-similar+local-score" } } },
  { id: "titles-recommendations", category: "Тайтлы", title: "Рекомендации", description: "Рекомендации: сначала TMDB, при нехватке — локальный каталог: до 60, без повторов и без самого тайтла. Источник возвращается в meta.source.", method: "GET", path: "/api/v1/titles/{type}/{id}/recommendations", examplePath: "/api/v1/titles/movie/550/recommendations?limit=20", params: [{ name: "type", in: "path", type: "movie | tv", required: true, description: "Тип тайтла.", example: "movie" }, { ...externalIdParam, type: "integer", description: "TMDB ID тайтла.", example: "550" }, { name: "limit", in: "query", type: "integer", description: "Количество тайтлов в ответе: от 1 до 60. По умолчанию 20.", example: "20" }], response: { data: [{ ...titleExample, recommendationScore: 11.8341 }], meta: { count: 20, source: "tmdb+local", scoring: "tmdb-recommendations+local-score" } } },
  { id: "title-facts", category: "Тайтлы", title: "Факты и ляпы", description: "Интересные факты, ошибки и ляпы фильма или сериала из Кинопоиска. Текст возвращается без HTML, с признаком спойлера. Для TMDB доступен короткий алиас /api/v1/titles/{type}/{id}/facts.", method: "GET", path: "/api/v1/titles/by/{source}/{id}/facts", examplePath: "/api/v1/titles/by/kinopoisk/447301/facts", params: [kpSourceParam, kpIdParam, typeParam], response: { data: [{ text: "Съёмки фильма начались 13 июля 2009 года.", type: "FACT", spoiler: false }, { text: "Кобб означает «мечта» на санскрите.", type: "FACT", spoiler: true }], meta: { count: 36, spoilers: 1 } } },
  { id: "title-awards", category: "Тайтлы", title: "Награды и номинации", description: "Награды, номинации, год и победители. Для номинаций, связанных с людьми, возвращаются персоны Кинопоиска. Для TMDB доступен короткий алиас /api/v1/titles/{type}/{id}/awards.", method: "GET", path: "/api/v1/titles/by/{source}/{id}/awards", examplePath: "/api/v1/titles/by/kinopoisk/447301/awards", params: [kpSourceParam, kpIdParam, typeParam], response: { data: [{ name: "Оскар", nominationName: "Лучшая работа оператора", year: 2011, win: true, imageUrl: "https://avatars.mds.yandex.net/get-kinopoisk-image/award/orig", persons: [] }], meta: { count: 41, wins: 4, nominations: 37 } } },
  { id: "title-box-office", category: "Тайтлы", title: "Бюджет и сборы", description: "Бюджет, сборы в России, США и мире с валютой. Если у тайтла нет Кинопоиска, возвращается мировой бюджет/сбор TMDB с source=tmdb; территориальный разрез и дистрибьюторы доступны только для Кинопоиска. Для сериалов данные обычно отсутствуют. Для TMDB доступен короткий алиас /api/v1/titles/{type}/{id}/box-office.", method: "GET", path: "/api/v1/titles/by/{source}/{id}/box-office", examplePath: "/api/v1/titles/by/kinopoisk/447301/box-office", params: [kpSourceParam, kpIdParam, typeParam], response: { data: [{ type: "BUDGET", amount: 160000000, currencyCode: "USD", name: "US Dollar", symbol: "$", source: "kinopoisk" }, { type: "WORLD", amount: 839786473, currencyCode: "USD", name: "US Dollar", symbol: "$", source: "kinopoisk" }], meta: { count: 4, budget: 160000000, revenue: 839786473, currency: "USD", source: "kinopoisk" } } },
  { id: "title-premieres", category: "Тайтлы", title: "Премьеры и дистрибьюторы", description: "Мировая и российская премьера, цифровой релиз, DVD и Blu-ray, физический релиз TMDB, а также компании-дистрибьюторы. Кинопоиск имеет приоритет по каждому полю; для тайтлов без Кинопоиска даты берутся из TMDB (sources показывает источник). DVD/Blu-ray — только Кинопоиск, physical — только TMDB, дистрибьюторы — только Кинопоиск. Для TMDB доступен короткий алиас /api/v1/titles/{type}/{id}/premieres.", method: "GET", path: "/api/v1/titles/by/{source}/{id}/premieres", examplePath: "/api/v1/titles/by/kinopoisk/447301/premieres", params: [kpSourceParam, kpIdParam, typeParam], response: { data: { world: "2010-07-08", russia: "2010-07-22", digital: "2020-08-13", dvd: "2010-12-07", bluray: "2010-12-07", physical: null, distributors: [{ name: "Юниверсал Пикчерс Рус", role: "DVD" }], sources: { world: "kinopoisk", russia: "kinopoisk", digital: "kinopoisk", dvd: "kinopoisk", bluray: "kinopoisk", physical: null }, tmdb: { world: null, theatrical: null, russia: null, digital: null, digitalRu: null, physical: null, physicalRu: null, tv: null } }, meta: { available: true, sources: { world: "kinopoisk", russia: "kinopoisk", digital: "kinopoisk", dvd: "kinopoisk", bluray: "kinopoisk", physical: null } } } },
  { id: "title-relations", category: "Тайтлы", title: "Связанные тайтлы", description: "Похожие, сиквелы, приквелы, спин-оффы и другие связи Кинопоиска. Каждая связь содержит kinopoiskId, а также tmdbId и imdbId, если связанный тайтл есть в нашей базе. relation_type оставляет только указанные типы связей; type — это movie/tv и нужен только для source=tmdb. Для TMDB доступен короткий алиас /api/v1/titles/{type}/{id}/relations, где фильтр связей по-прежнему передаётся в type.", method: "GET", path: "/api/v1/titles/by/{source}/{id}/relations", examplePath: "/api/v1/titles/by/kinopoisk/301/relations?relation_type=SEQUEL,PREQUEL&limit=50", params: [kpSourceParam, { ...kpIdParam, example: "301" }, typeParam, relationTypeParam, { name: "limit", in: "query", type: "integer", description: "От 1 до 1000. По умолчанию 500.", example: "50" }], response: { data: [{ kinopoiskId: 299, tmdbId: 604, imdbId: "tt0234215", nameRu: "Матрица: Перезагрузка", nameEn: "The Matrix Reloaded", nameOriginal: "The Matrix Reloaded", posterUrl: "https://kinopoiskapiunofficial.tech/images/posters/kp/299.jpg", posterUrlPreview: "https://kinopoiskapiunofficial.tech/images/posters/kp_small/299.jpg", relationType: "SEQUEL" }], meta: { count: 1, total: 612, counts: { SEQUEL: 3, SIMILAR: 25 } } } },
  { id: "title-videos", category: "Тайтлы", title: "Трейлеры и видео", description: "Трейлеры, тизеры и другие видео Кинопоиска. Если у тайтла уже есть основной трейлер TMDB, типовые дубли из галереи Кинопоиска скрываются. Для TMDB доступен короткий алиас /api/v1/titles/{type}/{id}/videos.", method: "GET", path: "/api/v1/titles/by/{source}/{id}/videos", examplePath: "/api/v1/titles/by/kinopoisk/447301/videos", params: [kpSourceParam, kpIdParam, typeParam], response: { data: [{ url: "https://widgets.kinopoisk.ru/discovery/trailer/29893?onlyPlayer=1&autoplay=1&cover=1", name: "Трейлер №2 (дублированный)", site: "KINOPOISK_WIDGET" }], meta: { count: 48 } } },
  { id: "title-staff", category: "Тайтлы", title: "Съёмочная группа", description: "Актёры, режиссёры и другие участники с ролями и озвучкой. Кинопоиск идёт первым; к нему добавляются актёры и режиссёры TMDB, которых нет в Кинопоиске. У записей Кинопоиска есть staffId и source=kinopoisk, у записей TMDB — tmdbId и staffId=null. Сначала сохраняются все неактёрские роли, затем актёры; для длинных сериалов список ограничен, полное число возвращается в meta.total. Для TMDB доступен короткий алиас /api/v1/titles/{type}/{id}/staff.", method: "GET", path: "/api/v1/titles/by/{source}/{id}/staff", examplePath: "/api/v1/titles/by/kinopoisk/447301/staff", params: [kpSourceParam, kpIdParam, typeParam], response: { data: [{ staffId: 37859, tmdbId: null, source: "kinopoisk", nameRu: "Леонардо ДиКаприо", nameEn: "Leonardo DiCaprio", description: "Cobb", posterUrl: "https://st.kp.yandex.net/images/actor_iphone/iphone360_37859.jpg", professionText: "Актеры", professionKey: "ACTOR" }, { staffId: null, tmdbId: 287, source: "tmdb", nameRu: "Брэд Питт", nameEn: "Brad Pitt", description: "Rusty Ryan", posterUrl: "https://image.tmdb.org/t/p/original/cckcYc2v0yh1tc9QjRelptsqNft.jpg", professionText: "Актеры", professionKey: "ACTOR" }], meta: { count: 119, total: 119, truncated: false } } },

  // --- СЕРИАЛЫ ---
  { id: "seasons-by-id", category: "Сериалы", title: "Сезоны сериала", description: "Список сезонов сериала по внешнему идентификатору (TMDB, IMDb, Kinopoisk, TVDB, MAL, AniDB, AniList) с альтернативными релиз-названиями TheXEM, русскими описаниями, id карточки Кинопоиска и маппингами аниме.", method: "GET", path: "/api/v1/tv/by/{source}/{id}/seasons", examplePath: "/api/v1/tv/by/tmdb/123542/seasons", params: [sourceParam, { ...externalIdParam, example: "123542" }], response: { data: [{ season_number: 1, name_ru: "Сезон 1", name_en: "Link Click", overview_ru: "В одном из уголков процветающей столицы всё ещё работает маленькое фотоателье под названием «Время»...", overview_en: "It is said that a picture is worth a thousand words. In this case, it holds an infinite amount of secrets...", episode_count: 11, air_date: "2021-04-30", poster_path: "https://image.tmdb.org/t/p/original/egjHKvKjCdgua5n4cyxmq9qMFaW.jpg", kinopoisk_id: 4535081, myanimelist_id: 44074, anime_mappings: [{ mal_id: 44074, tvdb_id: 402033, anidb_id: 16290, kitsu_id: 44503, anilist_id: 126403, episode_offset: 0, scene_names: { season: ["Shiguang Dailiren"], general: [] } }] }], meta: { count: 5 } } },
  { id: "episodes-by-id", category: "Сериалы", title: "Эпизоды сезона", description: "Список серий сезона с метаданными, кадрами, рейтингами TMDB и IMDb и маппингом сцены TheXEM/MAL/AniDB и статусом филлера. Для аниме-источников (myanimelist, anilist, anidb) номер сезона и оффсет серий автоматически транслируются в структуру TMDB.", method: "GET", path: "/api/v1/tv/by/{source}/{id}/seasons/{season}/episodes", examplePath: "/api/v1/tv/by/tmdb/123542/seasons/1/episodes", params: [sourceParam, { ...externalIdParam, example: "123542" }, seasonParam], response: { data: [{ episode_number: 1, name_ru: "Эмма", name_en: "Emma", overview_ru: "", overview_en: "In order to obtain evidence of falsified financial reports, Cheng Xiaoshi entered the world of photos taken by Emma...", air_date: "2021-04-30", runtime: 23, rating_tmdb: 9.8, rating_imdb: 8.7, still_path: "https://image.tmdb.org/t/p/original/icUfSdcAqVPZq2Tmh4kg5z6CXYt.jpg", introdb_status: "done", anime_mapping: { mal_id: 44074, mal_episode_number: 1, episode_offset: 0, anilist_id: 126403, anidb_id: 16290, tvdb_id: 402033, filler_type: null, is_filler: false, scene: { season: 1, episode: 1, absolute: 1 }, scene_names: { season: ["Shiguang Dailiren"], general: [] }, anidb: { id: 16290, season: null, episode: null, absolute: null }, tvdb: { id: 402033, season: 1, episode: 1, absolute: 1 } } }], meta: { count: 11 } } },
  { id: "episode-by-id", category: "Сериалы", title: "Отдельный эпизод", description: "Подробная карточка серии с датой выхода, длительностью, рейтингами TMDB и IMDb и маппингом TheXEM/MAL/AniDB и статусом филлера. Для аниме-источников (myanimelist, anilist, anidb) номер сезона и оффсет серий автоматически транслируются в структуру TMDB.", method: "GET", path: "/api/v1/tv/by/{source}/{id}/seasons/{season}/episodes/{episode}", examplePath: "/api/v1/tv/by/tmdb/123542/seasons/1/episodes/1", params: [sourceParam, { ...externalIdParam, example: "123542" }, seasonParam, episodeParam], response: { data: { episode_number: 1, name_ru: "Эмма", name_en: "Emma", overview_ru: "", overview_en: "In order to obtain evidence of falsified financial reports, Cheng Xiaoshi entered the world of photos taken by Emma...", air_date: "2021-04-30", runtime: 23, rating_tmdb: 9.8, rating_imdb: 8.7, still_path: "https://image.tmdb.org/t/p/original/icUfSdcAqVPZq2Tmh4kg5z6CXYt.jpg", introdb_status: "done", anime_mapping: { mal_id: 44074, mal_episode_number: 1, episode_offset: 0, anilist_id: 126403, anidb_id: 16290, tvdb_id: 402033, filler_type: null, is_filler: false, scene: { season: 1, episode: 1, absolute: 1 }, scene_names: { season: ["Shiguang Dailiren"], general: [] }, anidb: { id: 16290, season: null, episode: null, absolute: null }, tvdb: { id: 402033, season: 1, episode: 1, absolute: 1 } } } } },
  { id: "episode-markers-by-id", category: "Сериалы", title: "Тайминги эпизода", description: "Интервалы заставки, рекапа, финальных титров и превью серии в секундах. Источники: TheIntroDB, IntroDB (introdb.app), AniSkip и SkipDB. duration_ms позволяет выбрать вариант для конкретного релиза, providers оставляет только запрошенные источники. providerData показывает данные каждого источника и время их получения; meta.updatedAt — когда данные получены, meta.status — found/not_found/pending, meta.retryAfter — когда повторить запрос, meta.noIntro/noRecap/noCredits/noPreview — подтверждённое отсутствие сегмента. Живой алиас: /api/v1/tv/{id}/seasons/{season}/episodes/{episode}/skip-markers.", method: "GET", path: "/api/v1/tv/by/{source}/{id}/seasons/{season}/episodes/{episode}/skip-markers", examplePath: "/api/v1/tv/by/tmdb/123542/seasons/1/episodes/1/skip-markers?providers=theintrodb,introdb_app,aniskip,skipdb&duration_ms=1430750", params: [sourceParam, { ...externalIdParam, example: "123542" }, seasonParam, episodeParam, { name: "providers", in: "query", type: "auto | theintrodb | introdb_app | aniskip | skipdb | comma-separated | all", description: "Источники таймингов: auto (по умолчанию), theintrodb, introdb_app, aniskip, skipdb, all или их комбинация. introdb — legacy-алиас TheIntroDB. AniSkip доступен только для аниме и работает по MAL; introdb_app и SkipDB требуют IMDb ID. providerData показывает данные каждого источника.", example: "theintrodb,introdb_app,aniskip,skipdb" }, { name: "duration_ms", in: "query", type: "integer", description: "Длительность файла в миллисекундах. Позволяет выбрать вариант под конкретный релиз.", example: "1430750" }, { name: "mal_id", in: "query", type: "integer", description: "Явный MAL ID для AniSkip, если автоматический маппинг ошибается. Требует providers=aniskip или theintrodb,aniskip.", example: "44074" }, { name: "mal_episode", in: "query", type: "integer", description: "Номер серии для AniSkip. Используется только с mal_id; иначе вычисляется автоматически.", example: "1" }], response: {"data":{"introStart":80.485,"introEnd":170.485,"recapStart":null,"recapEnd":null,"creditsStart":1320,"creditsEnd":1410,"previewStart":null,"previewEnd":null},"providerData":[{"provider":"theintrodb","name":"TheIntroDB","url":"https://theintrodb.org","status":"done","retryAfter":null,"markers":{"introStart":80.485,"introEnd":170.485,"recapStart":null,"recapEnd":null,"creditsStart":null,"creditsEnd":null,"previewStart":null,"previewEnd":null},"flags":{"noIntro":false,"noRecap":true,"noCredits":true,"noPreview":true},"updatedAt":"2026-11-10T12:00:00.000Z"},{"provider":"introdb_app","name":"IntroDB","url":"https://introdb.app","status":"done","retryAfter":null,"markers":{"introStart":78,"introEnd":168,"recapStart":null,"recapEnd":null,"creditsStart":1340,"creditsEnd":1425,"previewStart":null,"previewEnd":null},"flags":{"noIntro":false,"noRecap":true,"noCredits":false,"noPreview":true},"updatedAt":"2026-11-10T12:01:00.000Z"},{"provider":"aniskip","name":"AniSkip","url":"https://aniskip.com","status":"done","retryAfter":null,"markers":{"introStart":70.5,"introEnd":155,"recapStart":null,"recapEnd":null,"creditsStart":1320,"creditsEnd":1410,"previewStart":null,"previewEnd":null},"flags":{"noIntro":false,"noRecap":true,"noCredits":false,"noPreview":true},"updatedAt":"2026-11-10T12:02:00.000Z"},{"provider":"skipdb","name":"SkipDB","url":"https://skipdb.tv","status":"done","retryAfter":null,"markers":{"introStart":79,"introEnd":169,"recapStart":null,"recapEnd":null,"creditsStart":1321,"creditsEnd":1411,"previewStart":null,"previewEnd":null},"flags":{"noIntro":false,"noRecap":true,"noCredits":false,"noPreview":true},"updatedAt":"2026-11-10T12:02:00.000Z"}],"meta":{"found":true,"status":"found","retryAfter":null,"providers":{"theintrodb":"done","introdb_app":"done","aniskip":"done","skipdb":"done"},"sources":{"intro":"theintrodb","recap":null,"credits":"aniskip","preview":null},"partial":false,"noIntro":false,"noRecap":true,"noCredits":false,"noPreview":true,"durationMs":1430750,"resolved":null,"updatedAt":"2026-11-10T12:00:00.000Z"}} },
  { id: "season-markers", category: "Сериалы", title: "Тайминги сезона", description: "Пакет таймингов всех серий сезона одним запросом. По умолчанию возвращает сохранённые данные; refresh=true обновляет отсутствующие или устаревшие серии. Для каждой серии возвращаются data, providerData и meta (meta.updatedAt — когда данные получены); episodes фильтрует серии, limit ограничивает ответ, duration_ms выбирает вариант, meta.resolved показывает перевод виртуального сезона в TMDB. refresh=true доступен только с мастер-ключом.", method: "GET", path: "/api/v1/tv/by/{source}/{id}/seasons/{season}/skip-markers", examplePath: "/api/v1/tv/by/tmdb/123542/seasons/1/skip-markers?episodes=1-24&providers=theintrodb,introdb_app,aniskip,skipdb&duration_ms=1430750", params: [sourceParam, { ...externalIdParam, example: "123542" }, seasonParam, { name: "providers", in: "query", type: "auto | theintrodb | introdb_app | aniskip | skipdb | comma-separated", description: "Источники таймингов: auto, theintrodb, introdb_app, aniskip, skipdb, all или их комбинация; при явном значении возвращаются только они.", example: "theintrodb,introdb_app,aniskip,skipdb" }, { name: "episodes", in: "query", type: "all | 1-24 | 1,2,5", description: "Серии или диапазон; по умолчанию все.", example: "1-24" }, { name: "duration_ms", in: "query", type: "integer", description: "Длительность файла в миллисекундах для выбора варианта.", example: "1430750" }, { name: "refresh", in: "query", type: "boolean", description: "Только для мастер-ключа: true — догрузить отсутствующие/устаревшие серии у провайдеров.", example: "false" }, { name: "limit", in: "query", type: "integer", description: "Максимум серий в ответе (1–500).", example: "100" }], response: {"data":[{"episodeNumber":1,"data":{"introStart":80.485,"introEnd":170.485,"recapStart":null,"recapEnd":null,"creditsStart":1320,"creditsEnd":1410,"previewStart":null,"previewEnd":null},"providerData":[{"provider":"theintrodb","name":"TheIntroDB","url":"https://theintrodb.org","status":"done","retryAfter":null,"markers":{"introStart":80.485,"introEnd":170.485,"recapStart":null,"recapEnd":null,"creditsStart":null,"creditsEnd":null,"previewStart":null,"previewEnd":null},"flags":{"noIntro":false,"noRecap":true,"noCredits":true,"noPreview":true},"updatedAt":"2026-11-10T12:00:00.000Z"},{"provider":"introdb_app","name":"IntroDB","url":"https://introdb.app","status":"done","retryAfter":null,"markers":{"introStart":78,"introEnd":168,"recapStart":null,"recapEnd":null,"creditsStart":1340,"creditsEnd":1425,"previewStart":null,"previewEnd":null},"flags":{"noIntro":false,"noRecap":true,"noCredits":false,"noPreview":true},"updatedAt":"2026-11-10T12:01:00.000Z"},{"provider":"aniskip","name":"AniSkip","url":"https://aniskip.com","status":"done","retryAfter":null,"markers":{"introStart":70.5,"introEnd":155,"recapStart":null,"recapEnd":null,"creditsStart":1320,"creditsEnd":1410,"previewStart":null,"previewEnd":null},"flags":{"noIntro":false,"noRecap":true,"noCredits":false,"noPreview":true},"updatedAt":"2026-11-10T12:02:00.000Z"},{"provider":"skipdb","name":"SkipDB","url":"https://skipdb.tv","status":"done","retryAfter":null,"markers":{"introStart":79,"introEnd":169,"recapStart":null,"recapEnd":null,"creditsStart":1321,"creditsEnd":1411,"previewStart":null,"previewEnd":null},"flags":{"noIntro":false,"noRecap":true,"noCredits":false,"noPreview":true},"updatedAt":"2026-11-10T12:02:00.000Z"}],"meta":{"found":true,"status":"found","retryAfter":null,"providers":{"theintrodb":"done","introdb_app":"done","aniskip":"done","skipdb":"done"},"sources":{"intro":"theintrodb","recap":null,"credits":"aniskip","preview":null},"partial":false,"noIntro":false,"noRecap":true,"noCredits":false,"noPreview":true,"durationMs":1430750,"resolved":null,"updatedAt":"2026-11-10T12:00:00.000Z"}}],"meta":{"count":1,"requested":24,"truncated":true,"refreshed":false,"durationMs":1430750,"updatedAt":"2026-11-10T12:00:00.000Z"}} },
  { id: "next-episode", category: "Сериалы", title: "Ближайший эпизод", description: "Ближайший запланированный эпизод сериала по TMDB ID.", method: "GET", path: "/api/v1/tv/{id}/next-episode", examplePath: "/api/v1/tv/226102/next-episode", params: [{ ...externalIdParam, type: "integer", example: "226102", description: "TMDB ID сериала." }], response: { data: { season_number: 2, episode_number: 1, name_ru: "Эпизод 1", name_en: "Episode 1", overview_ru: "", overview_en: "", air_date: "2026-11-16", runtime: null, still_path: null } } },
  { id: "tv-schedule", category: "Сериалы", title: "Расписание сериала", description: "Ближайшие запланированные эпизоды сериала по TMDB ID.", method: "GET", path: "/api/v1/tv/{id}/schedule", examplePath: "/api/v1/tv/226102/schedule", params: [{ ...externalIdParam, type: "integer", example: "226102", description: "TMDB ID сериала." }], response: { data: [{ season_number: 2, episode_number: 1, name_ru: "Эпизод 1", name_en: "Episode 1", air_date: "2026-11-16", runtime: null, still_path: null }], meta: { count: 12 } } },

  // --- АНИМЕ ---
  { id: "anime-list", category: "Аниме", title: "Каталог аниме", description: "Каталог аниме с фильтрацией, пагинацией и рейтингами Shikimori/MyAnimeList.", method: "GET", path: "/api/v1/anime", examplePath: "/api/v1/anime?limit=24", params: pagination, response: { data: [animeTitleExample], meta: { page: 1, limit: 24, count: 24, hasNext: true } } },
  { id: "anime-shikimori", category: "Аниме", title: "Аниме по Shikimori ID", description: "Карточка аниме по идентификатору Shikimori.", method: "GET", path: "/api/v1/titles/by/shikimori/{id}", examplePath: "/api/v1/titles/by/shikimori/32281", params: [{ ...externalIdParam, type: "integer", example: "32281", description: "Shikimori ID аниме." }], response: { data: animeTitleExample, meta: { included: [] } } },
  { id: "anime-mal", category: "Аниме", title: "Аниме по MyAnimeList ID", description: "Карточка аниме по идентификатору MyAnimeList.", method: "GET", path: "/api/v1/titles/by/myanimelist/{id}", examplePath: "/api/v1/titles/by/myanimelist/32281", params: [{ ...externalIdParam, type: "integer", example: "32281", description: "MyAnimeList ID аниме." }], response: { data: animeTitleExample, meta: { included: [] } } },
  { id: "anime-mapping-by-id", category: "Аниме", title: "Маппинг аниме (TMDB ⟷ MAL / TheXEM / AniDB / AniList / Kitsu)", description: "Правила сопоставления сезонов TMDB, релизов MyAnimeList, TheTVDB, AniDB, AniList, Kitsu и TheXEM (scene) со сдвигом нумерации и альтернативными названиями сцены с разбивкой по сезонам и общими названиями. Поддерживает source=tmdb, myanimelist, tvdb, anidb, anilist, kitsu. Для source=tmdb поддерживается фильтр ?type=movie|tv.", method: "GET", path: "/api/v1/anime/mappings/by/{source}/{id}", examplePath: "/api/v1/anime/mappings/by/tmdb/123542?type=tv", params: [{ name: "source", in: "path", type: "tmdb | myanimelist | tvdb | anidb | anilist | kitsu", required: true, description: "Система идентификаторов: tmdb, myanimelist, tvdb, anidb, anilist или kitsu.", example: "tmdb" }, { ...externalIdParam, type: "integer", example: "123542", description: "ID тайтла в выбранной системе." }, { name: "type", in: "query", type: "movie | tv", description: "Фильтр типа контента (movie или tv) при source=tmdb.", example: "tv" }], response: { data: { tmdb_id: 123542, tvdb_id: 402033, media_type: "tv", scene_names: { "1": ["Shiguang Dailiren"], "2": ["Shiguang Dailiren Di Er J", "Link Click S2", "LINK CLICK II"], "3": ["Shiguang Dailiren: Yingdu Pian", "Link Click - Bridon Arc"], "4": ["Shiguang Dailiren Season 3", "Link Click S3"] }, mappings: [
    { media_type: "tv", season_number: null, episode_offset: 1, mal_id: 49652, anilist_id: 138260, anidb_id: null, kitsu_id: null, tvdb_id: 402033, scene_names: { season: ["Shiguang Dailiren"], general: [] } },
    { media_type: "tv", season_number: 1, episode_offset: 0, mal_id: 44074, anilist_id: 126403, anidb_id: 16290, kitsu_id: 44503, tvdb_id: 402033, scene_names: { season: ["Shiguang Dailiren"], general: [] } },
    { media_type: "tv", season_number: 2, episode_offset: 0, mal_id: 49413, anilist_id: 136484, anidb_id: 16531, kitsu_id: 45504, tvdb_id: 402033, scene_names: { season: ["Shiguang Dailiren Di Er J", "Link Click S2", "LINK CLICK II"], general: [] } },
    { media_type: "tv", season_number: 3, episode_offset: 0, mal_id: 56752, anilist_id: 170166, anidb_id: 19078, kitsu_id: 48133, tvdb_id: 402033, scene_names: { season: ["Shiguang Dailiren: Yingdu Pian", "Link Click - Bridon Arc"], general: [] } },
    { media_type: "tv", season_number: 4, episode_offset: 0, mal_id: 61607, anilist_id: 191832, anidb_id: 19882, kitsu_id: 49889, tvdb_id: 402033, scene_names: { season: ["Shiguang Dailiren Season 3", "Link Click S3"], general: [] } }
  ] }, meta: { count: 5 } } },
  { id: "anime-episodes-by-source", category: "Аниме", title: "Серии аниме с маппингом (TheXEM Scene/Absolute/AniDB/TVDB)", description: "Список серий аниме с сопоставлением номеров между TMDB, MyAnimeList, TheXEM (номер серии сцены, абсолютный номер и альтернативные названия сезона/общие), AniDB, TVDB, рейтингами TMDB и IMDb и статусом филлера. Поддерживает source=tmdb, myanimelist, tvdb, anidb, anilist, kitsu.", method: "GET", path: "/api/v1/anime/mappings/by/{source}/{id}/episodes", examplePath: "/api/v1/anime/mappings/by/tmdb/123542/episodes?season=1", params: [{ name: "source", in: "path", type: "tmdb | myanimelist | tvdb | anidb | anilist | kitsu", required: true, description: "Система идентификаторов: tmdb, myanimelist, tvdb, anidb, anilist или kitsu.", example: "tmdb" }, { ...externalIdParam, type: "integer", example: "123542", description: "ID тайтла в выбранной системе." }, { name: "season", in: "query", type: "integer", description: "Номер сезона (при source=tmdb или tvdb).", example: "1" }], response: { data: [{ season_number: 1, tmdb_episode_number: 1, mal_id: 44074, mal_episode_number: 1, episode_offset: 0, anilist_id: 126403, anidb_id: 16290, tvdb_id: 402033, filler_type: null, is_filler: false, scene: { season: 1, episode: 1, absolute: 1 }, scene_names: { season: ["Shiguang Dailiren"], general: [] }, anidb: { id: 16290, season: null, episode: null, absolute: null }, tvdb: { id: 402033, season: 1, episode: 1, absolute: 1 }, name_ru: "Эмма", name_en: "Emma", overview_ru: "", overview_en: "In order to obtain evidence of falsified financial reports, Cheng Xiaoshi entered the world of photos taken by Emma...", air_date: "2021-04-30", rating_tmdb: 9.8, rating_imdb: 8.7, runtime: 23, still_path: "https://image.tmdb.org/t/p/original/icUfSdcAqVPZq2Tmh4kg5z6CXYt.jpg" }], meta: { tmdb_id: 123542, tvdb_id: 402033, season_number: 1, count: 11 } } },

  // --- ПЕРСОНЫ ---
  { id: "people", category: "Персоны", title: "Список персон", description: "Поиск актёров и режиссёров по имени. Профили обогащаются из TMDB: дата рождения и смерти, место рождения, IMDb id, отдел и популярность.", method: "GET", path: "/api/v1/people", examplePath: "/api/v1/people?q=Брэд%20Питт&limit=10", params: [{ name: "q", in: "query", type: "string", description: "Начало имени персоны.", example: "Брэд Питт" }, ...pagination], response: { data: [{ id: 287, name_ru: "Брэд Питт", name_en: "Brad Pitt", profile_path: "https://image.tmdb.org/t/p/original/ajNaPmXVVMJFg9GWmu6MJzTaXdV.jpg", birth_date: "1963-12-18", death_date: null, place_of_birth: "Shawnee, Oklahoma, USA", imdb_id: "nm0000093", known_for_department: "Acting", popularity: 9.8 }], meta: { page: 1, limit: 10, count: 1, hasNext: false } } },
  { id: "person-by-source", category: "Персоны", title: "Персона по внешнему ID", description: "Карточка персоны по TMDB ID или Кинопоиску. Для source=tmdb возвращается плоский объект персоны с meta.source=\"tmdb\"; для source=kinopoisk — вложенный personResource с meta.source=\"kinopoisk\", ростом, датой рождения, браками, фактами и фильмографией; профиль кэшируется в каталоге.", method: "GET", path: "/api/v1/people/by/{source}/{id}", examplePath: "/api/v1/people/by/kinopoisk/37859", params: [{ ...sourceParam, type: "tmdb | kinopoisk", description: "Система идентификаторов: tmdb или kinopoisk. TMDB возвращает плоский объект персоны с meta.source=\"tmdb\"; Кинопоиск возвращает вложенный personResource с meta.source=\"kinopoisk\".", example: "kinopoisk" }, { ...externalIdParam, example: "37859" }, { name: "refresh", in: "query", type: "true | false", description: "Только для мастер-ключа и source=kinopoisk: true — обновить профиль у Кинопоиска.", example: "false" }], response: { data: { id: { kinopoisk: 37859 }, name: { ru: "Леонардо ДиКаприо", en: "Leonardo DiCaprio" }, sex: "Мужской", webUrl: "https://www.kinopoisk.ru/name/37859/", photo: "https://st.kp.yandex.net/images/actor_iphone/iphone360_37859.jpg", growth: 183, birthday: "1974-11-11", death: null, age: 51, birthPlace: "Лос-Анджелес, Калифорния, США", deathPlace: null, spouses: [], hasAwards: 5, profession: "Актер, Продюсер", facts: ["Полное имя — Леонардо Вильгельм ДиКаприо."], films: [{ filmId: 447301, nameRu: "Начало", nameEn: "Inception", year: 2010, rating: 8.7, professionKey: "ACTOR", description: "Cobb", general: true }], updatedAt: "2026-12-05T00:00:00.000Z" }, meta: { source: "kinopoisk", cached: true } } },
  { id: "person", category: "Персоны", title: "Персона по TMDB ID", description: "Карточка актёра или режиссёра по TMDB person ID: имя, фото, дата рождения и смерти, место рождения, IMDb id, отдел и популярность.", method: "GET", path: "/api/v1/people/{id}", examplePath: "/api/v1/people/287", params: [{ name: "id", in: "path", type: "integer", required: true, description: "TMDB person ID.", example: "287" }], response: { data: { id: 287, name_ru: "Брэд Питт", name_en: "Brad Pitt", profile_path: "https://image.tmdb.org/t/p/original/ajNaPmXVVMJFg9GWmu6MJzTaXdV.jpg", birth_date: "1963-12-18", death_date: null, place_of_birth: "Shawnee, Oklahoma, USA", imdb_id: "nm0000093", known_for_department: "Acting", popularity: 9.8 }, meta: { source: "tmdb" } } },
  { id: "filmography", category: "Персоны", title: "Фильмография", description: "Фильмография персоны с профессией и именем персонажа.", method: "GET", path: "/api/v1/people/{id}/filmography", examplePath: "/api/v1/people/287/filmography", params: [{ name: "id", in: "path", type: "integer", required: true, description: "TMDB person ID.", example: "287" }], response: { data: [{ ...titleExample, credit: { profession: "actor", character: "Tyler Durden" } }], meta: { count: 99 } } },

  // --- КАТАЛОГ ---
  { id: "genres", category: "Каталог", title: "Жанры", description: "Справочник жанров с количеством доступных тайтлов.", method: "GET", path: "/api/v1/catalog/genres", examplePath: "/api/v1/catalog/genres", response: { data: [{ name: "драма", titles: 305461 }, { name: "комедия", titles: 182779 }] } },
  { id: "countries", category: "Каталог", title: "Страны", description: "Справочник стран производства с количеством тайтлов.", method: "GET", path: "/api/v1/catalog/countries", examplePath: "/api/v1/catalog/countries", response: { data: [{ name: "США", titles: 177307 }, { name: "Великобритания", titles: 52924 }] } },
  { id: "years", category: "Каталог", title: "Годы выпуска", description: "Справочник годов выпуска с количеством тайтлов.", method: "GET", path: "/api/v1/catalog/years", examplePath: "/api/v1/catalog/years", response: { data: [{ year: 2027, titles: 541 }, { year: 2026, titles: 29138 }, { year: 2025, titles: 52555 }] } },
  { id: "voiceovers", category: "Каталог", title: "Озвучки", description: "Справочник доступных студий и вариантов озвучки.", method: "GET", path: "/api/v1/catalog/voiceovers", examplePath: "/api/v1/catalog/voiceovers", response: { data: [{ name: "Многоголосый закадровый", titles: 26809 }, { name: "Не требуется", titles: 12934 }, { name: "Оригинальный", titles: 12359 }] } },
  { id: "filters", category: "Каталог", title: "Все фильтры", description: "Сводный справочник доступных фильтров каталога.", method: "GET", path: "/api/v1/catalog/filters", examplePath: "/api/v1/catalog/filters", response: { data: { genres: [{ name: "драма", titles: 305461 }], countries: [{ name: "США", titles: 177307 }], years: [{ year: 2026, titles: 29138 }], voiceovers: [{ name: "Многоголосый закадровый", titles: 26809 }] } } },
  { id: "release-calendar", category: "Каталог", title: "Календарь релизов", description: "Календарь релизов в диапазоне дат с фильтром по типу контента.", method: "GET", path: "/api/v1/releases/calendar", examplePath: "/api/v1/releases/calendar?from=2026-07-22&to=2026-08-21&type=movie", params: [{ name: "from", in: "query", type: "date", description: "Начало диапазона YYYY-MM-DD." }, { name: "to", in: "query", type: "date", description: "Конец диапазона YYYY-MM-DD." }, typeParam, { name: "limit", in: "query", type: "integer", description: "От 1 до 100." }], response: { data: [titleExample], meta: { from: "2026-07-22", to: "2026-08-21", count: 1 } } },

  // --- СИСТЕМА ---
  { id: "stats", category: "Система", title: "Статистика каталога", description: "Количество фильмов, сериалов, сезонов, эпизодов, персон и доступных таймингов. Значения в примере иллюстративные: счётчики меняются по мере обновления каталога.", method: "GET", path: "/api/v1/stats", examplePath: "/api/v1/stats", response: { data: { movies: 861826, shows: 153595, seasons: 312555, episodes: 6096752, people: 2130247, markers: 3348 } } },
  { id: "changes", category: "Система", title: "Лента изменений", description: "Лента изменений каталога с курсорной пагинацией.", method: "GET", path: "/api/v1/changes", examplePath: "/api/v1/changes?since=2026-07-21T00:00:00Z&type=movie&limit=100", params: [{ name: "since", in: "query", type: "date-time", description: "Дата выборки в формате ISO 8601 (не используется при наличии cursor)." }, { name: "cursor", in: "query", type: "string", description: "Курсор следующей страницы из предыдущего ответа." }, { name: "type", in: "query", type: "movie | tv", description: "Необязательный фильтр типа." }, { name: "limit", in: "query", type: "integer", description: "От 1 до 500." }], response: { data: [{ id: { tmdb: 662723, kinopoisk: 1234567 }, type: "movie", updatedAt: "2026-08-06T16:52:50.628Z" }], meta: { count: 100, hasMore: true, nextCursor: "eyJ1cGRhdGVkQXQiOiIyMDI2LTA4LTA2VDE2OjUzOjA1LjU1MFoiLCJpZCI6MTY1NDQ3MiwidHlwZSI6Im1vdmllIn0" } } },

  // --- CATALOG SYNC ---
  { id: "catalog-sync-version", category: "Система", title: "Catalog sync — версия", description: "Дешёвый preflight источника каталога: source_id, latest_seq, min_seq, schema_hash, количество файлов и последний файл. Требует X-Sync-Key; пустой или placeholder-ключ запрещает доступ. Ответ имеет Cache-Control: no-cache и strong ETag; поддерживается If-None-Match (включая weak W/ ETag после сжатия на edge).", method: "GET", path: "/api/v1/catalog-sync/version", examplePath: "/api/v1/catalog-sync/version", public: true, params: [{ name: "X-Sync-Key", in: "header", type: "string", description: "Ключ синхронизации; обязателен. Также принимается Authorization: Bearer.", example: "***" }], response: { version: 1, source_id: "00000000-0000-0000-0000-000000000000", latest_seq: 42, min_seq: 1, files: 42, latest: { name: "catalog-20261210T090000Z-42-0-ab12cd.json.gz", sha256: "…", bytes: 2048, rows: 100, created_at: "2026-12-10T09:00:00Z", export_seq: 42, prev_seq: 41 }, generated_at: "2026-12-10T09:00:00Z", schema_hash: "…", migrations: ["118_catalog_sync_outbox.sql"] } },
  { id: "catalog-sync-manifest", category: "Система", title: "Catalog sync — манифест", description: "Полный манифест источника: schema, source_id, latest_seq, min_seq и список change-файлов с sha256, export_seq и prev_seq. Cache-Control: no-cache; ETag/304. Требует X-Sync-Key.", method: "GET", path: "/api/v1/catalog-sync/manifest.json", examplePath: "/api/v1/catalog-sync/manifest.json", public: true, params: [{ name: "X-Sync-Key", in: "header", type: "string", description: "Ключ синхронизации.", example: "***" }], response: { version: 1, source_id: "00000000-0000-0000-0000-000000000000", latest_seq: 42, min_seq: 1, schema_hash: "…", schema: { migrations: ["118_catalog_sync_outbox.sql"], tables: {} }, files: [{ name: "catalog-20261210T090000Z-42-0-ab12cd.json.gz", sha256: "…", bytes: 2048, rows: 100, export_seq: 42, prev_seq: 41 }] } },
  { id: "catalog-sync-file", category: "Система", title: "Catalog sync — change-файл", description: "Отдаёт неизменяемый gzip-файл изменений. Content-Type: application/gzip без Content-Encoding; имя проверяется по белому списку, symlink’и и выход за пределы export-dir запрещены. Cache-Control: private, max-age=86400, immutable для 200/206/304; ошибки не кэшируются.", method: "GET", path: "/api/v1/catalog-sync/files/{name}", examplePath: "/api/v1/catalog-sync/files/catalog-20261210T090000Z-42-0-ab12cd.json.gz", public: true, params: [{ name: "name", in: "path", type: "string", required: true, description: "Имя файла из манифеста.", example: "catalog-20261210T090000Z-42-0-ab12cd.json.gz" }, { name: "X-Sync-Key", in: "header", type: "string", description: "Ключ синхронизации.", example: "***" }], response: { data: "gzip bytes" } },
];

const viewParam: ApiParam = {
  name: "view",
  in: "query",
  type: "full | compact",
  description: "Представление ответа: full — полный (по умолчанию), compact — компактная проекция. В тайтлах остаются id, название, год/дата, жанры, страны, основной рейтинг и базовые постеры; в сезонах и эпизодах убираются описания и scene_names; в таймингах — providerData и variants; в подборках — description. На title-эндпоинтах compact не сочетается с include.",
  example: "compact",
};

const viewKinds: Record<string, ViewKind> = {
  "titles-list": "title-list",
  "titles-search": "title-search",
  "titles-latest": "title-latest",
  "anime-list": "anime-list",
  "title-by-id": "title-detail",
  "anime-shikimori": "title-detail",
  "anime-mal": "title-detail",
  "titles-batch": "title-batch",
  "titles-similar": "title-ranked",
  "titles-recommendations": "title-ranked",
  "collections": "collection",
  "tmdb-collection": "collection",
  "tmdb-lists": "collection",
  "filmography": "filmography",
  "release-calendar": "calendar",
  "seasons-by-id": "seasons",
  "episodes-by-id": "episodes",
  "anime-episodes-by-source": "anime-episodes",
  "movie-markers-by-id": "markers",
  "episode-markers-by-id": "markers",
  "season-markers": "season-markers",
};

for (const endpoint of endpoints) {
  const kind = viewKinds[endpoint.id];
  if (!kind) continue;
  endpoint.view = kind;
  endpoint.params = [...(endpoint.params ?? []), viewParam];
}

// the fork's methods for KinoGo servers (lib/kinogo/api-catalog.ts)
endpoints.push(...kinogoEndpoints);

export const categories: ApiCategory[] = ["Тайтлы", "Сериалы", "Аниме", "Персоны", "Каталог", "Система", "KinoGo"];

// Endpoints that resolve a response language through requestLocale().  Keep
// this list explicit: episodes, people, search suggestions and marker
// endpoints return language-independent fields or both name_ru/name_en.
const localizedEndpointIds = new Set([
  "titles-list",
  "titles-search",
  "titles-latest",
  "title-by-id",
  "titles-batch",
  "titles-similar",
  "titles-recommendations",
  "anime-list",
  "anime-shikimori",
  "anime-mal",
  "filmography",
  "genres",
  "countries",
  "filters",
  "release-calendar",
  "tmdb-collection",
  "tmdb-lists",
]);

for (const endpoint of endpoints) {
  if (localizedEndpointIds.has(endpoint.id)) {
    endpoint.params = [...(endpoint.params ?? []), ...localizationParams];
  }
}

export { localizedEndpointIds };
