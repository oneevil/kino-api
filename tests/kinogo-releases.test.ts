import { describe, expect, it } from "vitest";
import { videoOnly } from "../lib/kinogo/releases";

describe("videoOnly", () => {
  it("drops audio books of no section, keeps films and sectioned releases", () => {
    const rows = [
      { tracker: "rutor", ref: "1", title: "Хью Хауи - Укрытие 3. Пыль (2024) МР3" },
      { tracker: "rutor", ref: "2", title: "Book (2020) MP3", cat: "" },
      { tracker: "rutor", ref: "3", title: "Тени исчезают в полдень (1971) DVDRip" },
      { tracker: "rutracker", ref: "4", title: "Film (1999) DVDRip, MP3", cat: [2000] },
      { tracker: "rutor", ref: "5", title: "Mp3шка (2020) WEB-DL" },
      { tracker: "selezen", ref: "6", title: "Euro Truck Simulator 2 [v 1.61.1.1s + DLCs] (2012) PC | RePack от селезень", cat: "film-sd" },
      { tracker: "rutor", ref: "7", title: "Helic: Action Shooter (2013) PC | Лицензия" },
      { tracker: "rutor", ref: "8", title: "Бюро магических услуг / The Portable Door (2023) BDRip 1080p" },
    ];
    expect((videoOnly(rows) as { ref: string }[]).map((r) => r.ref)).toEqual(["3", "4", "5", "8"]);
  });
  it("passes non-arrays through for the SQL to refuse", () => {
    expect(videoOnly({})).toEqual({});
  });
});
