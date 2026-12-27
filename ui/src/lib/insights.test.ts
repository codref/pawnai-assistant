import { describe, expect, it } from "vitest";
import { byKind, recapText, type InsightCard, type InsightsData } from "./insights";

const card = (kind: InsightCard["kind"], text: string): InsightCard => ({ id: text, kind, text, why: "", quote: "", at_s: 0, pinned: false });

describe("insights recap", () => {
  const d: InsightsData = {
    state: "recap",
    topics: ["budget", "release"],
    cards: [card("affirmation", "Launch is Friday."), card("question", "Who pays?"), card("question", "When?")],
    summary: "Short call.",
    error: "",
  };

  it("groups cards by kind, questions first, and skips empty kinds", () => {
    expect(byKind(d.cards).map((g) => [g.plural, g.cards.length])).toEqual([["Questions", 2], ["Agreed", 1]]);
  });

  it("copies as Markdown", () => {
    expect(recapText(d)).toBe(
      "Short call.\n\n**Topics:** budget, release\n\n**Questions**\n- Who pays?\n- When?\n\n**Agreed**\n- Launch is Friday.",
    );
  });
});
