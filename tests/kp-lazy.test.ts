import { afterEach, describe, expect, it } from "vitest";
import { kpLazyAllowedForIp, kpLazyDailyLimit, resetKpLazyForTests } from "../lib/kp-lazy";

describe("on-demand Kinopoisk person limits", () => {
  afterEach(() => {
    resetKpLazyForTests();
    delete process.env.KP_LAZY_PER_IP_DAILY_LIMIT;
    delete process.env.KP_LAZY_DAILY_LIMIT;
  });

  it("caps one address per day and starts again the next day", () => {
    process.env.KP_LAZY_PER_IP_DAILY_LIMIT = "3";
    const day = new Date("2026-12-17T10:00:00Z");
    expect([1, 2, 3, 4].map(() => kpLazyAllowedForIp("203.0.113.5", day))).toEqual([true, true, true, false]);
    expect(kpLazyAllowedForIp("203.0.113.6", day)).toBe(true);
    expect(kpLazyAllowedForIp("203.0.113.5", new Date("2026-12-18T00:00:01Z"))).toBe(true);
  });

  it("has a default daily share", () => {
    expect(kpLazyDailyLimit()).toBe(3000);
    process.env.KP_LAZY_DAILY_LIMIT = "50";
    expect(kpLazyDailyLimit()).toBe(50);
  });
});
