import { readFileSync, writeFileSync } from "node:fs";
import { isMap, isScalar, isSeq, parseDocument, type Document } from "yaml";
import { findKinoConfigPath } from "../kino-config";

/**
 * The admin panel's view of config/kino.yml: read it as a YAML document (comments and order kept), show its values
 * with secrets masked, change one value at a time and write the file back. The app and the workers already reread
 * the file every 10-15 seconds, so a change made here applies without restarting anything (except the few settings
 * docs/operations.md lists as read once at start).
 *
 * The file must be writable by the app: config/ mounted read-write and kino.yml group-writable for WORKER_GID.
 */

export type Scalar = string | number | boolean | null;
export type Path = (string | number)[];

const ENV_PATTERN = /\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}/g;
const SECRET_PATTERN = /(password|token|secret|api_key|api_keys|apikey|client_id|keys|cookie)$/i;

// sections the panel may change; database.* and the like stay file-only (a wrong value there takes the app down)
const EDITABLE_ROOTS = new Set(["timezone", "app", "telegram", "providers", "sources", "maintenance", "public_dump", "workers", "trackers"]);
const READ_ONLY = [/^app\.api\.keys$/, /^sources\.catalog_sync\.export_dir$/, /^public_dump\.dir$/];

export class PanelConfigError extends Error {}

export function configPath(): string {
  const path = findKinoConfigPath();
  if (!path) throw new PanelConfigError("config/kino.yml не найден");
  return path;
}

export function loadDocument(): { path: string; doc: Document } {
  const path = configPath();
  const doc = parseDocument(readFileSync(/*turbopackIgnore: true*/ path, "utf8"));
  if (doc.errors.length) throw new PanelConfigError(`kino.yml не читается: ${doc.errors[0].message}`);
  return { path, doc };
}

export function isSecretPath(path: Path): boolean {
  return SECRET_PATTERN.test(String(path[path.length - 1] ?? ""));
}

export function isEditablePath(path: Path): boolean {
  if (!path.length || !EDITABLE_ROOTS.has(String(path[0]))) return false;
  const dotted = path.join(".");
  return !READ_ONLY.some((re) => re.test(dotted));
}

/** A value as the app sees it: ${VAR} and ${VAR:-default} filled from the environment. */
export function resolveValue(raw: Scalar): Scalar {
  if (typeof raw !== "string") return raw;
  return raw.replace(ENV_PATTERN, (_m, name: string, fallback: string | undefined) => {
    const value = process.env[name];
    if (value !== undefined && value !== "") return value;
    return fallback ?? "";
  });
}

export function envRefs(raw: Scalar): string[] {
  if (typeof raw !== "string") return [];
  return [...raw.matchAll(ENV_PATTERN)].map((m) => m[1]);
}

/** A value that counts as set: not empty and not an example placeholder (as scripts/kino_config.py _real_value). */
export function isRealValue(value: Scalar): boolean {
  const text = value === null ? "" : String(value).trim();
  if (!text) return false;
  const lowered = text.toLowerCase();
  return !(lowered.includes("replace-with") || lowered.includes("change-me") || lowered.startsWith("your_"));
}

export function mask(value: Scalar): string {
  const text = value === null ? "" : String(value);
  if (!text) return "";
  if (text.length <= 8) return "•".repeat(text.length);
  return `${text.slice(0, 4)}…${text.slice(-4)}`;
}

export interface FieldView {
  path: Path;
  key: string;
  /** what the file holds (a secret masked unless it is only a ${VAR} reference) */
  raw: string | number | boolean | null;
  /** the value in effect, masked when secret */
  value: string | number | boolean | null;
  type: "string" | "number" | "boolean" | "null" | "list";
  secret: boolean;
  set: boolean;
  /** the file refers to the environment (.env) for it */
  env: string[];
  editable: boolean;
  comment?: string;
}

function scalarType(v: unknown): FieldView["type"] {
  if (v === null || v === undefined) return "null";
  if (typeof v === "number") return "number";
  if (typeof v === "boolean") return "boolean";
  return "string";
}

/** The scalar fields of a section (nested maps flattened), in the file's order. */
export function sectionFields(doc: Document, root: Path): FieldView[] {
  const out: FieldView[] = [];
  const node = root.length ? doc.getIn(root, true) : doc.contents;
  const walk = (n: unknown, path: Path) => {
    if (isMap(n)) {
      for (const item of n.items) {
        const key = isScalar(item.key) ? String(item.key.value) : String(item.key);
        walk(item.value, [...path, key]);
      }
      return;
    }
    const secret = isSecretPath(path);
    let raw: Scalar;
    let type: FieldView["type"];
    if (isSeq(n)) {
      raw = n.items.map((i) => (isScalar(i) ? String(i.value) : String(i))).join(",");
      type = "list";
    } else if (isScalar(n)) {
      raw = (n.value ?? null) as Scalar;
      type = scalarType(n.value);
    } else {
      raw = null;
      type = "null";
    }
    const env = envRefs(raw);
    const resolved = resolveValue(raw);
    const onlyRef = typeof raw === "string" && raw.replace(ENV_PATTERN, "") === "";
    const comment = isScalar(n) ? n.comment?.trim() : undefined;
    out.push({
      path,
      key: path.join("."),
      raw: secret && !onlyRef ? mask(raw) : raw,
      value: secret ? mask(resolved) : resolved,
      type,
      secret,
      set: isRealValue(resolved),
      env,
      editable: isEditablePath(path),
      comment: comment || undefined,
    });
  };
  walk(node, root);
  return out;
}

/** Parse what the panel sent into the field's type: "15" for a number field is 15, "true" for a boolean true. */
export function coerce(input: unknown, like: FieldView["type"] | undefined): Scalar | string[] {
  if (input === null) return null;
  if (typeof input === "boolean" || typeof input === "number") return input;
  const text = String(input).trim();
  if (like === "boolean") {
    if (/^(true|1|yes|on|да)$/i.test(text)) return true;
    if (/^(false|0|no|off|нет)$/i.test(text)) return false;
    throw new PanelConfigError("ожидается да/нет");
  }
  if (like === "number") {
    const n = Number(text.replace(",", "."));
    if (!Number.isFinite(n)) throw new PanelConfigError("ожидается число");
    return n;
  }
  if (like === "list") return text ? text.split(",").map((s) => s.trim()).filter(Boolean) : [];
  return text;
}

export interface ChangeResult {
  path: Path;
  before: string;
  after: string;
}

/** Set one value (creating the maps on the way) and write the file; returns what changed, secrets masked. */
export function setValue(path: Path, input: unknown): ChangeResult {
  if (!isEditablePath(path)) throw new PanelConfigError(`${path.join(".")}: не меняется из панели`);
  const { path: file, doc } = loadDocument();
  const current = doc.getIn(path, true);
  const like: FieldView["type"] | undefined = isSeq(current)
    ? "list"
    : isScalar(current)
      ? scalarType(current.value)
      : undefined;
  const value = coerce(input, like === "null" ? undefined : like);
  const secret = isSecretPath(path);
  const show = (v: unknown) => {
    const text = v === null || v === undefined ? "" : Array.isArray(v) ? v.join(",") : String(v);
    return secret ? mask(text) : text;
  };
  const before = show(isScalar(current) ? current.value : isSeq(current) ? current.toJSON() : undefined);
  if (isScalar(current) && !Array.isArray(value)) {
    current.value = value; // keeps the node's comment and quoting style
  } else {
    doc.setIn(path, value);
  }
  const text = doc.toString({ lineWidth: 0 }); // no folding of long lines: the rest of the file stays as it was
  const check = parseDocument(text);
  if (check.errors.length) throw new PanelConfigError(`после правки kino.yml не читается: ${check.errors[0].message}`);
  writeFileSync(/*turbopackIgnore: true*/ file, text, "utf8");
  return { path, before, after: show(value) };
}

/** The raw (file) value at a path, unmasked: for the server's own use only, never sent to a browser. */
export function rawValue(doc: Document, path: Path): Scalar {
  const n = doc.getIn(path, true);
  return isScalar(n) ? ((n.value ?? null) as Scalar) : null;
}
