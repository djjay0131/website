// THE GENERATED OG CARD (D36, 2026-12-04).
//
// D36 replaces the square emblem as the default `og:image` with a 1200×630
// link-preview card built from the site's own parts: the research emblem, the
// Spectral "Jason Cusati" wordmark (real glyph outlines, committed under
// src/assets/branding/) and a one-line role. Palette is the band's
// maroon/orange; there is no portrait and no VT mark.
//
// It is written into public/ from an Astro integration at config:setup, so both
// `npm run build` and `npm run build:public` produce it without a separate
// prebuild step, and Astro then copies it into the output like any committed
// public file. The SVG is the editable source; the PNG is rasterised with sharp,
// which Astro already depends on. Nothing leaves the origin.
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import yaml from "js-yaml";
import { publishedRabbitHoles, readRabbitHoles } from "../src/lib/rabbit-holes.mjs";

const SITE_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const WORDMARK_FILE = path.join(SITE_ROOT, "src/assets/branding/wordmark-jason-cusati.svg");
const EMBLEM_FILE = path.join(SITE_ROOT, "public/emblem/research-emblem.svg");

/** The card's one-line role. The full CV role lives in src/data/footer.json. */
const CARD_ROLE = "PhD student · Software engineer";
const CARD_EYEBROW = "VIRGINIA TECH · COMPUTER SCIENCE";
const CARD_URL = "jason.cusati.us";

// Layout constants for the 1200×630 card.
const WORDMARK_X = 80;
const WORDMARK_TOP = 200;
const WORDMARK_WIDTH = 620;
const EMBLEM_X = 770;
const EMBLEM_Y = 125;
const EMBLEM_SIZE = 380;

/** Read the owner's name from the synced cv-data, or fall back to the known name. */
function ownerName() {
  const metaPath = path.join(
    SITE_ROOT,
    "src/content/sources/cv/cv-data/data/content/meta.yaml",
  );
  try {
    const meta = yaml.load(fs.readFileSync(metaPath, "utf8"));
    if (meta && typeof meta.name === "string" && meta.name.trim()) return meta.name.trim();
  } catch {
    // No synced CV yet: the card still generates, with the known name.
  }
  return "Jason Cusati";
}

/** The committed Spectral wordmark: its viewBox and the path data, in SVG coords. */
function readWordmark() {
  const raw = fs.readFileSync(WORDMARK_FILE, "utf8");
  const viewBox = raw.match(/viewBox="([^"]+)"/);
  const pathData = raw.match(/<path\s+d="([^"]+)"/);
  if (!viewBox || !pathData) {
    throw new Error(`${WORDMARK_FILE} must contain a viewBox and one <path d>`);
  }
  const [x, y, width, height] = viewBox[1].trim().split(/\s+/).map(Number);
  return { x, y, width, height, d: pathData[1] };
}

/** The research emblem, with its C2PA metadata stripped, as a nested <svg>. */
function readEmblem() {
  const raw = fs.readFileSync(EMBLEM_FILE, "utf8");
  const withoutMetadata = raw.replace(/<metadata>[\s\S]*?<\/metadata>/gi, "");
  return withoutMetadata.replace(
    /<svg\b[^>]*>/,
    `<svg x="${EMBLEM_X}" y="${EMBLEM_Y}" width="${EMBLEM_SIZE}" height="${EMBLEM_SIZE}" viewBox="0 0 400 400" aria-hidden="true" data-emblem="research">`,
  );
}

/**
 * The 1200×630 OpenGraph card as an SVG string. No portrait, no VT mark.
 * @param {{name?: string, role?: string, eyebrow?: string, siteUrl?: string}} [options]
 */
export function renderOgCardSvg({ name, role, eyebrow, siteUrl } = {}) {
  const safeName = escapeXml(name ?? "Jason Cusati");
  const safeRole = escapeXml(role ?? CARD_ROLE);
  const safeEyebrow = escapeXml(eyebrow ?? CARD_EYEBROW);
  const safeUrl = escapeXml(siteUrl ?? CARD_URL);
  const wordmark = readWordmark();
  const scale = WORDMARK_WIDTH / wordmark.width;
  const wordmarkHeight = wordmark.height * scale;
  const tx = WORDMARK_X - wordmark.x * scale;
  const ty = WORDMARK_TOP - wordmark.y * scale;
  const emblem = readEmblem();
  return `<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630" viewBox="0 0 1200 630" role="img" aria-label="${safeName} — ${safeRole}">
  <title>${safeName} — research hub</title>
  <rect width="1200" height="630" fill="#861f41"/>
  <rect y="596" width="1200" height="34" fill="#e5751f"/>
  <text x="80" y="150" fill="#e5751f" font-family="Helvetica, Arial, sans-serif" font-size="24" font-weight="600" letter-spacing="4">${safeEyebrow}</text>
  <g transform="translate(${tx} ${ty}) scale(${scale})" data-wordmark="jason-cusati">
    <path d="${wordmark.d}" fill="#ffffff"/>
  </g>
  <rect x="80" y="340" width="150" height="6" fill="#e5751f"/>
  <text x="80" y="415" fill="#f3e4e8" font-family="Helvetica, Arial, sans-serif" font-size="38">${safeRole}</text>
  <text x="80" y="500" fill="#e9c7d2" font-family="'IBM Plex Mono', 'Courier New', monospace" font-size="26" letter-spacing="1">${safeUrl}</text>
  ${emblem}
  <!-- wordmark height: ${wordmarkHeight.toFixed(1)} px -->
</svg>
`;
}

function escapeXml(value) {
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&apos;");
}

/**
 * Astro integration: write public/og-card.svg and public/og-card.png before the
 * build copies public/ into the output.
 * @returns {import('astro').AstroIntegration}
 */
export function ogCard() {
  return {
    name: "hub-og-card",
    hooks: {
      "astro:config:setup": async ({ logger }) => {
        const name = ownerName();
        const svg = renderOgCardSvg({ name });
        const svgPath = path.join(SITE_ROOT, "public", "og-card.svg");
        const pngPath = path.join(SITE_ROOT, "public", "og-card.png");
        fs.mkdirSync(path.dirname(svgPath), { recursive: true });
        fs.writeFileSync(svgPath, svg);
        const { default: sharp } = await import("sharp");
        await sharp(Buffer.from(svg)).png().toFile(pngPath);
        logger.info(`generated the D36 og card (1200x630): public/og-card.png`);
      },
    },
  };
}

// --- Per-post OG images for Rabbit Holes (D21, Wave 8) ----------------------
//
// Reuses the Wave 5 generator's palette and rules (maroon band, orange rule, no
// portrait, no VT mark) to draw one 1200×630 card per published post: the title,
// the words "Rabbit Holes", and the date. A DRAFT gets no image, because the
// integration only sees published posts. Files land directly in the OUTPUT
// directory at build:done (not public/), so they never enter the route inventory
// or a committed tree; a draft slug can therefore never name an OG file.

/** A single line, trimmed to `max` characters so it fits the card. */
function truncateTitle(value, max = 64) {
  const text = String(value ?? "").replace(/\s+/g, " ").trim();
  if (text.length <= max) return text;
  return `${text.slice(0, max - 1).trimEnd()}…`;
}

/** The 1200×630 Rabbit Holes post card as an SVG string. */
export function renderRabbitHoleOgSvg({ title, dateText } = {}) {
  const safeTitle = escapeXml(truncateTitle(title));
  const safeDate = escapeXml(dateText ?? "");
  return `<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630" viewBox="0 0 1200 630" role="img" aria-label="Rabbit Holes — ${safeTitle}">
  <rect width="1200" height="630" fill="#861f41"/>
  <rect y="596" width="1200" height="34" fill="#e5751f"/>
  <text x="80" y="180" fill="#f3e4e8" font-family="Helvetica, Arial, sans-serif" font-size="40" letter-spacing="6">RABBIT HOLES</text>
  <text x="80" y="330" fill="#ffffff" font-family="Georgia, 'Times New Roman', serif" font-size="72" font-weight="600">${safeTitle}</text>
  <text x="80" y="420" fill="#f3e4e8" font-family="Helvetica, Arial, sans-serif" font-size="36">${safeDate}</text>
</svg>
`;
}

/**
 * Astro integration: write one OG PNG per published Rabbit Holes post into
 * `<outDir>/rabbit-holes/og/<slug>.png` at build:done. Public build only.
 * @returns {import('astro').AstroIntegration}
 */
export function rabbitHolesOg(options = {}) {
  const siteRoot = options.siteRoot ?? SITE_ROOT;
  return {
    name: "hub-rabbit-holes-og",
    hooks: {
      "astro:build:done": async ({ dir, logger }) => {
        const outDir = fileURLToPath(dir);
        const posts = publishedRabbitHoles(readRabbitHoles(siteRoot));
        if (posts.length === 0) {
          logger.info("no published rabbit holes yet, so no post OG images were written");
          return;
        }
        const { default: sharp } = await import("sharp");
        const dest = path.join(outDir, "rabbit-holes", "og");
        fs.mkdirSync(dest, { recursive: true });
        for (const post of posts) {
          const svg = renderRabbitHoleOgSvg({ title: post.title, dateText: post.dateText });
          await sharp(Buffer.from(svg)).png().toFile(path.join(dest, `${post.slug}.png`));
        }
        logger.info(`wrote ${posts.length} Rabbit Holes OG image(s) to rabbit-holes/og/`);
      },
    },
  };
}
