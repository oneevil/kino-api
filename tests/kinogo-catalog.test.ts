import { describe, expect, it } from "vitest";
import { GET } from "../app/openapi.json/route";
import { categories, endpoints } from "../lib/api-catalog";

describe("KinoGo methods in the docs", () => {
  it("lists them under their own category and publishes them in OpenAPI", async () => {
    expect(categories).toContain("KinoGo");
    expect(endpoints.filter((e) => e.category === "KinoGo").length).toBe(9);
    const document = await GET().json();
    expect(document.paths["/api/v1/kinogo/rpc/submit_releases"].post.requestBody).toBeDefined();
    expect(document.paths["/api/v1/kinogo/tmdb/{path}"].get).toBeDefined();
  });
});
