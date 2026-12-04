// Regenerate the raster icon set from the committed vector marks.
//
//   node scripts/generate-icons.mjs
//
// The vectors are the source of truth:
//   public/favicon.svg              the rounded mark browsers use
//   src/assets/branding/icon-square.svg  the full-bleed mark for app icons
//
// Outputs (all committed, because the site serves them as static files):
//   public/favicon.ico              16/32/48 PNG entries
//   public/apple-touch-icon.png     180, full bleed (iOS masks it)
//   public/icon-192.png             192, full bleed (maskable-safe)
//   public/icon-512.png             512, full bleed (maskable-safe)
//
// `sharp` is available through the Astro toolchain; this is a maintenance
// script, not part of the build, so it is not wired into CI.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import sharp from "sharp";

const SITE_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const FAVICON = path.join(SITE_ROOT, "public/favicon.svg");
const SQUARE = path.join(SITE_ROOT, "src/assets/branding/icon-square.svg");

const TRANSPARENT = { r: 0, g: 0, b: 0, alpha: 0 };
const MAROON = { r: 0x86, g: 0x1f, b: 0x41, alpha: 1 };

async function raster(svgPath, size, background) {
  return sharp(fs.readFileSync(svgPath), { density: 384 })
    .resize(size, size, { fit: "contain", background })
    .png()
    .toBuffer();
}

/** Build an ICO from PNG buffers. Each entry is a PNG-compressed image. */
function ico(pngs) {
  const header = Buffer.alloc(6);
  header.writeUInt16LE(0, 0); // reserved
  header.writeUInt16LE(1, 2); // type: icon
  header.writeUInt16LE(pngs.length, 4);

  const entries = Buffer.alloc(16 * pngs.length);
  let offset = 6 + entries.length;
  pngs.forEach(({ size, data }, index) => {
    const at = index * 16;
    entries.writeUInt8(size === 256 ? 0 : size, at);
    entries.writeUInt8(size === 256 ? 0 : size, at + 1);
    entries.writeUInt8(0, at + 2); // palette
    entries.writeUInt8(0, at + 3); // reserved
    entries.writeUInt16LE(1, at + 4); // planes
    entries.writeUInt16LE(32, at + 6); // bits per pixel
    entries.writeUInt32LE(data.length, at + 8);
    entries.writeUInt32LE(offset, at + 12);
    offset += data.length;
  });

  return Buffer.concat([header, entries, ...pngs.map((png) => png.data)]);
}

const faviconPngs = [];
for (const size of [16, 32, 48]) {
  faviconPngs.push({ size, data: await raster(FAVICON, size, TRANSPARENT) });
}
fs.writeFileSync(path.join(SITE_ROOT, "public/favicon.ico"), ico(faviconPngs));

for (const [file, size] of [
  ["public/apple-touch-icon.png", 180],
  ["public/icon-192.png", 192],
  ["public/icon-512.png", 512],
]) {
  fs.writeFileSync(path.join(SITE_ROOT, file), await raster(SQUARE, size, MAROON));
}

console.log("wrote favicon.ico, apple-touch-icon.png, icon-192.png, icon-512.png");
