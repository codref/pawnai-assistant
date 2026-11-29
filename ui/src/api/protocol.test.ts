// The checked-in protocol.gen.ts must match contracts/hud-protocol.schema.json.
// @vitest-environment node
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { expect, it } from "vitest";

it("protocol.gen.ts is up to date (npm run gen:types)", () => {
  const gen = resolve(process.cwd(), "src/api/protocol.gen.ts");
  const before = readFileSync(gen, "utf8");
  execFileSync("node", [resolve(process.cwd(), "scripts/gen-protocol.mjs")]);
  expect(readFileSync(gen, "utf8")).toBe(before);
});
