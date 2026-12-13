"use client";

import { useCallback, useEffect, useState } from "react";

export interface FieldView {
  path: string[];
  key: string;
  raw: string | number | boolean | null;
  value: string | number | boolean | null;
  type: "string" | "number" | "boolean" | "null" | "list";
  secret: boolean;
  set: boolean;
  env: string[];
  editable: boolean;
  comment?: string;
}

async function call<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, { cache: "no-store", ...init });
  const body = await res.json().catch(() => null);
  if (!res.ok) throw new Error(body?.error?.message ?? `HTTP ${res.status}`);
  return body.data as T;
}

/** A panel section's data, loaded from /api/admin/panel/<section>, with reload. */
export function usePanel<T>(section: string, refreshMs = 0) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const reload = useCallback(async () => {
    try {
      setData(await call<T>(`/api/admin/panel/${section}`));
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    }
  }, [section]);
  useEffect(() => {
    const initial = setTimeout(() => void reload(), 0);
    const timer = refreshMs ? setInterval(() => void reload(), refreshMs) : null;
    return () => {
      clearTimeout(initial);
      if (timer) clearInterval(timer);
    };
  }, [reload, refreshMs]);
  return { data, error, reload };
}

/** Change one value in kino.yml. */
export function saveConfig(path: string[], value: unknown) {
  return call<{ before: string; after: string }>("/api/admin/panel/config", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path, value }),
  });
}

export function number(value: unknown) {
  return Number(value ?? 0).toLocaleString("ru-RU");
}

export function dateTime(value: unknown) {
  if (!value) return "—";
  const date = new Date(String(value));
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleString("ru-RU", { dateStyle: "short", timeStyle: "short" });
}

export function bytes(value: number) {
  const units = ["Б", "КБ", "МБ", "ГБ", "ТБ"];
  let v = value;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v.toLocaleString("ru-RU", { maximumFractionDigits: 1 })} ${units[i]}`;
}
