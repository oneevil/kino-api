"use client";

import { useState } from "react";
import {
  Check,
  Clipboard,
  Key,
  Lightning,
  PencilSimple,
  Prohibit,
  SpinnerGap,
  TelegramLogo,
  Trash,
  Plus,
  X,
} from "@phosphor-icons/react";
import { copyText } from "@/lib/copy-text";
import { AccountSidebar, type AccountTab } from "@/components/AccountSidebar";

export interface ApiKeyInfo {
  id: number;
  kind?: "user" | "kinogo";
  name: string;
  key_prefix: string;
  rate_limit: number | null;
  created_at: string;
  last_used_at: string | null;
  revoked_at?: string | null;
  user_id?: number;
  user_display?: string;
}

export interface UserInfo {
  id: number;
  username: string;
  telegram_id: string;
  telegram_username: string | null;
  telegram_first_name: string | null;
  telegram_last_name: string | null;
  created_at: string;
  is_admin?: boolean;
}

const MAX_ADMIN_RPS = 30;
const RPS_PRESETS = [3, 6, 8, 10, 15, 20, 30];

export function AccountPanel({
  user,
  initialKeys,
  initialAdminKeys = [],
  defaultRps = 8,
  initialTab = "key",
}: {
  user: UserInfo;
  initialKeys: ApiKeyInfo[];
  initialAdminKeys?: ApiKeyInfo[];
  defaultRps?: number;
  initialTab?: AccountTab;
}) {
  const rpsPresets = Array.from(new Set([defaultRps, ...RPS_PRESETS])).filter((value) => value <= MAX_ADMIN_RPS).sort((a, b) => a - b);

  const [tab, setTab] = useState<AccountTab>(initialTab === "admin" && user.is_admin ? "admin" : "key");
  const [keys, setKeys] = useState(initialKeys);
  const [adminKeys, setAdminKeys] = useState(initialAdminKeys);
  const [adminFilter, setAdminFilter] = useState<"my" | "all">("my");

  // Personal token creation state
  const [newToken, setNewToken] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [keyLoading, setKeyLoading] = useState(false);

  // Admin key creation state
  const [showCreate, setShowCreate] = useState(false);
  const [createName, setCreateName] = useState("");
  const [createRps, setCreateRps] = useState<number | "">(8);
  const [createKinogo, setCreateKinogo] = useState(false);
  const [creatingKey, setCreatingKey] = useState(false);
  const [adminNewToken, setAdminNewToken] = useState<string | null>(null);
  const [adminCopied, setAdminCopied] = useState(false);

  // Admin key editing state
  const [editingKeyId, setEditingKeyId] = useState<number | null>(null);
  const [editName, setEditName] = useState("");
  const [editRps, setEditRps] = useState<string>("");
  const [editKinogo, setEditKinogo] = useState(false);
  const [savingKeyId, setSavingKeyId] = useState<number | null>(null);

  const telegramLabel = user.telegram_username
    ? `@${user.telegram_username}`
    : `Telegram ID ${user.telegram_id}`;

  async function refreshPersonal() {
    const response = await fetch("/api/auth/me");
    const data = await response.json();
    if (response.ok) setKeys(data.data.apiKeys);
  }

  async function refreshAdminKeys() {
    const response = await fetch("/api/admin/keys/list");
    const data = await response.json();
    if (response.ok) setAdminKeys(data.data.keys);
  }

  async function generateKey() {
    if (
      keys.length &&
      !window.confirm("Текущий API-ключ сразу перестанет работать. Выпустить новый?")
    )
      return;
    setKeyLoading(true);
    try {
      const response = await fetch("/api/auth/api-key", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: "Default" }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error?.message);
      setNewToken(data.data.token);
      await refreshPersonal();
    } catch (cause) {
      window.alert(cause instanceof Error ? cause.message : "Не удалось создать ключ");
    } finally {
      setKeyLoading(false);
    }
  }

  async function handleCreateAdminKey(e: React.FormEvent) {
    e.preventDefault();
    if (typeof createRps === "number" && createRps > MAX_ADMIN_RPS) {
      window.alert(`Лимит не может превышать ${MAX_ADMIN_RPS} запросов в секунду.`);
      return;
    }
    setCreatingKey(true);
    try {
      const response = await fetch("/api/admin/keys/create", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: createName.trim() || "Дополнительный ключ",
          userId: user.id,
          // a KinoGo server's key without a limit unless one is typed (its batches come in bursts)
          rateLimit: typeof createRps === "number" && createRps > 0 ? createRps : createKinogo ? 0 : defaultRps,
          kind: createKinogo ? "kinogo" : "user",
        }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error?.message);
      setAdminNewToken(data.data.token);
      setShowCreate(false);
      setCreateName("");
      setCreateRps(defaultRps);
      setCreateKinogo(false);
      await refreshAdminKeys();
    } catch (cause) {
      window.alert(cause instanceof Error ? cause.message : "Не удалось создать ключ");
    } finally {
      setCreatingKey(false);
    }
  }

  function startEdit(key: ApiKeyInfo) {
    setEditingKeyId(key.id);
    setEditName(key.name || "");
    setEditRps(String(key.rate_limit ?? defaultRps));
    setEditKinogo(key.kind === "kinogo");
  }

  async function handleSaveEdit(keyId: number) {
    const parsed = Number(editRps);
    if (!Number.isFinite(parsed) || (parsed !== 0 && (parsed < 1 || parsed > MAX_ADMIN_RPS))) {
      window.alert(`Лимит должен быть от 1 до ${MAX_ADMIN_RPS} запросов в секунду или 0 — без лимита.`);
      return;
    }
    setSavingKeyId(keyId);
    try {
      const response = await fetch("/api/admin/keys/update", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          keyId,
          name: editName.trim() || "Без названия",
          rateLimit: Math.round(parsed),
          kind: editKinogo ? "kinogo" : "user",
        }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error?.message);
      setEditingKeyId(null);
      await refreshAdminKeys();
      await refreshPersonal();
    } catch (cause) {
      window.alert(cause instanceof Error ? cause.message : "Не удалось обновить ключ");
    } finally {
      setSavingKeyId(null);
    }
  }

  async function handleRevokeKey(keyId: number) {
    if (!window.confirm("Отозвать этот API-ключ? Он сразу перестанет действовать."))
      return;
    try {
      const response = await fetch("/api/admin/keys/revoke", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ keyId }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error?.message);
      await refreshAdminKeys();
      await refreshPersonal();
    } catch (cause) {
      window.alert(cause instanceof Error ? cause.message : "Не удалось отозвать ключ");
    }
  }

  async function handleDeleteKey(keyId: number) {
    if (
      !window.confirm(
        "Удалить этот API-ключ навсегда? Он будет полностью стёрт из базы данных.",
      )
    )
      return;
    try {
      const response = await fetch("/api/admin/keys/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ keyId }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error?.message);
      await refreshAdminKeys();
      await refreshPersonal();
    } catch (cause) {
      window.alert(cause instanceof Error ? cause.message : "Не удалось удалить ключ");
    }
  }

  const myAdminKeys = adminKeys.filter((k) => k.user_id === user.id);
  const displayedAdminKeys = adminFilter === "my" ? myAdminKeys : adminKeys;

  return (
    <div className="account-layout">
      <AccountSidebar
        user={user}
        active={tab}
        onTab={(next) => {
          setTab(next);
          if (next === "admin") refreshAdminKeys();
        }}
      />

      <div className="account-content">
        {tab === "key" ? (
          <>
            <header>
              <span>ЛИЧНЫЙ КАБИНЕТ</span>
              <h1>Доступ к Kino API</h1>
              <p>Управляйте ключом своего Telegram-аккаунта.</p>
            </header>

            <section className="account-section telegram-account">
              <TelegramLogo size={21} weight="fill" />
              <div>
                <strong>Telegram подключён</strong>
                <span>{telegramLabel} · сессия входа действует 30 дней</span>
              </div>
            </section>

            <section className="account-section" id="api-key">
              <div className="account-section-title">
                <div>
                  <h2>API-ключ</h2>
                  <p>Передавайте ключ в заголовке Authorization: Bearer.</p>
                </div>
                <button
                  className="account-primary"
                  onClick={generateKey}
                  disabled={keyLoading}
                >
                  {keyLoading && <SpinnerGap className="spin" size={17} />}
                  {keys.length ? "Перевыпустить ключ" : "Создать API-ключ"}
                </button>
              </div>

              {newToken ? (
                <div className="new-token">
                  <div>
                    <strong>Скопируйте ключ сейчас</strong>
                    <span>После закрытия он больше не будет показан полностью.</span>
                  </div>
                  <div>
                    <code>{newToken}</code>
                    <button
                      onClick={async () => {
                        if (await copyText(newToken)) {
                          setCopied(true);
                          setTimeout(() => setCopied(false), 1200);
                        }
                      }}
                      aria-label="Скопировать API-ключ"
                    >
                      {copied ? <Check size={18} /> : <Clipboard size={18} />}
                    </button>
                  </div>
                  <button className="token-dismiss" onClick={() => setNewToken(null)}>
                    Я сохранил ключ
                  </button>
                </div>
              ) : keys.length ? (
                <div className="account-keys-stack">
                  {keys.map((k) => (
                    <div key={k.id} className="key-row">
                      <span className="key-icon">
                        <Key size={18} />
                      </span>
                      <div>
                        {keys.length > 1 && (
                          <div style={{ fontSize: "11px", fontWeight: 600, color: "#8da399", marginBottom: "2px" }}>
                            {k.name || "Default"}
                          </div>
                        )}
                        <code>{k.key_prefix}••••••••••••</code>
                        <span>
                          Создан {new Date(k.created_at).toLocaleDateString("ru-RU")} ·{" "}
                          {k.last_used_at
                            ? `последний запрос ${new Date(k.last_used_at).toLocaleDateString("ru-RU")}`
                            : "ещё не использовался"}
                        </span>
                      </div>
                      <div className="key-row-side">
                        <i className="status-active">Активен</i>
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <div className="account-empty">
                  <Key size={25} />
                  <strong>Ключ ещё не создан</strong>
                  <span>Создайте его, чтобы выполнять запросы к API.</span>
                </div>
              )}
            </section>
          </>
        ) : (
          <>
            <header>
              <span>АДМИН-ПАНЕЛЬ</span>
              <h1>Управление API-ключами</h1>
              <p>
                Ключи используются только для авторизации. Базовый лимит — {defaultRps} rps
                на каждый IP; для отдельного ключа можно задать свой лимит на IP.
              </p>
              <a className="account-secondary" href="/admin/ips">
                Статистика и баны по IP
              </a>
            </header>

            <div className="admin-stats-strip">
              <div>
                <strong>
                  {adminKeys.filter((k) => !k.revoked_at).length}
                </strong>
                <span>Активных ключей</span>
              </div>
              <div>
                <strong>
                  {adminKeys.filter((k) => k.last_used_at).length}
                </strong>
                <span>С запросами</span>
              </div>
              <div>
                <strong>{new Set(adminKeys.map((k) => k.user_id)).size}</strong>
                <span>Пользователей</span>
              </div>
              <div>
                <strong>{defaultRps} req/s</strong>
                <span>Базовый лимит на IP</span>
              </div>
            </div>

            <section className="account-section">
              <div className="account-section-title">
                <div>
                  <h2>Дополнительные ключи и лимиты</h2>
                  <p>
                    Выпускайте ключи для парсеров, ботов или партнеров. Лимит
                    ключа применяется к каждому IP клиента отдельно.
                  </p>
                </div>
                <button
                  className="account-primary"
                  onClick={() => setShowCreate(!showCreate)}
                >
                  {showCreate ? <X size={16} /> : <Plus size={16} />}
                  {showCreate ? "Закрыть" : "Создать ключ"}
                </button>
              </div>

              {showCreate && (
                <form className="admin-create-card" onSubmit={handleCreateAdminKey}>
                  <div className="admin-create-header">
                    <strong>Новый дополнительный API-ключ</strong>
                    <span>
                      Ключ нужен для авторизации. Его лимит применяется к каждому IP
                      клиента отдельно. По умолчанию — {defaultRps} req/s.
                    </span>
                  </div>

                  <div className="admin-create-grid">
                    <label className="admin-field">
                      <span>Название ключа</span>
                      <input
                        type="text"
                        placeholder="Например: Парсер фильмов или VIP бот"
                        value={createName}
                        onChange={(e) => setCreateName(e.target.value)}
                        required
                        maxLength={60}
                      />
                    </label>

                    <label className="admin-field">
                      <span>Лимит на IP для ключа (RPS, макс. {MAX_ADMIN_RPS})</span>
                      <input
                        type="number"
                        min={1}
                        max={MAX_ADMIN_RPS}
                        placeholder={String(defaultRps)}
                        value={createRps}
                        onChange={(e) => setCreateRps(e.target.value === "" ? "" : Number(e.target.value))}
                      />
                    </label>
                  </div>

                  <label className="admin-field admin-field-check">
                    <input
                      type="checkbox"
                      checked={createKinogo}
                      onChange={(e) => setCreateKinogo(e.target.checked)}
                    />
                    <span>
                      Сервер KinoGo: ключ пускают в /api/v1/kinogo/* (раздачи, дорожки, сиды, TMDB).
                      Обычным пользователям такой ключ не давайте.
                    </span>
                  </label>

                  <div className="admin-presets-wrap">
                    <span>Быстрый выбор лимита:</span>
                    <div className="admin-presets">
                      {rpsPresets.map((value) => (
                        <button
                          key={value}
                          type="button"
                          className={`admin-preset-btn ${createRps === value ? "active" : ""}`}
                          onClick={() => setCreateRps(value)}
                        >
                          {value} req/s
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="admin-create-actions">
                    <button
                      type="submit"
                      className="account-primary"
                      disabled={creatingKey}
                    >
                      {creatingKey && <SpinnerGap className="spin" size={16} />}
                      Сгенерировать ключ
                    </button>
                    <button
                      type="button"
                      className="account-secondary"
                      onClick={() => setShowCreate(false)}
                    >
                      Отмена
                    </button>
                  </div>
                </form>
              )}

              {adminNewToken && (
                <div className="new-token">
                  <div>
                    <strong>Скопируйте дополнительный ключ сейчас</strong>
                    <span>После закрытия он больше не будет показан полностью.</span>
                  </div>
                  <div>
                    <code>{adminNewToken}</code>
                    <button
                      onClick={async () => {
                        if (await copyText(adminNewToken)) {
                          setAdminCopied(true);
                          setTimeout(() => setAdminCopied(false), 1200);
                        }
                      }}
                      aria-label="Скопировать API-ключ"
                    >
                      {adminCopied ? <Check size={18} /> : <Clipboard size={18} />}
                    </button>
                  </div>
                  <button
                    className="token-dismiss"
                    onClick={() => setAdminNewToken(null)}
                  >
                    Я сохранил ключ
                  </button>
                </div>
              )}

              <div className="admin-filter-bar">
                <button
                  type="button"
                  className={`admin-filter-btn ${adminFilter === "my" ? "active" : ""}`}
                  onClick={() => setAdminFilter("my")}
                >
                  Мои ключи ({myAdminKeys.length})
                </button>
                <button
                  type="button"
                  className={`admin-filter-btn ${adminFilter === "all" ? "active" : ""}`}
                  onClick={() => setAdminFilter("all")}
                >
                  Все ключи пользователей ({adminKeys.length})
                </button>
              </div>

              {displayedAdminKeys.length === 0 ? (
                <div className="account-empty">
                  <Key size={25} />
                  <strong>Нет ключей</strong>
                  <span>Создайте первый дополнительный ключ с помощью кнопки выше.</span>
                </div>
              ) : (
                <div className="admin-keys-list">
                  {displayedAdminKeys.map((k) => {
                    const isEditing = editingKeyId === k.id;
                    const isSaving = savingKeyId === k.id;
                    const isRevoked = Boolean(k.revoked_at);

                    return (
                      <div
                        key={k.id}
                        className={`admin-key-card ${isRevoked ? "revoked" : ""}`}
                      >
                        <div className="admin-key-main">
                          <span className="key-icon">
                            <Key size={18} />
                          </span>
                          <div className="admin-key-details">
                            <div className="admin-key-title-row">
                              <strong>{k.name || "Default"}</strong>
                              {k.kind === "kinogo" && <i className="status-active" title="Ключ сервера KinoGo">KinoGo</i>}
                              {isRevoked ? (
                                <i className="status-revoked">Отозван</i>
                              ) : (
                                <i className="status-active">Активен</i>
                              )}
                            </div>
                            <code>{k.key_prefix}••••••••••••</code>
                            <div className="admin-key-meta">
                              <span>
                                Создан{" "}
                                {new Date(k.created_at).toLocaleDateString("ru-RU")}
                              </span>
                              <span>·</span>
                              <span>
                                {k.last_used_at
                                  ? `запрос ${new Date(k.last_used_at).toLocaleDateString("ru-RU")}`
                                  : "без запросов"}
                              </span>
                              {adminFilter === "all" && k.user_display && (
                                <>
                                  <span>·</span>
                                  <span className="admin-owner-tag">
                                    {k.user_display}
                                  </span>
                                </>
                              )}
                            </div>
                          </div>
                        </div>

                        <div className="admin-key-actions">
                          {isEditing ? (
                            <div className="admin-inline-editor">
                              <label className="admin-inline-field">
                                <span>Имя</span>
                                <input
                                  type="text"
                                  value={editName}
                                  onChange={(e) => setEditName(e.target.value)}
                                  maxLength={60}
                                />
                              </label>
                              <label className="admin-inline-field">
                                <span>Лимит на IP (RPS, 0 — без лимита)</span>
                                <input
                                  type="number"
                                  min={0}
                                  max={MAX_ADMIN_RPS}
                                  placeholder={String(defaultRps)}
                                  value={editRps}
                                  onChange={(e) => setEditRps(e.target.value)}
                                />
                              </label>
                              <label className="admin-inline-field admin-field-check">
                                <input
                                  type="checkbox"
                                  checked={editKinogo}
                                  onChange={(e) => setEditKinogo(e.target.checked)}
                                />
                                <span>Сервер KinoGo</span>
                              </label>
                              <div className="admin-inline-btns">
                                <button
                                  type="button"
                                  className="account-primary admin-btn-sm"
                                  onClick={() => handleSaveEdit(k.id)}
                                  disabled={isSaving}
                                >
                                  {isSaving ? (
                                    <SpinnerGap className="spin" size={14} />
                                  ) : (
                                    "OK"
                                  )}
                                </button>
                                <button
                                  type="button"
                                  className="account-secondary admin-btn-sm"
                                  onClick={() => setEditingKeyId(null)}
                                >
                                  <X size={14} />
                                </button>
                              </div>
                            </div>
                          ) : (
                            <div className="admin-key-controls">
                              <span
                                className="rps-badge"
                                title="Лимит этого ключа применяется к каждому IP клиента"
                              >
                                <Lightning size={14} weight="fill" />
                                <span>Лимит на IP: <strong>{k.rate_limit === 0 ? "без лимита" : `${k.rate_limit ?? defaultRps} req/s`}</strong></span>
                              </span>

                              {!isRevoked ? (
                                <>
                                  <button
                                    type="button"
                                    className="edit-btn"
                                    onClick={() => startEdit(k)}
                                    title="Изменить название и лимит ключа"
                                  >
                                    <PencilSimple size={14} />
                                    <span>Изменить</span>
                                  </button>
                                  <button
                                    type="button"
                                    className="revoke-btn"
                                    onClick={() => handleRevokeKey(k.id)}
                                    title="Отозвать этот ключ"
                                  >
                                    <Prohibit size={14} />
                                    <span>Отозвать</span>
                                  </button>
                                </>
                              ) : null}

                              <button
                                type="button"
                                className="delete-btn"
                                onClick={() => handleDeleteKey(k.id)}
                                title="Удалить этот ключ навсегда из базы"
                              >
                                <Trash size={14} />
                                <span>Удалить</span>
                              </button>
                            </div>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </section>
          </>
        )}
      </div>
    </div>
  );
}
