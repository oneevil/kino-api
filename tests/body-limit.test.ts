import { describe, expect, it } from "vitest";
import { readCapped } from "../lib/body-limit";

function stream(parts: string[]): ReadableStream<Uint8Array> {
  const enc = new TextEncoder();
  return new ReadableStream({
    start(controller) {
      for (const part of parts) controller.enqueue(enc.encode(part));
      controller.close();
    },
  });
}

describe("readCapped", () => {
  it("reads a body within the cap", async () => {
    const out = await readCapped(stream(["ab", "cd"]), 4);
    expect(new TextDecoder().decode(out!)).toBe("abcd");
  });
  it("stops past the cap, Content-Length or not", async () => {
    expect(await readCapped(stream(["abc", "de"]), 4)).toBeNull();
  });
  it("an absent body is empty", async () => {
    expect((await readCapped(null, 4))!.byteLength).toBe(0);
  });
});
