import type { ApiEndpoint } from "../api-catalog";

/**
 * The fork's methods for KinoGo servers, for the docs page and OpenAPI (lib/api-catalog.ts appends them under
 * «KinoGo»). The calls themselves: app/api/v1/kinogo/; the whole story: docs/kinogo.md.
 */

const SERVER_KEY = "Нужен API-ключ сервера KinoGo: живой ключ kinoapi (Authorization: Bearer kino_live_… или X-API-Key) с отметкой «Сервер KinoGo», которую ставит администратор; владелец ключа вошёл через Telegram. Обычный ключ пользователя получает 401. Подходит и мастер-ключ. Очереди и лимиты считаются по ключу.";
const RPC = "Тело — JSON-объект с аргументами, не больше 5 МБ. Ответ тот же, что отдавала Supabase kino-db на /rest/v1/rpc/<имя>: сервер KinoGo переходит на kinoapi сменой адреса.";

const rpc = (id: string, title: string, description: string, body: unknown, response: unknown): ApiEndpoint => ({
  id: `kinogo-${id.replaceAll("_", "-")}`,
  category: "KinoGo",
  title,
  description: `${description} ${RPC} ${SERVER_KEY}`,
  method: "POST",
  path: `/api/v1/kinogo/rpc/${id}`,
  examplePath: `/api/v1/kinogo/rpc/${id}`,
  body,
  response,
});

const release = {
  tracker: "rutracker", ref: "6543210", title: "Аида / Aida (2026) WEB-DLRip-AVC", details: "https://rutracker.org/forum/viewtopic.php?t=6543210",
  magnet: "magnet:?xt=urn:btih:05340b316a1de849cba34c9752926533e5457edf", infohash: "05340b316a1de849cba34c9752926533e5457edf",
  cat: "2000", size: 1468006400, seeders: 41, leechers: 3, grabs: 512, date: 1797200000, extra: "", first_seen: 1797201000, updated: 1797239000,
};

const probe = {
  at: 1797239711, file: "Aida.s01e01.2026.WEB-DLRip-AVC.mp4", hash: "05340b316a1de849cba34c9752926533e5457edf",
  video: "H264 High 640×264", videos: 7, duration: 3338.091, seasons: [1, 1], episodes: [1, 7], ep_count: 7,
  audio: [{ n: 0, codec: "aac", profile: "LC", kbps: 127, channels: 2, lang: "rus", default: true }],
  subs: [],
};

export const kinogoEndpoints: ApiEndpoint[] = [
  rpc("rel_search", "Поиск раздач", "Раздачи одного трекера по словам названия из общей базы (обход трекеров и находки живого поиска серверов). p_limit до 500, по умолчанию 300. infohash может быть пустым: обход берёт хеш со страницы раздачи позже, самые новые раздачи первыми; тогда же появляется magnet.",
    { p_tracker: "rutracker", p_q: "аида 2026", p_limit: 300 }, [release]),
  rpc("rel_counts", "Раздачи по трекерам", "Сколько раздач хранится по каждому трекеру.",
    {}, { rutor: 400154, rutracker: 739325, kinozal: 318222, "noname-club": 287100 }),
  rpc("rel_unprobed", "Раздачи без разбора дорожек", "Раздачи, дорожки которых ещё никто не разобрал: с info hash, от 3 сидов и от 300 МБ, по убыванию сидов. Следующая страница — с seeders и info hash последней строки (p_seeders, p_hash). p_limit до 500, по умолчанию 100.",
    { p_trackers: ["rutracker", "kinozal"], p_seeders: 2147483647, p_hash: "", p_limit: 100 },
    [{ tracker: "rutracker", ref: "6543210", title: release.title, magnet: release.magnet, infohash: release.infohash, seeders: 41 }]),
  rpc("probes_get", "Дорожки раздач", "Разобранные дорожки (видео, звук, субтитры, серии) по info hash и по ссылке на раздачу (tracker/ref), до 1000 каждого.",
    { p_hashes: [probe.hash], p_refs: [] }, { hash: { [probe.hash]: probe }, ref: {} }),
  rpc("probes_counts", "Сколько дорожек", "Сколько раздач разобрано и сколько в них звуковых дорожек и субтитров.",
    {}, { probes: 776925, audio: 1461789, subs: 873929 }),
  rpc("submit_probe", "Прислать разбор раздачи", "Разбор раздачи, который сделал сервер, ставится в очередь; воркер probes-inbox читает его своим разборщиком и публикует. Тело до 4 МБ, hash — 40 hex. Очередь — до 50 000 строк, от сервера до 2000 в час; сверх этого ответ false.",
    { p_body: { hash: probe.hash, probe: { streams: [] } } }, true),
  rpc("submit_seeds", "Прислать сиды", "Живые сиды и личи, которые сервер увидел у раздач. Обновляются только известные раздачи и только при изменении чисел. В пакете до 1000 строк, от сервера до 30 000 в час; ответ — сколько раздач обновлено, -1 — пакет отклонён.",
    { p_rows: [{ tracker: "rutracker", ref: "6543210", seeders: 12, leechers: 3 }] }, 1),
  rpc("submit_releases", "Прислать найденные раздачи", "Раздачи, которые сервер нашёл живым поиском по трекерам, — в общую базу для остальных серверов. Только с info hash (40 hex); трекер должен быть в базе; игры и программы, а без категории ещё книги и музыка, отбрасываются. Существующая раздача не перезаписывается, у неё заполняются только пустые поля. В extra добавляется \"via\": \"kinogo\". В пакете до 1000 строк, от сервера до 50 000 в час; ответ — сколько раздач добавлено, -1 — пакет отклонён.",
    { p_rows: [{ tracker: "tapochek", ref: "191407", title: "Аида / Aida (2026) WEB-DL 1080p", details: "https://tapochek.net/viewtopic.php?t=191407", infohash: probe.hash, cat: "2000", size: 4294967296, date: "2026-12-14T10:00:00Z", extra: {} }] }, 1),
  {
    id: "kinogo-tmdb",
    category: "KinoGo",
    title: "Прокси TMDB",
    description: `API TMDB для серверов KinoGo, у которых нет своего ключа: GET /api/v1/kinogo/tmdb/<путь>?<запрос> уходит на https://api.themoviedb.org/3/<путь> с ключом kinoapi. Только GET и только API; ответ TMDB отдаётся как есть, кэширует его сам сервер. ${SERVER_KEY}`,
    method: "GET",
    path: "/api/v1/kinogo/tmdb/{path}",
    examplePath: "/api/v1/kinogo/tmdb/movie/550?language=ru-RU",
    params: [{ name: "path", in: "path", type: "string", required: true, description: "Путь API TMDB после /3/, например movie/550 или search/multi.", example: "movie/550" }],
    response: { id: 550, title: "Бойцовский клуб", original_title: "Fight Club", release_date: "1999-10-15" },
  },
];
