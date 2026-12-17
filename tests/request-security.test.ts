import { afterEach, describe, expect, it } from "vitest";
import { isAllowedMutationOrigin } from "../lib/request-security";
import { extractClientIp } from "../lib/rate-limit";

const originalPublicUrl = process.env.PUBLIC_BASE_URL;
afterEach(() => {
  if (originalPublicUrl === undefined) delete process.env.PUBLIC_BASE_URL;
  else process.env.PUBLIC_BASE_URL = originalPublicUrl;
});

function request(origin: string, options: { url?: string; host?: string; site?: string } = {}) {
  return {
    nextUrl: new URL(options.url ?? "http://kino_api:3000/api/auth/api-key"),
    headers: new Headers({
      origin,
      host: options.host ?? "192.168.31.218:3000",
      "sec-fetch-site": options.site ?? "same-origin",
    }),
  };
}

describe("mutation origin validation", () => {
  it("accepts the configured public origin when Docker sees an internal URL", () => {
    process.env.PUBLIC_BASE_URL = "http://192.168.31.218:3000";
    expect(isAllowedMutationOrigin(request("http://192.168.31.218:3000"))).toBe(true);
  });

  it("accepts the effective Host origin", () => {
    delete process.env.PUBLIC_BASE_URL;
    expect(isAllowedMutationOrigin(request("http://192.168.31.218:3000"))).toBe(true);
  });

  it("rejects a foreign and explicitly cross-site origin", () => {
    process.env.PUBLIC_BASE_URL = "http://192.168.31.218:3000";
    expect(isAllowedMutationOrigin(request("https://evil.example", { site: "cross-site" }))).toBe(false);
    expect(isAllowedMutationOrigin(request("https://evil.example", { site: "same-site" }))).toBe(false);
  });
});

describe("extractClientIp behind reverse proxies", () => {
  it("prioritizes x-real-ip", () => {
    const headers = new Headers({
      "x-real-ip": "203.0.113.195",
      "x-forwarded-for": "10.0.0.2, 10.0.0.3",
    });
    expect(extractClientIp(headers)).toBe("203.0.113.195");
  });

  it("falls back to x-forwarded-for", () => {
    const headers = new Headers({ "x-forwarded-for": "198.51.100.7, 10.0.0.1" });
    expect(extractClientIp(headers)).toBe("198.51.100.7");
  });

  it("supports IPv6 addresses", () => {
    const headers = new Headers({ "x-real-ip": "2a06:98c0:3600::103" });
    expect(extractClientIp(headers)).toBe("2a06:98c0:3600::103");
  });

  it("falls back to 127.0.0.1 when no valid IP header is found", () => {
    const headers = new Headers({ "x-real-ip": "invalid-ip-string" });
    expect(extractClientIp(headers)).toBe("127.0.0.1");
  });
});

describe("isMasterApiKey authorization", () => {
  const originalApiKeys = process.env.API_KEYS;
  const originalDisable = process.env.DISABLE_API_AUTH;

  afterEach(() => {
    if (originalApiKeys === undefined) delete process.env.API_KEYS;
    else process.env.API_KEYS = originalApiKeys;
    if (originalDisable === undefined) delete process.env.DISABLE_API_AUTH;
    else process.env.DISABLE_API_AUTH = originalDisable;
  });

  it("identifies configured master API keys from Bearer and X-API-Key", async () => {
    const { isMasterApiKey } = await import("../lib/http");
    process.env.API_KEYS = "master-secret-1, master-secret-2";

    const reqWithBearer = {
      headers: new Headers({ authorization: "Bearer master-secret-1" }),
    } as any;
    expect(isMasterApiKey(reqWithBearer)).toBe(true);

    const reqWithHeader = {
      headers: new Headers({ "x-api-key": "master-secret-2" }),
    } as any;
    expect(isMasterApiKey(reqWithHeader)).toBe(true);

    const reqWithInvalid = {
      headers: new Headers({ "x-api-key": "wrong-secret" }),
    } as any;
    expect(isMasterApiKey(reqWithInvalid)).toBe(false);

    // neither a prefix nor a longer string of a master key passes
    for (const near of ["master-secret", "master-secret-1x", "aster-secret-1"]) {
      expect(isMasterApiKey({ headers: new Headers({ "x-api-key": near }) } as any)).toBe(false);
    }

    const reqWithoutAuth = {
      headers: new Headers(),
    } as any;
    expect(isMasterApiKey(reqWithoutAuth)).toBe(false);
  });

  it("rejects the example placeholder as a master key", async () => {
    const { isMasterApiKey } = await import("../lib/http");
    process.env.API_KEYS = "replace-with-a-long-random-key";
    const req = {
      headers: new Headers({ "x-api-key": "replace-with-a-long-random-key" }),
    } as any;
    expect(isMasterApiKey(req)).toBe(false);
  });
});

describe("escapeLike", () => {
  it("makes % _ and \\ plain characters of a LIKE prefix", async () => {
    const { escapeLike } = await import("../lib/title-search");
    expect(escapeLike("%а%")).toBe("\\%а\\%");
    expect(escapeLike("a_b\\c")).toBe("a\\_b\\\\c");
    expect(escapeLike("Иван")).toBe("Иван");
  });
});
