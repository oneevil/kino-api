import { describe, expect, it, vi } from "vitest";

vi.mock("@/lib/db", () => ({ withClient: vi.fn(), query: vi.fn() }));

import { NEVER_SYNCED_TABLES, configuredTables } from "../lib/database-sync";

describe("/api/v1/sync tables", () => {
  it("never syncs accounts, sessions or keys, whatever SYNC_TABLES says", () => {
    const tables = configuredTables("titles, users,user_api_keys ,user_sessions,seasons,api_migrations");
    expect([...tables].sort()).toEqual(["seasons", "titles"]);
    for (const name of ["users", "user_api_keys", "user_sessions", "telegram_login_challenges"]) {
      expect(NEVER_SYNCED_TABLES.has(name)).toBe(true);
    }
  });

  it("never syncs trackers' sessions, journals or the raw tracks queue", () => {
    const tables = configuredTables("titles,kg_kv,kg_panel_audit,kg_events,probe_inbox,kg.seed_log");
    expect([...tables]).toEqual(["titles"]);
  });

  it("refuses an empty list instead of syncing every table", () => {
    expect(() => configuredTables("")).toThrow(/SYNC_TABLES is empty/);
    expect(() => configuredTables(" , ")).toThrow(/SYNC_TABLES is empty/);
    expect(() => configuredTables("users,user_sessions")).toThrow(/SYNC_TABLES is empty/);
  });
});
