"use client";

import { useState } from "react";
import { FieldRow } from "@/components/panel/FieldRow";
import { bytes, dateTime, number, saveConfig, usePanel, type FieldView } from "@/components/panel/usePanel";

type Row = Record<string, unknown>;

function Failure({ error }: { error: string | null }) {
  return error ? <div className="panel-error">{error}</div> : null;
}

const OURS: Record<string, string> = {
  releases: "Раздачи",
  probes: "Торренты с дорожками",
  probe_tracks: "Дорожки",
  probe_refs: "Связи раздач с дорожками",
  probe_inbox: "Дорожки от серверов: ждут разбора",
  kinogo_releases: "Раздачи от серверов: новых за сутки",
};

export function OverviewSection() {
  const { data, error } = usePanel<{
    catalog: Row | null;
    database_bytes: number;
    ours: Record<string, number>;
    runs: Row[];
    usage: Row[];
    sync: Row | null;
    titles_updated_at: string | null;
  }>("overview", 30_000);
  if (!data) return <Failure error={error} />;
  const c = data.catalog ?? {};
  return (
    <>
      <Failure error={error} />
      <div className="panel-stats">
        <div><strong>{number(c.movies)}</strong><span>Фильмов</span></div>
        <div><strong>{number(c.shows)}</strong><span>Сериалов</span></div>
        <div><strong>{number(c.seasons)}</strong><span>Сезонов</span></div>
        <div><strong>{number(c.episodes)}</strong><span>Эпизодов</span></div>
        <div><strong>{number(c.people)}</strong><span>Персон</span></div>
        <div><strong>{bytes(data.database_bytes)}</strong><span>База данных</span></div>
        <div className="wide"><strong>{dateTime(data.titles_updated_at)}</strong><span>Последнее изменение тайтла</span></div>
      </div>
      <section className="panel-card">
        <header><div><h2>Наши данные</h2><p>Раздачи, дорожки и то, что перенесено из KinoGo (оценка Postgres)</p></div></header>
        <div className="panel-card-body">
          <table className="panel-table"><tbody>
            {Object.entries(OURS).map(([k, label]) => (
              <tr key={k}><td>{label}</td><td><code>{k === "kinogo_releases" ? "kg.rel_submit_log" : k}</code></td><td style={{ textAlign: "right" }}>{number(data.ours[k] ?? 0)}</td></tr>
            ))}
          </tbody></table>
        </div>
      </section>
      <section className="panel-card">
        <header><div><h2>Последние запуски задач</h2><p>Из scheduled_job_runs: туда пишут updater и часть воркеров</p></div></header>
        <div className="panel-card-body">
          {data.runs.length === 0 ? <p className="panel-muted">Запусков пока не было.</p> : (
            <table className="panel-table">
              <thead><tr><th>Задача</th><th>Статус</th><th>Начало</th><th>Конец</th><th>Ошибка</th></tr></thead>
              <tbody>{data.runs.map((r, i) => (
                <tr key={i}>
                  <td><code>{String(r.job_name)}</code></td>
                  <td><span className={r.status === "succeeded" ? "panel-badge ok" : r.status === "failed" ? "panel-badge bad" : "panel-badge warn"}>{String(r.status)}</span></td>
                  <td>{dateTime(r.started_at)}</td>
                  <td>{dateTime(r.finished_at)}</td>
                  <td className="panel-muted">{String(r.error ?? "")}</td>
                </tr>
              ))}</tbody>
            </table>
          )}
        </div>
      </section>
      <section className="panel-card">
        <header><div><h2>Расход провайдеров</h2><p>За сегодня и вчера (UTC)</p></div></header>
        <div className="panel-card-body">
          {data.usage.length === 0 ? <p className="panel-muted">Запросов к провайдерам пока не учтено.</p> : (
            <table className="panel-table">
              <thead><tr><th>Провайдер</th><th>День</th><th>Запросов</th><th>Фоновых</th><th>Осталось</th><th>Лимит</th></tr></thead>
              <tbody>{data.usage.map((r, i) => (
                <tr key={i}>
                  <td>{String(r.provider)}</td><td>{String(r.day).slice(0, 10)}</td><td>{number(r.requests)}</td>
                  <td>{number(r.background_requests)}</td><td>{r.remaining == null ? "—" : number(r.remaining)}</td>
                  <td>{r.request_limit == null ? "—" : number(r.request_limit)}</td>
                </tr>
              ))}</tbody>
            </table>
          )}
        </div>
      </section>
    </>
  );
}

interface WorkerItem {
  name: string;
  title: string;
  group: string;
  requires: string[];
  enabled: boolean;
  runs: boolean;
  missing: string[];
  schedule: string | null;
  every: string | null;
  in_file: boolean;
  fields: FieldView[];
}

export function WorkersSection() {
  const { data, error, reload } = usePanel<{ items: WorkerItem[]; defaults: FieldView[] }>("workers");
  const [busy, setBusy] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  if (!data) return <Failure error={error} />;
  const toggle = async (w: WorkerItem) => {
    setBusy(w.name);
    setSaveError(null);
    try {
      await saveConfig(["workers", w.name, "enabled"], !w.enabled);
      await reload();
    } catch (cause) {
      setSaveError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setBusy(null);
    }
  };
  const groups = [...new Set(data.items.map((w) => w.group))];
  return (
    <>
      <Failure error={error ?? saveError} />
      {groups.map((g) => (
        <section className="panel-card" key={g}>
          <header><h2>{g}</h2></header>
          <div className="panel-card-body">
            {data.items.filter((w) => w.group === g).map((w) => (
              <div className="panel-worker" key={w.name}>
                <button type="button" className={w.enabled ? "panel-toggle on" : "panel-toggle"} aria-pressed={w.enabled}
                  aria-label={`Включить ${w.name}`} disabled={busy === w.name} onClick={() => void toggle(w)} />
                <div>
                  <h3>{w.title}</h3>
                  <p>
                    <code className="panel-mono">{w.name}</code>
                    {w.schedule ? <> · в {String(w.schedule)}</> : w.every ? <> · каждые {String(w.every)}</> : null}
                    {w.requires.length > 0 && <> · нужно: {w.requires.join(", ")}</>}
                  </p>
                </div>
                <div>
                  {!w.enabled ? <span className="panel-badge">выключен</span>
                    : w.runs ? <span className="panel-badge ok">работает</span>
                    : <span className="panel-badge warn" title={w.missing.join("; ")}>ждёт: {w.missing.join("; ")}</span>}
                </div>
                {w.in_file && w.fields.length > 0 && (
                  <details>
                    <summary>Настройки</summary>
                    <div className="panel-fields">
                      {w.fields.filter((f) => f.path[2] !== "enabled").map((f) => (
                        <FieldRow key={f.key} field={f} label={f.path.slice(2).join(".")} onSaved={() => void reload()} />
                      ))}
                    </div>
                  </details>
                )}
              </div>
            ))}
          </div>
        </section>
      ))}
    </>
  );
}

interface ProviderItem {
  name: string;
  title: string;
  hint: string;
  key: string | null;
  ready: boolean;
  reason: string;
  fields: FieldView[];
}

export function ProvidersSection() {
  const { data, error, reload } = usePanel<{ items: ProviderItem[] }>("providers");
  if (!data) return <Failure error={error} />;
  return (
    <>
      <Failure error={error} />
      {data.items.map((p) => (
        <section className="panel-card" key={p.name}>
          <header>
            <div><h2>{p.title}</h2>{p.hint && <p>{p.hint}</p>}</div>
            <span className={p.ready ? "panel-badge ok" : "panel-badge warn"}>{p.ready ? "готов" : p.reason}</span>
          </header>
          <div className="panel-card-body panel-fields">
            {p.fields.map((f) => (
              <FieldRow key={f.key} field={f} label={f.path.slice(2).join(".")} onSaved={() => void reload()} />
            ))}
          </div>
        </section>
      ))}
    </>
  );
}

export function SyncSection() {
  const { data, error, reload } = usePanel<{
    catalog_sync: FieldView[];
    import_worker: FieldView[];
    export_worker: FieldView[];
    import_enabled: boolean;
    base: { source_id: string; seq: string; date: string };
    applied: Row[];
  }>("sync");
  if (!data) return <Failure error={error} />;
  const last = data.applied[0];
  const block = (title: string, intro: string, fields: FieldView[], cut: number) => (
    <section className="panel-card">
      <header><div><h2>{title}</h2><p>{intro}</p></div></header>
      <div className="panel-card-body panel-fields">
        {fields.map((f) => <FieldRow key={f.key} field={f} label={f.path.slice(cut).join(".")} onSaved={() => void reload()} />)}
      </div>
    </section>
  );
  return (
    <>
      <Failure error={error} />
      <div className="panel-stats">
        <div><strong>{data.base.seq || "—"}</strong><span>Базовый номер (из дампа)</span></div>
        <div><strong>{last ? String(last.seq ?? "—") : "—"}</strong><span>Последний применённый файл</span></div>
        <div className="wide"><strong>{last ? dateTime(last.applied_at) : "—"}</strong><span>Когда применён</span></div>
      </div>
      {block("Каталог: синхронизация", "Обмен изменениями каталога между узлами: import — получать с источника, export — раздавать свои.", data.catalog_sync, 2)}
      <ImportCard full={data.import_enabled} fields={data.import_worker} onSaved={() => void reload()} />
      {block("Воркер экспорта", "Включает выпуск своих файлов изменений.", data.export_worker, 2)}
      {data.import_enabled ? <section className="panel-card">
        <header><div><h2>Применённые файлы</h2><p>Последние 20 из catalog_sync_applied</p></div></header>
        <div className="panel-card-body">
          {data.applied.length === 0 ? <p className="panel-muted">Ещё ни одного.</p> : (
            <table className="panel-table">
              <thead><tr><th>№</th><th>Файл</th><th>Выпущен</th><th>Применён</th></tr></thead>
              <tbody>{data.applied.map((r, i) => (
                <tr key={i}><td>{String(r.seq ?? "")}</td><td><code>{String(r.file_name)}</code></td><td>{dateTime(r.source_created_at)}</td><td>{dateTime(r.applied_at)}</td></tr>
              ))}</tbody>
            </table>
          )}
        </div>
      </section> : null}
    </>
  );
}

/** The import worker: off or full (catalog-sync-import: their rows over ours), and its settings. */
function ImportCard({ full, fields, onSaved }: { full: boolean; fields: FieldView[]; onSaved: () => void }) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ text: string; err?: boolean } | null>(null);
  const choose = async (next: boolean) => {
    if (next === full) return;
    if (next && !window.confirm(
      "Полный импорт записывает строки источника поверх наших: заполненное нашими воркерами (kp_id, рейтинги, описания) "
      + "может быть затёрто, а удалённое у источника удалится у нас. Включить?")) return;
    setBusy(true);
    setNote(null);
    try {
      await saveConfig(["workers", "catalog-sync-import", "enabled"], next);
      setNote({ text: "Сохранено. Применится в течение 15 секунд." });
      onSaved();
    } catch (cause) {
      setNote({ text: cause instanceof Error ? cause.message : String(cause), err: true });
    } finally {
      setBusy(false);
    }
  };
  const intro = full
    ? "Полный: штатный catalog-sync-import применяет файлы источника целиком, поверх наших данных, с удалениями. "
      + "Источник и роль import задаются в «Каталог: синхронизация». every — как часто проверять."
    : "Изменения каталога ни у кого не берутся.";
  return (
    <section className="panel-card">
      <header><div><h2>Воркер импорта</h2><p>{intro}</p></div></header>
      <div className="panel-card-body panel-fields">
        <div className="panel-field">
          <div className="panel-field-name">Режим</div>
          <div className="panel-field-edit">
            <select value={full ? "full" : "off"} disabled={busy} onChange={(e) => void choose(e.target.value === "full")}>
              <option value="off">Выключен</option>
              <option value="full">Полный (штатный импорт)</option>
            </select>
            {note && <span className={note.err ? "panel-field-note err" : "panel-field-note"}>{note.text}</span>}
          </div>
        </div>
        {full && fields.map((f) => <FieldRow key={f.key} field={f} label={f.path.slice(2).join(".")} onSaved={onSaved} />)}
      </div>
    </section>
  );
}

export function SettingsSection() {
  const { data, error, reload } = usePanel<{ groups: { title: string; fields: FieldView[] }[] }>("settings");
  if (!data) return <Failure error={error} />;
  return (
    <>
      <Failure error={error} />
      {data.groups.map((g) => (
        <section className="panel-card" key={g.title}>
          <header><h2>{g.title}</h2></header>
          <div className="panel-card-body panel-fields">
            {g.fields.map((f) => <FieldRow key={f.key} field={f} onSaved={() => void reload()} />)}
          </div>
        </section>
      ))}
    </>
  );
}

type Ev = Record<string, unknown>;

/** A journal line's words: the panel's change, a tracker's event (kinogo/crawl.py, kinogo/trackers/tracker.py) or IntroDB's dump laid (kinogo/introdb.py). */
function eventText(kind: string, d: Ev): { text: string; level: "" | "ok" | "warn" | "bad" } {
  const err = d.error ? `: ${String(d.error)}` : "";
  const at = (d.section ? `раздел ${String(d.section)}` : "") + (d.cursor ? `, стр. ${String(d.cursor)}` : "");
  switch (kind) {
    case "login": return d.error ? { text: `вход не удался${err}`, level: "bad" } : { text: "вход выполнен", level: "ok" };
    case "cookie": return { text: "в настройках новые cookie: прежняя сессия сброшена, пауза снята", level: "ok" };
    case "gated": return { text: "сайт показал проверку браузера: обход остановлен до новых cookie и User-Agent", level: "bad" };
    case "pause": return { text: `ответил 429: пауза ${number(d.minutes)} мин`, level: "warn" };
    case "error": return { text: `ошибка${err}`, level: "bad" };
    case "recovered": return { text: `снова отвечает (ошибок подряд было ${number(d.fails)})`, level: "ok" };
    case "failing": return { text: `сбоит (${at}), отдых ${number(d.minutes)} мин${err}`, level: "warn" };
    case "skipped": return { text: `страница пропущена (${at}${d.catchup ? ", догонка" : ""})${err}`, level: "warn" };
    case "section": return {
      text: `${at} пройден (${number(d.n)} из ${number(d.of)}): ${number(d.pages)} стр., новых раздач ${number(d.stored)}`, level: "" };
    case "cycle": return { text: `начат обход каталога: разделов ${number(d.sections)}, из них новых ${number(d.new)}`, level: "" };
    case "cycle_done": return { text: `обход каталога завершён: новых раздач ${number(d.stored)} за ${number(d.hours)} ч`, level: "ok" };
    case "catchup": return { text: "новых раздач больше, чем на первой странице: догоняет по разделам", level: "" };
    case "catchup_done": return { text: `догнал: новых раздач ${number(d.stored)} за ${number(d.minutes)} мин`, level: "ok" };
    case "introdb_dump": return {
      text: `выгрузка IntroDB от ${String(d.generated ?? "")}: отрезков ${number(d.rows)} (из них «нет отрезка» ${number(d.absent)}), `
        + `тайтлов ${number(d.titles)}`, level: "ok" };
    default: return { text: kind, level: "" };
  }
}

export function AuditSection() {
  const { data, error } = usePanel<{
    items: Row[];
    names: Record<string, string>;
  }>("audit", 30_000);
  const [only, setOnly] = useState("");
  if (!data) return <Failure error={error} />;
  const who = (r: Row) => (r.source === "panel" ? "panel" : `${String(r.source)}/${String(r.target)}`);
  const label = (k: string) => (k === "panel" ? "Панель" : data.names[k.split("/")[1]] ?? k.split("/")[1]);
  const groups = [...new Set(data.items.map(who))].sort((a, b) => label(a).localeCompare(label(b), "ru"));
  const items = only ? data.items.filter((r) => who(r) === only) : data.items;
  return (
    <>
    <section className="panel-card">
      <header><div><h2>События</h2><p>Правки из панели и события обхода трекеров.</p></div></header>
      <div className="panel-card-body">
        <div className="panel-chips">
          <button type="button" className={only === "" ? "panel-chip on" : "panel-chip"} onClick={() => setOnly("")}>Всё</button>
          {groups.map((g) => (
            <button type="button" key={g} className={only === g ? "panel-chip on" : "panel-chip"} onClick={() => setOnly(g)}>{label(g)}</button>
          ))}
        </div>
        {items.length === 0 ? <p className="panel-muted">Записей пока нет.</p> : (
          <table className="panel-table">
            <thead><tr><th>Когда</th><th>Кто</th><th>Что</th></tr></thead>
            <tbody>{items.map((r, i) => {
              const d = (r.data ?? {}) as Ev;
              if (r.source === "panel") {
                return (
                  <tr key={i}>
                    <td className="panel-nowrap">{dateTime(r.at)}</td><td>{String(r.target)}</td>
                    <td><code>{String(d.target)}</code>: <span className="panel-muted">{String(d.before) || "—"}</span> → {String(d.after) || "—"}</td>
                  </tr>
                );
              }
              const e = eventText(String(r.kind), d);
              return (
                <tr key={i}>
                  <td className="panel-nowrap">{dateTime(r.at)}</td><td>{label(who(r))}</td>
                  <td className={e.level ? `panel-ev ${e.level}` : undefined}>{e.text}</td>
                </tr>
              );
            })}</tbody>
          </table>
        )}
      </div>
    </section>
    </>
  );
}

interface Step { at: number; ms: number; seen: number; new: number; err?: string }

interface SeedServer {
  key_id: number; name: string; revoked: boolean; calls: number; sent: number; updated: number;
  hour_sent: number; hour_updated: number; last: number;
}

interface TrackServer {
  key_id: number | null; name: string; revoked: boolean; week: number; week_ok: number; week_fresh: number;
  day: number; day_ok: number; day_fresh: number; last: number;
}

/** Tracks the KinoGo servers read from torrents and hand in (kg.probe_log, a week kept). */
function TracksFromServers({ items, now }: { items: TrackServer[]; now: number }) {
  return (
    <section className="panel-card">
      <header><div><h2>Дорожки от клиентов</h2>
        <p>Серверы KinoGo читают дорожки торрентов, которые смотрят их пользователи, и присылают сюда; воркер probes-inbox разбирает их раз в минуту. «Новых» — торренты, о дорожках которых раньше ничего не было; остальные обновили уже известные. Журнал хранится неделю.</p></div></header>
      <div className="panel-card-body">
        {items.length === 0 ? <p className="panel-muted">За неделю ни одной отправки.</p> : (
          <table className="panel-table">
            <thead><tr><th>Сервер (ключ)</th><th>За сутки: пришло / новых</th><th>За неделю: пришло / новых</th><th>Не прочитано</th><th>Последняя</th></tr></thead>
            <tbody>{items.map((s) => (
              <tr key={String(s.key_id)}>
                <td>{s.name}{s.key_id !== null && <> <span className="panel-muted">#{s.key_id}</span></>}{s.revoked && <> <span className="panel-badge warn">отозван</span></>}</td>
                <td>{number(s.day)} / {number(s.day_fresh)}</td>
                <td>{number(s.week)} / {number(s.week_fresh)}</td>
                <td>{s.week - s.week_ok > 0 ? <span className="panel-badge warn">{number(s.week - s.week_ok)}</span> : "0"}</td>
                <td>{ago(now, s.last)}</td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </div>
    </section>
  );
}

/** Releases the KinoGo servers' live searches found, sent to the table (kg.rel_submit_log, a week kept; shown: a day). */
function ReleasesFromServers({ items, now }: { items: SeedServer[]; now: number }) {
  return (
    <section className="panel-card">
      <header><div><h2>Раздачи от клиентов</h2>
        <p>Серверы KinoGo после живого поиска по трекеру присылают найденные раздачи. В базу добавляются только те, которых в ней не было (в «Новых раздачах» они с пометкой «от KinoGo»); у известных заполняются только пустые поля. Показаны сутки.</p></div></header>
      <div className="panel-card-body">
        {items.length === 0 ? <p className="panel-muted">За сутки ни одной отправки.</p> : (
          <table className="panel-table">
            <thead><tr><th>Сервер (ключ)</th><th>Отправок</th><th>Прислано раздач</th><th>Новых в базе</th><th>За час</th><th>Последняя</th></tr></thead>
            <tbody>{items.map((s) => (
              <tr key={s.key_id}>
                <td>{s.name} <span className="panel-muted">#{s.key_id}</span>{s.revoked && <> <span className="panel-badge warn">отозван</span></>}</td>
                <td>{number(s.calls)}</td>
                <td>{number(s.sent)}</td>
                <td>{number(s.updated)}</td>
                <td>{number(s.hour_updated)} новых из {number(s.hour_sent)}</td>
                <td>{ago(now, s.last)}</td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </div>
    </section>
  );
}

/** Live seeders the KinoGo servers send after their users' searches (kg.seed_log, a day kept). */
function SeedsFromServers({ items, now }: { items: SeedServer[]; now: number }) {
  return (
    <section className="panel-card">
      <header><div><h2>Сиды от клиентов</h2>
        <p>Серверы KinoGo после живого поиска по трекеру присылают сиды и личеры найденных раздач. Обновляются только раздачи, которые есть в базе, и только если цифры изменились. Журнал хранится сутки.</p></div></header>
      <div className="panel-card-body">
        {items.length === 0 ? <p className="panel-muted">За сутки ни одной отправки.</p> : (
          <table className="panel-table">
            <thead><tr><th>Сервер (ключ)</th><th>Отправок</th><th>Прислано раздач</th><th>Обновлено</th><th>За час</th><th>Последняя</th></tr></thead>
            <tbody>{items.map((s) => (
              <tr key={s.key_id}>
                <td>{s.name} <span className="panel-muted">#{s.key_id}</span>{s.revoked && <> <span className="panel-badge warn">отозван</span></>}</td>
                <td>{number(s.calls)}</td>
                <td>{number(s.sent)}</td>
                <td>{number(s.updated)}</td>
                <td>{number(s.hour_updated)} из {number(s.hour_sent)}</td>
                <td>{ago(now, s.last)}</td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </div>
    </section>
  );
}

interface NewRelease { tracker: string; ref: string; title: string; details: string; size: number; seeders: number; date: number; first_seen: number; kinogo?: boolean }

function ago(now: number, at: number): string {
  const s = Math.max(0, now - at);
  if (s < 60) return "только что";
  if (s < 3600) return `${Math.floor(s / 60)} мин назад`;
  if (s < 86400) return `${Math.floor(s / 3600)} ч назад`;
  return unix(at);
}

/** The releases new to the table: the trackers with their counts (a filter), the newest of them. */
type Source = "" | "walk" | "kinogo";

interface NewCount { id: string; name: string; hour: number; day: number; kg_hour: number; kg_day: number }

/** The new releases' page: counts by tracker (every 30 s) and the releases themselves, page by page. */
export function ReleasesSection() {
  const { data, error } = usePanel<{ now: number; trackers: NewCount[] }>("releases", 30_000);
  if (!data) return <Failure error={error} />;
  return <NewReleases items={data.trackers} now={data.now} />;
}

function NewReleases({ items, now }: { items: NewCount[]; now: number }) {
  const [only, setOnly] = useState("");
  const [src, setSrc] = useState<Source>("");
  const [page, setPage] = useState(1);
  // the first page follows the new ones (every 30 s); a later page stays put while it is read
  const { data, error } = usePanel<{ page: number; size: number; more: boolean; rows: NewRelease[] }>(
    `new-releases?tracker=${encodeURIComponent(only)}&src=${src}&page=${page}`, page === 1 ? 30_000 : 0);
  const names = Object.fromEntries(items.map((t) => [t.id, t.name]));
  const shown = data?.rows ?? [];
  // a tracker's count for the source picked: all, the walk's (all less the live search's), the live search's
  const count = (t: NewCount, s: Source, hour = false) => {
    const all = hour ? t.hour : t.day;
    const kg = hour ? t.kg_hour : t.kg_day;
    return s === "kinogo" ? kg : s === "walk" ? Math.max(0, all - kg) : all;
  };
  const total = (s: Source) => items.reduce((n, t) => n + count(t, s), 0);
  const pick = (id: string) => {
    setOnly(id);
    setPage(1);
  };
  const source = (s: Source) => {
    setSrc(s);
    setPage(1);
  };
  const sources: [Source, string, string][] = [
    ["", "Все", "Все новые раздачи"],
    ["walk", "Обход трекеров", "Свежие страницы и обход каталога"],
    ["kinogo", "От KinoGo", "Нашёл живой поиск серверов KinoGo"],
  ];
  const pager = (
    <div className="panel-pager">
      <button type="button" className="panel-btn" disabled={page <= 1} onClick={() => setPage(1)}>« Первая</button>
      <button type="button" className="panel-btn" disabled={page <= 1} onClick={() => setPage(page - 1)}>‹ Новее</button>
      <span className="panel-muted">страница {page}{data ? `, строки ${number((page - 1) * data.size + 1)}–${number((page - 1) * data.size + shown.length)}` : ""}</span>
      <button type="button" className="panel-btn" disabled={!data?.more} onClick={() => setPage(page + 1)}>Старее ›</button>
    </div>
  );
  return (
    <section className="panel-card">
      <header><div><h2>Новые раздачи</h2>
        <p>Раздачи, впервые попавшие в базу: со свежих страниц трекеров (раз в несколько минут), из обхода каталога и из живого поиска серверов KinoGo (с пометкой «от KinoGo»). Числа — за сутки; по 50 на странице, первая обновляется сама.</p></div></header>
      <div className="panel-card-body">
        <div className="panel-seg" role="tablist" aria-label="Откуда раздачи">
          {sources.map(([s, label, hint]) => (
            <button type="button" role="tab" aria-selected={src === s} key={s || "all"} className={src === s ? "on" : ""}
              title={hint} onClick={() => source(s)}>{label} <b>{number(total(s))}</b></button>
          ))}
        </div>
        <div className="panel-tiles">
          <button type="button" className={only === "" ? "panel-tile on" : "panel-tile"} onClick={() => pick("")}>
            <span>Все трекеры</span><b>{number(total(src))}</b><small>за сутки</small>
          </button>
          {[...items].sort((a, b) => count(b, src) - count(a, src) || a.name.localeCompare(b.name)).map((t) => {
            const n = count(t, src);
            const cls = ["panel-tile", only === t.id ? "on" : "", n === 0 ? "idle" : ""].filter(Boolean).join(" ");
            return (
              <button type="button" key={t.id} className={cls} onClick={() => pick(t.id)}>
                <span>{t.name}</span><b>{number(n)}</b><small>{count(t, src, true) ? `+${number(count(t, src, true))} за час` : "за сутки"}</small>
              </button>
            );
          })}
        </div>
        <Failure error={error} />
        {!data ? <p className="panel-muted">Загрузка…</p> : shown.length === 0 ? <p className="panel-muted">Новых раздач нет.</p> : (
          <>
          {pager}
          <table className="panel-table">
            <thead><tr><th>Раздача</th>{only ? null : <th>Трекер</th>}<th>Размер</th><th>Сиды</th><th>Дата на трекере</th><th>Пришла</th></tr></thead>
            <tbody>{shown.map((r) => (
              <tr key={`${r.tracker}/${r.ref}`}>
                <td>{/^https?:\/\//.test(r.details)
                  ? <a href={r.details} target="_blank" rel="noreferrer">{r.title}</a> : r.title}</td>
                {only ? null : <td className="panel-nowrap">{names[r.tracker] ?? r.tracker}</td>}
                <td className="panel-nowrap">{r.size ? bytes(r.size) : "—"}</td>
                <td>{number(r.seeders)}</td>
                <td className="panel-nowrap">{r.date ? new Date(r.date * 1000).toLocaleDateString("ru-RU") : "—"}</td>
                <td className="panel-nowrap">{ago(now, r.first_seen)}
                  {r.kinogo && src !== "kinogo" ? <> <span className="panel-badge" title="Нашёл живой поиск сервера KinoGo, а не обход трекера">от KinoGo</span></> : null}</td>
              </tr>
            ))}</tbody>
          </table>
          {pager}
          </>
        )}
      </div>
    </section>
  );
}

interface TrackerItem {
  id: string;
  name: string;
  type: string;
  known: boolean;
  in_config: boolean;
  enabled: boolean;
  releases: number;
  new_hour: number;
  new_day: number;
  walk: { cycle: number; pos: number; sections: number; cursor: string; stored: number; finished: number; rest: number; section: string } | null;
  catchup: { pos: number; stored: number } | null;
  health: { fails: number; last_ok: number; last_error: string; last_error_at: number; login: string; pause_until: number; site: string; gated?: string; gated_at?: number } | null;
  fresh: Step | null;
  step: Step | null;
  hash: Step | null;
  no_hash: number;
  hashable: boolean;
  fields: FieldView[];
}

const unix = (n: number | undefined) => (n ? dateTime(new Date(n * 1000).toISOString()) : "—");

function walkText(t: TrackerItem): string {
  const w = t.walk;
  if (t.catchup) return `догоняет новые: раздел ${t.catchup.pos + 1}`;
  if (!w) return "ещё не начинал";
  // a walk by release numbers (MegaPeer's "ids" section) has the next number as its cursor: "i154312"
  const at = !w.cursor ? "" : /^i\d+$/.test(w.cursor) ? `, раздача №${number(Number(w.cursor.slice(1)))}` : `, стр. ${w.cursor}`;
  if (w.cycle) return `раздел ${w.pos + 1} из ${w.sections}${at} · +${number(w.stored)} за проход`;
  if (w.finished) return `каталог пройден целиком ${unix(w.finished)}, новое приносят свежие страницы`;
  return "ждёт";
}

function stepText(s: Step | null): string {
  if (!s) return "—";
  return `${unix(s.at)} · ${s.seen} / новых ${s.new}${s.err ? ` · ошибка: ${s.err}` : ""}`;
}

// the hash step's last release: its hash taken, none on its page, or the error
function hashText(s: Step | null): string {
  if (!s) return "ещё не было";
  return `${unix(s.at)} · ${s.err ? `ошибка: ${s.err}` : s.new ? "хеш получен" : "на странице хеша нет"}`;
}

export function TrackersSection() {
  const { data, error, reload } = usePanel<{ now: number; worker: { enabled: boolean }; items: TrackerItem[]; seeds: SeedServer[]; submitted?: SeedServer[]; tracks: TrackServer[]; common: FieldView[] }>("trackers", 30_000);
  const [busy, setBusy] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  if (!data) return <Failure error={error} />;
  const save = async (key: string, path: string[], value: unknown) => {
    setBusy(key);
    setSaveError(null);
    try {
      await saveConfig(path, value);
      await reload();
    } catch (cause) {
      setSaveError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setBusy(null);
    }
  };
  const now = data.now; // the server's clock, as of this answer
  return (
    <>
      <Failure error={error ?? saveError} />
      <section className="panel-card">
        <div className="panel-card-body">
          <div className="panel-worker">
            <button type="button" className={data.worker.enabled ? "panel-toggle on" : "panel-toggle"} aria-pressed={data.worker.enabled}
              aria-label="Включить обход трекеров" disabled={busy === "worker"}
              onClick={() => void save("worker", ["workers", "trackers-crawl", "enabled"], !data.worker.enabled)} />
            <div>
              <h3>Обход трекеров</h3>
              <p>Новые раздачи каждые 15 минут и проход по разделам каталога в темпе трекера. Ответ 429 ставит трекер на паузу.</p>
            </div>
            <div>{data.worker.enabled ? <span className="panel-badge ok">включён</span> : <span className="panel-badge">выключен</span>}</div>
          </div>
        </div>
      </section>
      <section className="panel-card">
        <header><div><h2>Трекеры</h2><p>Обходятся только включённые здесь. Раздачи — сколько их в базе.</p></div></header>
        <div className="panel-card-body">
          {data.items.map((t) => {
            const h = t.health;
            const paused = h?.pause_until && h.pause_until > now;
            return (
              <div className="panel-worker" key={t.id}>
                <button type="button" className={t.enabled ? "panel-toggle on" : "panel-toggle"} aria-pressed={t.enabled}
                  aria-label={`Обходить ${t.name}`} disabled={busy === t.id || !t.known}
                  onClick={() => void save(t.id, ["trackers", "sites", t.id, "enabled"], !t.enabled)} />
                <div>
                  <h3>{t.name} <span className="panel-muted">· {number(t.releases)} раздач · новых за сутки {number(t.new_day)}, за час {number(t.new_hour)}</span></h3>
                  <p>
                    <code className="panel-mono">{t.id}</code> · {walkText(t)}<br />
                    Свежие: {stepText(t.fresh)}<br />
                    Шаг обхода: {stepText(t.step)}
                    {t.hashable ? <><br />Хеши: без хеша {number(t.no_hash)} · {hashText(t.hash)}</> : null}
                    {h?.login && <><br />Вход: {h.login}</>}
                  </p>
                </div>
                <div>
                  {!t.known ? <span className="panel-badge warn">драйвер не готов</span>
                    : !t.enabled ? <span className="panel-badge">выключен</span>
                    : h?.gated ? <span className="panel-badge bad" title={h.gated}>проверка браузера с {unix(h.gated_at)}: нужны новые cookie и UA</span>
                    : paused ? <span className="panel-badge warn">пауза до {unix(h?.pause_until)}</span>
                    : t.walk?.rest && t.walk.rest > now ? <span className="panel-badge warn">отдыхает до {unix(t.walk.rest)}</span>
                    : h && h.fails >= 3 ? <span className="panel-badge bad" title={h.last_error}>сбоит: {h.last_error}</span>
                    : <span className="panel-badge ok">в обходе</span>}
                </div>
                {t.fields.filter((f) => f.path[3] !== "enabled").length > 0 && (
                  <details>
                    <summary>Настройки</summary>
                    <div className="panel-fields">
                      {t.fields.filter((f) => f.path[3] !== "enabled").map((f) => (
                        <FieldRow key={f.key} field={f} label={f.path.slice(3).join(".")} onSaved={() => void reload()} />
                      ))}
                    </div>
                  </details>
                )}
              </div>
            );
          })}
        </div>
      </section>
      <SeedsFromServers items={data.seeds} now={now} />
      <ReleasesFromServers items={data.submitted ?? []} now={now} />
      <TracksFromServers items={data.tracks} now={now} />
      {data.common.length > 0 && (
        <section className="panel-card">
          <header><div><h2>Общие настройки обхода</h2><p>Раздел trackers в kino.yml: темп (walk), категории (index_cats), FlareSolverr.</p></div></header>
          <div className="panel-card-body panel-fields">
            {data.common.map((f) => <FieldRow key={f.key} field={f} label={f.path.slice(1).join(".")} onSaved={() => void reload()} />)}
          </div>
        </section>
      )}
    </>
  );
}
