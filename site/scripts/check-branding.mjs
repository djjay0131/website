#!/usr/bin/env node
// Branding guard (D35): every built HTML page carries the site's icon set and
// theme colours, and the Astro defaults are gone.
//
//   node scripts/check-branding.mjs [dist-dir ...]
//
// Defaults to every built output that exists among dist-public, dist-private
// and dist-redirects. Each directory is checked for:
//
//   - HTML pages: theme-color, the favicon .ico + .svg, apple-touch-icon and
//     the web manifest are linked;
//   - assets (dist-public / dist-private only): favicon.svg is the JC mark (not
//     the Astro "A"), favicon.ico is not the Astro default, the PNG icons and
//     manifest exist and parse.
//
// The guard is deliberately content-based. Astro's default favicon was linked
// by the same `/favicon.svg` path the real one uses, so an HTML-only check could
// not tell them apart; the asset check is the half that catches a regression.
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";

/** Strings that only appear in Astro's default favicon.svg. */
export const ASTRO_DEFAULT_SVG_MARKERS = ['viewBox="0 0 128 128"', "M50.4 78.5a75.1"];

/** SHA-256 of Astro's default public/favicon.ico (the rocket PNG). */
export const ASTRO_DEFAULT_ICO_SHA256 =
  "09d2ac08d8cca9b6e1f90221f345a8c4dd0371c64a0dc52b6f96fc589b1e3d67";

const PNG_SIGNATURE = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);

/**
 * True for an HTML file that is NOT a page the site renders as its own chrome:
 * a satellite payload served verbatim inside the item frame (`_payload/`), a
 * share-servable `_doc/` copy of a satellite document, or a meta-refresh
 * redirect stub (Astro's legacy redirects and ours). Those documents belong to
 * the satellite or are transient, and must not be edited here.
 */
export function isSkippedPage(rel, html) {
  const segments = rel.split(/[\\/]+/);
  if (segments.includes("_payload") || segments.includes("_doc")) return true;
  if (/<title>Redirecting to:/i.test(html)) return true;
  if (/<meta[^>]+http-equiv=["']refresh["']/i.test(html)) return true;
  return false;
}

function htmlFiles(dir) {
  const found = [];
  const walk = (current) => {
    for (const entry of fs.readdirSync(current, { withFileTypes: true })) {
      const full = path.join(current, entry.name);
      if (entry.isDirectory()) walk(full);
      else if (entry.name.endsWith(".html")) found.push(full);
    }
  };
  walk(dir);
  return found.sort();
}

/**
 * Problems with one HTML document's branding tags.
 * @param {string} html
 * @param {string} [label]
 * @param {"public"|"private"|"none"} [og] D36 link-preview policy for this output
 */
export function pageProblems(html, label = "page", og = "none") {
  const problems = [];
  if (!/name=["']theme-color["']/i.test(html)) {
    problems.push(`${label}: no <meta name="theme-color">`);
  }
  if (!/rel=["']icon["'][^>]*favicon\.svg/i.test(html) && !/href=["'][^"']*favicon\.svg/i.test(html)) {
    problems.push(`${label}: no favicon.svg <link rel="icon">`);
  }
  if (!/rel=["']icon["'][^>]*favicon\.ico/i.test(html) && !/href=["'][^"']*favicon\.ico/i.test(html)) {
    problems.push(`${label}: no favicon.ico <link rel="icon">`);
  }
  if (!/rel=["']apple-touch-icon["'][^>]*href=["'][^"']*apple-touch-icon\.png/i.test(html)) {
    problems.push(`${label}: no apple-touch-icon <link>`);
  }
  if (!/rel=["']manifest["'][^>]*href=["'][^"']*site\.webmanifest/i.test(html)) {
    problems.push(`${label}: no web manifest <link>`);
  }
  for (const marker of ASTRO_DEFAULT_SVG_MARKERS) {
    if (html.includes(marker)) {
      problems.push(`${label}: contains Astro's default favicon artwork`);
    }
  }
  if (og === "public") {
    if (!/property=["']og:image["'][^>]*content=["'][^"']+["']/i.test(html)) {
      problems.push(`${label}: no og:image`);
    }
    if (!/property=["']og:image:width["'][^>]*content=["']1200["']/i.test(html)) {
      problems.push(`${label}: og:image:width is not 1200`);
    }
    if (!/property=["']og:image:height["'][^>]*content=["']630["']/i.test(html)) {
      problems.push(`${label}: og:image:height is not 630`);
    }
    if (!/property=["']og:image:alt["']/i.test(html)) {
      problems.push(`${label}: no og:image:alt`);
    }
    if (!/name=["']twitter:card["'][^>]*content=["']summary_large_image["']/i.test(html)) {
      problems.push(`${label}: twitter:card is not summary_large_image`);
    }
    if (!/name=["']twitter:image["']/i.test(html)) {
      problems.push(`${label}: no twitter:image`);
    }
  }
  if (og === "private") {
    if (/property=["']og:/i.test(html)) {
      problems.push(`${label}: private page carries an og: tag`);
    }
    if (/name=["']twitter:/i.test(html)) {
      problems.push(`${label}: private page carries a twitter: tag`);
    }
  }
  return problems;
}

/** Problems with a build's icon assets and manifest. */
export function assetProblems(dir, label = dir) {
  const problems = [];
  const read = (name) => {
    const full = path.join(dir, name);
    if (!fs.existsSync(full)) {
      problems.push(`${label}: missing ${name}`);
      return null;
    }
    return fs.readFileSync(full);
  };

  const svg = read("favicon.svg");
  if (svg) {
    const text = svg.toString("utf8");
    if (!text.includes("#861f41")) problems.push(`${label}: favicon.svg lacks the maroon brand colour`);
    if (!text.includes("Jason Cusati")) problems.push(`${label}: favicon.svg lacks the site name`);
    for (const marker of ASTRO_DEFAULT_SVG_MARKERS) {
      if (text.includes(marker)) problems.push(`${label}: favicon.svg is Astro's default`);
    }
  }

  const ico = read("favicon.ico");
  if (ico) {
    const hash = crypto.createHash("sha256").update(ico).digest("hex");
    if (hash === ASTRO_DEFAULT_ICO_SHA256) problems.push(`${label}: favicon.ico is Astro's default`);
    if (ico.length < 1000) problems.push(`${label}: favicon.ico looks too small to hold 16/32/48`);
  }

  for (const name of ["apple-touch-icon.png", "icon-192.png", "icon-512.png"]) {
    const png = read(name);
    if (png && !png.subarray(0, 8).equals(PNG_SIGNATURE)) {
      problems.push(`${label}: ${name} is not a PNG`);
    }
  }

  const manifest = read("site.webmanifest");
  if (manifest) {
    try {
      const json = JSON.parse(manifest.toString("utf8"));
      for (const key of ["name", "short_name", "theme_color", "background_color"]) {
        if (!json[key]) problems.push(`${label}: site.webmanifest lacks ${key}`);
      }
      if (!Array.isArray(json.icons) || json.icons.length < 2) {
        problems.push(`${label}: site.webmanifest lacks the 192/512 icons`);
      }
    } catch (error) {
      problems.push(`${label}: site.webmanifest does not parse (${error.message})`);
    }
  }

  return problems;
}

/**
 * Check one built directory.
 * @param {string} dir
 * @param {{assets?: boolean, og?: "public"|"private"|"none"}} [options]
 */
export function checkDist(dir, options = {}) {
  const { assets = true, og = "none" } = options;
  const problems = [];
  if (!fs.existsSync(dir)) return { pages: 0, problems: [`${dir}: does not exist`] };
  let pages = 0;
  for (const file of htmlFiles(dir)) {
    const rel = path.relative(dir, file);
    const html = fs.readFileSync(file, "utf8");
    if (isSkippedPage(rel, html)) continue;
    pages += 1;
    problems.push(...pageProblems(html, rel, og));
  }
  if (pages === 0) problems.push(`${dir}: no rendered HTML pages to check`);
  if (assets) problems.push(...assetProblems(dir, dir));
  return { pages, problems };
}

export function checkBranding(dirs) {
  let pages = 0;
  const problems = [];
  for (const { dir, assets, og = "none" } of dirs) {
    const result = checkDist(dir, { assets, og });
    pages += result.pages;
    problems.push(...result.problems);
  }
  return { pages, problems };
}

function main() {
  const args = process.argv.slice(2);
  const defaults = ["dist-public", "dist-private", "dist-redirects"];
  const names = args.length ? args : defaults.filter((dir) => fs.existsSync(dir));
  const dirs = names.map((dir) => ({
    dir,
    assets: dir !== "dist-redirects",
    og: dir === "dist-public" ? "public" : dir === "dist-private" ? "private" : "none",
  }));
  if (dirs.length === 0) {
    console.error("check-branding: no build directory found (run a build first)");
    process.exit(2);
  }
  const { pages, problems } = checkBranding(dirs);
  for (const problem of problems) console.error(`FAIL ${problem}`);
  console.log(
    `check-branding: ${pages} page(s) in ${dirs.length} output(s), ${problems.length} problem(s)`,
  );
  if (problems.length) process.exit(1);
}

if (import.meta.url === `file://${process.argv[1]}`) main();
