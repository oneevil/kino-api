import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

const db = vi.hoisted(() => ({ query: vi.fn() }));
vi.mock("../lib/db", () => ({ query: db.query }));

import { checkIpRateLimit } from "../lib/rate-limit";

function request(token: string) {
  return new NextRequest("http://localhost/api/v1/titles/movie/1", {
    headers: { authorization: `Bearer ${token}`, "x-real-ip": "203.0.113.7" },
  });
}

describe("a key with rate_limit 0", () => {
  beforeEach(() => db.query.mockReset());

  it("is let through with no limit, neither counted nor banned", async () => {
    db.query.mockResolvedValueOnce({ rows: [{ rate_limit: 0 }] });
    const rate = await checkIpRateLimit(request("kino_live_unlimited_test_key"));
    expect(rate.allowed).toBe(true);
    expect(rate.banned).toBe(false);
    // only the key's lookup: no ip_rate_limits row written
    expect(db.query).toHaveBeenCalledTimes(1);
  });

  it("a key with a limit still goes through the per-IP bucket", async () => {
    db.query
      .mockResolvedValueOnce({ rows: [{ rate_limit: 5 }] })
      .mockResolvedValueOnce({
        rows: [{
          requests: 1, blocked_until: null, banned_until: null, ban_reason: null,
          total_requests: 1, blocked_requests: 0,
        }],
      })
      .mockResolvedValue({ rows: [] });
    const rate = await checkIpRateLimit(request("kino_live_limited_test_key"));
    expect(rate.allowed).toBe(true);
    expect(rate.limit).toBe(5);
    expect(db.query.mock.calls[1][0]).toContain("INSERT INTO ip_rate_limits");
  });
});
