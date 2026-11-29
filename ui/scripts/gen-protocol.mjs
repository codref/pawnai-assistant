// contracts/hud-protocol.schema.json (from `pawn-assistant protocol-schema`) → src/api/protocol.gen.ts
import { readFile, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { compile } from "json-schema-to-typescript";

const schemaPath = fileURLToPath(new URL("../../contracts/hud-protocol.schema.json", import.meta.url));
const outPath = fileURLToPath(new URL("../src/api/protocol.gen.ts", import.meta.url));

const schema = JSON.parse(await readFile(schemaPath, "utf8"));
// Pydantic titles every property; json2ts would turn each into a named alias type.
function stripPropertyTitles(node) {
  if (!node || typeof node !== "object") return;
  if (node.properties) for (const prop of Object.values(node.properties)) deepStrip(prop);
  for (const def of Object.values(node.$defs || {})) stripPropertyTitles(def);
}
function deepStrip(node) {
  if (!node || typeof node !== "object") return;
  delete node.title;
  for (const key of ["anyOf", "oneOf", "allOf"]) (node[key] || []).forEach(deepStrip);
  if (node.items) deepStrip(node.items);
  if (node.additionalProperties && typeof node.additionalProperties === "object") deepStrip(node.additionalProperties);
  if (node.properties) for (const prop of Object.values(node.properties)) deepStrip(prop);
}
stripPropertyTitles(schema);
const ts = await compile({ ...schema, type: "object", additionalProperties: false }, "PawnHudProtocol", {
  bannerComment:
    "/* Generated from contracts/hud-protocol.schema.json by `npm run gen:types`. Do not edit. */",
  unreachableDefinitions: true,
  additionalProperties: false,
  format: true,
  style: { semi: true, singleQuote: false, printWidth: 100 },
});
await writeFile(outPath, ts);
console.log(`wrote ${outPath}`);
