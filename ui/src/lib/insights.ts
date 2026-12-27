// Live insights (commands/builtin/insights): the window's data and its recap as text.
export type CardKind = "question" | "affirmation" | "commitment";

export interface InsightCard {
  id: string;
  kind: CardKind;
  text: string;
  why: string;
  quote: string;
  at_s: number;
  pinned: boolean;
}

export interface InsightsData {
  state: "starting" | "listening" | "offline" | "paused" | "finishing" | "recap";
  topics: string[];
  cards: InsightCard[];
  summary: string;
  error: string;
}

export const KINDS: { kind: CardKind; label: string; plural: string }[] = [
  { kind: "question", label: "ASK", plural: "Questions" },
  { kind: "commitment", label: "COMMITMENT", plural: "Commitments" },
  { kind: "affirmation", label: "AGREED", plural: "Agreed" },
];

export const kindLabel = (kind: CardKind) => KINDS.find((k) => k.kind === kind)?.label ?? kind.toUpperCase();

/** Cards by kind, empty kinds left out. */
export function byKind(cards: InsightCard[]) {
  return KINDS.map((k) => ({ ...k, cards: cards.filter((c) => c.kind === k.kind) })).filter((g) => g.cards.length);
}

/** The recap as Markdown, for the clipboard. */
export function recapText(d: InsightsData): string {
  const parts: string[] = [];
  if (d.summary) parts.push(d.summary);
  if (d.topics.length) parts.push(`**Topics:** ${d.topics.join(", ")}`);
  for (const g of byKind(d.cards)) parts.push(`**${g.plural}**\n${g.cards.map((c) => `- ${c.text}`).join("\n")}`);
  return parts.join("\n\n");
}
