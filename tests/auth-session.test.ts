import { afterEach, describe, expect, it } from "vitest";
import { generateApiKey, hashToken, isAdminUser, sessionCookie } from "../lib/auth";

const originalSecure = process.env.COOKIE_SECURE;
afterEach(() => {
  if (originalSecure === undefined) delete process.env.COOKIE_SECURE;
  else process.env.COOKIE_SECURE = originalSecure;
});

describe("Telegram account session", () => {
  it("persists for 30 days in a protected cookie", () => {
    process.env.COOKIE_SECURE = "true";
    expect(sessionCookie("session-token")).toMatchObject({
      name: "kino_session",
      value: "session-token",
      httpOnly: true,
      secure: true,
      sameSite: "lax",
      path: "/",
      maxAge: 30 * 24 * 60 * 60,
    });
  });

  it("stores only a deterministic token hash", () => {
    expect(hashToken("123456")).toBe("8d969eef6ecad3c29a3a629280e686cf0c3f" +
      "5d5a86aff3ca12020c923adc6c92");
  });

  it("generates a 256-bit API key with the documented prefix", () => {
    const key = generateApiKey();
    expect(key).toMatch(/^kino_live_[A-Za-z0-9_-]{43}$/);
    expect(generateApiKey()).not.toBe(key);
  });

  it("identifies admin users correctly", () => {
    expect(isAdminUser(null)).toBe(false);
    expect(isAdminUser({ id: 518, username: "@regular", telegram_id: "12345678", telegram_username: "regular" })).toBe(false);
    expect(isAdminUser({ id: 2, username: "user2", telegram_id: "2", telegram_username: "user2" })).toBe(false);
    expect(isAdminUser({ id: 999, username: "@custom_admin", telegram_id: "99999", telegram_username: "custom" })).toBe(false);
  });

  it("identifies admin users correctly with env overrides", () => {
    process.env.ADMIN_TELEGRAM_IDS = "111, 222";
    process.env.ADMIN_USERNAMES = "special_admin, other_boss";
    expect(isAdminUser({ telegram_id: "111" })).toBe(true);
    expect(isAdminUser({ telegram_id: "222" })).toBe(true);
    expect(isAdminUser({ telegram_id: "333", telegram_username: "stranger" })).toBe(false);
    // names never make an admin: a display name or a released @username can be anyone's
    expect(isAdminUser({ telegram_username: "@special_admin" })).toBe(false);
    expect(isAdminUser({ telegram_id: "444", username: "special_admin" })).toBe(false);
    expect(isAdminUser({ telegram_id: "555", username: "OTHER_BOSS", telegram_username: null })).toBe(false);
    delete process.env.ADMIN_TELEGRAM_IDS;
    delete process.env.ADMIN_USERNAMES;
  });

});

