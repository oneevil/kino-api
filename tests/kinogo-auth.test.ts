import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

const db = vi.hoisted(() => ({ query: vi.fn() }));
vi.mock("@/lib/db", () => ({ query: db.query, withClient: vi.fn() }));

import { clearKinogoKeyCache, kinogoServer } from "../lib/kinogo/auth";

function request(token?: string) {
  return new NextRequest("http://localhost/api/v1/kinogo/rpc/rel_counts", {
    method: "POST",
    headers: token ? { authorization: `Bearer ${token}` } : {},
  });
}

describe("kinogoServer", () => {
  beforeEach(() => {
    db.query.mockReset();
    clearKinogoKeyCache();
    delete process.env.API_KEYS;
  });

  it("asks only for keys marked as a KinoGo server's", async () => {
    db.query.mockResolvedValueOnce({ rows: [{ id: 7 }] });
    expect(await kinogoServer(request("kino_live_server_key_0001"))).toBe(7);
    expect(String(db.query.mock.calls[0][0])).toContain("k.kind = 'kinogo'");
  });

  it("refuses a person's key (no kinogo row) and no key at all", async () => {
    db.query.mockResolvedValueOnce({ rows: [] });
    expect(await kinogoServer(request("kino_live_person_key_0002"))).toBeNull();
    expect(await kinogoServer(request())).toBeNull();
    expect(await kinogoServer(request("not_a_kino_key"))).toBeNull();
  });

  it("forgets a cached key when the cache is cleared (a key was revoked)", async () => {
    db.query.mockResolvedValueOnce({ rows: [{ id: 9 }] }).mockResolvedValueOnce({ rows: [] });
    expect(await kinogoServer(request("kino_live_server_key_0003"))).toBe(9);
    expect(await kinogoServer(request("kino_live_server_key_0003"))).toBe(9); // cached
    clearKinogoKeyCache();
    expect(await kinogoServer(request("kino_live_server_key_0003"))).toBeNull();
    expect(db.query).toHaveBeenCalledTimes(2);
  });

  it("lets the master key in as server 0", async () => {
    process.env.API_KEYS = "a-long-master-key-for-tests-123";
    expect(await kinogoServer(request("a-long-master-key-for-tests-123"))).toBe(0);
    expect(db.query).not.toHaveBeenCalled();
  });
});
