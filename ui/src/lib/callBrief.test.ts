import { describe, expect, it } from "vitest";
import { personName, untilStart } from "./callBrief";

describe("call briefing", () => {
  it.each([
    [600, "in 10 min"], [90, "in 2 min"], [40, "in 40 s"], [0, "now"], [-59, "now"], [-61, "started 1 min ago"], [-600, "started 10 min ago"],
  ])("%i s before the start reads %s", (s, text) => {
    expect(untilStart(s * 1000, 0)).toBe(text);
  });

  it("drops addresses from names", () => {
    expect(personName("Ada Lovelace <ada@example.com>")).toBe("Ada Lovelace");
    expect(personName("bob@example.com")).toBe("bob@example.com");
  });
});
