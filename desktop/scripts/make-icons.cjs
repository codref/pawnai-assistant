// Tray / app icons as PNGs (no image dependency): a chamfered ring per assistant
// state, with a red dot variant while recording. Run: npm run icons.
const fs = require("node:fs");
const path = require("node:path");
const zlib = require("node:zlib");

const STATES = {
  idle: [0x1a, 0x6a, 0x78],
  stir: [0xff, 0xb0, 0x20],
  awake: [0x3d, 0xe7, 0xff],
  think: [0xc7, 0x7d, 0xff],
  speak: [0x7d, 0xff, 0xb0],
  fault: [0xff, 0x3d, 0x6e],
  paused: [0x6a, 0x8a, 0x94],
  offline: [0x3a, 0x4a, 0x52],
};
const REC = [0xff, 0x2d, 0x55];

function crc32(buf) {
  let c = ~0;
  for (const b of buf) {
    c ^= b;
    for (let k = 0; k < 8; k++) c = (c >>> 1) ^ (0xedb88320 & -(c & 1));
  }
  return ~c >>> 0;
}

function chunk(type, data) {
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length);
  const td = Buffer.concat([Buffer.from(type), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(td));
  return Buffer.concat([len, td, crc]);
}

function png(size, pixel) {
  const raw = Buffer.alloc(size * (size * 4 + 1));
  for (let y = 0; y < size; y++) {
    raw[y * (size * 4 + 1)] = 0;
    for (let x = 0; x < size; x++) {
      const [r, g, b, a] = pixel(x + 0.5, y + 0.5, size);
      const o = y * (size * 4 + 1) + 1 + x * 4;
      raw[o] = r;
      raw[o + 1] = g;
      raw[o + 2] = b;
      raw[o + 3] = a;
    }
  }
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(size, 0);
  ihdr.writeUInt32BE(size, 4);
  ihdr[8] = 8;
  ihdr[9] = 6;
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", ihdr),
    chunk("IDAT", zlib.deflateSync(raw)),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

const clamp = (v) => Math.max(0, Math.min(1, v));

function icon(color, rec, bg) {
  return (x, y, s) => {
    const c = s / 2;
    const d = Math.hypot(x - c, y - c) / s; // 0 at centre, 0.5 at edge
    const ring = clamp(1 - Math.abs(d - 0.36) / 0.06); // outer ring
    const core = clamp((0.17 - d) / 0.03); // filled core
    let a = Math.max(ring, core * 0.85);
    let [r, g, b] = color;
    if (rec) {
      const dr = Math.hypot(x - s * 0.78, y - s * 0.22) / s;
      const dot = clamp((0.16 - dr) / 0.03);
      if (dot > 0) {
        [r, g, b] = REC;
        a = Math.max(a, dot);
      }
    }
    if (bg) {
      // app icon: chamfered dark plate behind the mark
      const cx = Math.min(x, s - x, y, s - y);
      const plate = x + y > s * 0.12 && s - x + (s - y) > s * 0.12 && cx > s * 0.02 ? 1 : 0;
      if (a < 1 && plate) {
        const k = a;
        r = Math.round(r * k + 0x05 * (1 - k));
        g = Math.round(g * k + 0x08 * (1 - k));
        b = Math.round(b * k + 0x0c * (1 - k));
        a = 1;
      }
    }
    return [r, g, b, Math.round(a * 255)];
  };
}

const out = path.join(__dirname, "..", "assets");
fs.mkdirSync(out, { recursive: true });
for (const [name, color] of Object.entries(STATES)) {
  for (const rec of [false, true]) {
    const file = `tray-${name}${rec ? "-rec" : ""}.png`;
    fs.writeFileSync(path.join(out, file), png(32, icon(color, rec, false)));
  }
}
for (const size of [64, 256, 512]) {
  fs.writeFileSync(path.join(out, `icon-${size}.png`), png(size, icon(STATES.awake, false, true)));
}
console.log(`icons written to ${out}`);
