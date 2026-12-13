import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { loadDocument, PanelConfigError, sectionFields, setValue } from "../lib/panel/config-file";

const SAMPLE = `version: 1
# the panel must keep this comment
timezone: Europe/Istanbul
providers:
  tmdb:
    enabled: true
    api_key: "\${TMDB_TEST_KEY}"
    links_rps: 10
  alloha:
    token: "\${ALLOHA_TEST_TOKEN:-}"
database:
  password: "\${DB_PASSWORD}"
workers:
  daily-updater:
    # only on the source
    enabled: false
    schedule: "00:00"
`;

let file: string;
const savedEnv = { ...process.env };

beforeEach(() => {
  file = join(mkdtempSync(join(tmpdir(), "panel-")), "kino.yml");
  writeFileSync(file, SAMPLE);
  process.env.KINO_CONFIG_FILE = file;
  process.env.TMDB_TEST_KEY = "0123456789abcdef0123456789abcdef";
});

afterEach(() => {
  process.env = { ...savedEnv };
});

describe("panel kino.yml editing", () => {
  it("shows secrets masked and resolved from the environment", () => {
    const { doc } = loadDocument();
    const fields = sectionFields(doc, ["providers", "tmdb"]);
    const key = fields.find((f) => f.key === "providers.tmdb.api_key")!;
    expect(key.secret).toBe(true);
    expect(key.set).toBe(true);
    expect(key.env).toEqual(["TMDB_TEST_KEY"]);
    expect(String(key.value)).toBe("0123…cdef");
    expect(JSON.stringify(fields)).not.toContain("0123456789abcdef0123456789abcdef");
    const token = sectionFields(doc, ["providers", "alloha"])[0];
    expect(token.set).toBe(false);
  });

  it("keeps comments and types when changing values", () => {
    setValue(["workers", "daily-updater", "enabled"], true);
    setValue(["providers", "tmdb", "links_rps"], "15");
    const text = readFileSync(file, "utf8");
    expect(text).toContain("# the panel must keep this comment");
    expect(text).toContain("# only on the source");
    expect(text).toMatch(/enabled: true\n\s+schedule: "00:00"/);
    expect(text).toContain("links_rps: 15");
  });

  it("writes a secret and reports it masked", () => {
    const change = setValue(["providers", "alloha", "token"], "secret-token-value-123");
    expect(change.after).toBe("secr…-123");
    expect(readFileSync(file, "utf8")).toContain("secret-token-value-123");
  });

  it("refuses database settings and bad values", () => {
    expect(() => setValue(["database", "password"], "x")).toThrow(PanelConfigError);
    expect(() => setValue(["providers", "tmdb", "links_rps"], "many")).toThrow(PanelConfigError);
    expect(() => setValue(["providers", "tmdb", "enabled"], "maybe")).toThrow(PanelConfigError);
  });

  it("adds a worker block that is not in the file yet", () => {
    setValue(["workers", "introdb-worker", "enabled"], true);
    const { doc } = loadDocument();
    expect(doc.getIn(["workers", "introdb-worker", "enabled"])).toBe(true);
  });
});

describe("panel placeholders", () => {
  it("does not count an example placeholder as a set key", () => {
    process.env.ALLOHA_TEST_TOKEN = "replace-with-apbugall-token";
    const { doc } = loadDocument();
    expect(sectionFields(doc, ["providers", "alloha"])[0].set).toBe(false);
  });
});

describe("panel writes", () => {
  it("leaves the rest of the file byte for byte, long lines included", () => {
    const long = `sources:\n  legacy_sync:\n    tables: "${"titles,seasons,episodes,cast_crew,movie_cast,skip_timestamps,".repeat(3)}x"\n`;
    writeFileSync(file, SAMPLE + long);
    const before = readFileSync(file, "utf8");
    setValue(["providers", "tmdb", "links_rps"], 10);
    expect(readFileSync(file, "utf8")).toBe(before);
  });
});
