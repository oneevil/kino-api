"use client";

import { useState } from "react";
import { saveConfig, type FieldView } from "@/components/panel/usePanel";

/**
 * One kino.yml value: its name, what is in effect, and a way to change it. A yes/no applies at once; the rest by
 * «Сохранить». A secret is never shown: only whether it is set and its first and last characters.
 */
export function FieldRow({ field, label, onSaved }: { field: FieldView; label?: string; onSaved?: () => void }) {
  const initial = field.secret ? "" : field.raw === null ? "" : String(field.raw);
  const [text, setText] = useState(initial);
  const [envText, setEnvText] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ text: string; err?: boolean } | null>(null);

  const save = async (value: unknown) => {
    setBusy(true);
    setNote(null);
    try {
      await saveConfig(field.path, value);
      setNote({ text: "Сохранено. Применится в течение 15 секунд." });
      if (field.secret) setText("");
      setEnvText("");
      onSaved?.();
    } catch (cause) {
      setNote({ text: cause instanceof Error ? cause.message : String(cause), err: true });
    } finally {
      setBusy(false);
    }
  };

  const fromEnv = field.env.length > 0;
  // the whole value is one .env reference (${NAME} or ${NAME:-default}): shown as the secrets are, a badge
  const envOnly = fromEnv && typeof field.raw === "string" && /^\$\{[^}]+\}$/.test(field.raw.trim());
  const boolValue = field.value === true || field.value === "true";

  return (
    <div className="panel-field">
      <div className="panel-field-name">
        {label ?? field.key}
        {field.comment && <small>{field.comment}</small>}
        {fromEnv && !field.secret && !envOnly && <small>из .env: {field.env.join(", ")}</small>}
      </div>
      <div className={field.editable && (envOnly || (field.secret && field.type !== "boolean")) ? "panel-field-edit badged" : "panel-field-edit"}>
        {!field.editable ? (
          <span className="panel-mono">{field.secret ? (field.set ? String(field.value) : "не задано") : String(field.value ?? "—")}</span>
        ) : field.type === "boolean" ? (
          <button
            type="button"
            className={boolValue ? "panel-toggle on" : "panel-toggle"}
            aria-pressed={boolValue}
            disabled={busy}
            onClick={() => void save(!boolValue)}
          />
        ) : field.secret ? (
          <>
            <span className={field.set ? "panel-badge ok" : "panel-badge bad"}>{field.set ? `задан: ${field.value}` : "не задан"}</span>
            <input type="password" autoComplete="off" value={text} placeholder="новое значение" onChange={(e) => setText(e.target.value)} />
            <button type="button" className="panel-btn primary" disabled={busy || !text.trim()} onClick={() => void save(text)}>
              Сохранить
            </button>
          </>
        ) : envOnly ? (
          <>
            <span className={field.set ? "panel-badge env ok" : "panel-badge env"} title={`${String(field.raw)} → ${String(field.value ?? "")}`}>
              {field.env.join(", ")}: {field.set ? String(field.value) : "не задано"}
            </span>
            <input type="text" value={envText} placeholder="своё значение вместо .env" onChange={(e) => setEnvText(e.target.value)} />
            <button type="button" className="panel-btn" disabled={busy || !envText.trim()} onClick={() => void save(envText.trim())}>
              Сохранить
            </button>
          </>
        ) : (
          <>
            {initial.length > 60 ? (
              <textarea rows={Math.min(6, Math.ceil(initial.length / 70) + 1)} value={text} onChange={(e) => setText(e.target.value)} />
            ) : (
              <input type="text" value={text} onChange={(e) => setText(e.target.value)} />
            )}
            <button type="button" className="panel-btn" disabled={busy || text === initial} onClick={() => void save(text)}>
              Сохранить
            </button>
            {fromEnv && field.value !== field.raw && <span className="panel-field-note">сейчас: {String(field.value ?? "")}</span>}
          </>
        )}
        {note && <span className={note.err ? "panel-field-note err" : "panel-field-note"}>{note.text}</span>}
      </div>
    </div>
  );
}
