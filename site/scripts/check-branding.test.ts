import { describe, it, expect, beforeEach, afterEach } from "vitest";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import {
  ASTRO_DEFAULT_ICO_SHA256,
  ASTRO_DEFAULT_SVG_MARKERS,
  assetProblems,
  checkBranding,
  checkDist,
  isSkippedPage,
  pageProblems,
} from "./check-branding.mjs";

const PNG = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0, 0, 0, 0]);

const VALID_PAGE = `<!doctype html><html><head>
<meta name="theme-color" content="#861f41" media="(prefers-color-scheme: light)">
<link rel="icon" href="/favicon.ico" sizes="any">
<link rel="icon" type="image/svg+xml" href="/favicon.svg">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<link rel="manifest" href="/site.webmanifest">
<title>Page — Jason Cusati</title></head><body></body></html>`;

const MANIFEST = JSON.stringify({
  name: "Jason Cusati",
  short_name: "J. Cusati",
  theme_color: "#861f41",
  background_color: "#fbfbf8",
  icons: [{ src: "icon-192.png" }, { src: "icon-512.png" }],
});

function writeAssets(dir: string, overrides: Record<string, Buffer | string> = {}) {
  fs.mkdirSync(dir, { recursive: true });
  const files: Record<string, Buffer> = {
    "favicon.svg": Buffer.from(
      '<svg xmlns="http://www.w3.org/2000/svg"><title>Jason Cusati</title><rect fill="#861f41"/></svg>',
    ),
    "favicon.ico": Buffer.alloc(1200, 1),
    "apple-touch-icon.png": PNG,
    "icon-192.png": PNG,
    "icon-512.png": PNG,
    "site.webmanifest": Buffer.from(MANIFEST),
  };
  for (const [name, value] of Object.entries({ ...files, ...overrides })) {
    fs.writeFileSync(path.join(dir, name), value);
  }
}

describe("pageProblems", () => {
  it("accepts a page with the full branding set", () => {
    expect(pageProblems(VALID_PAGE)).toEqual([]);
  });

  it("catches a missing theme-color", () => {
    const html = VALID_PAGE.replace(/<meta name="theme-color"[^>]*>/, "");
    expect(pageProblems(html).join("\n")).toMatch(/theme-color/);
  });

  it("catches each missing icon link", () => {
    expect(pageProblems(VALID_PAGE.replace(/favicon\.ico/, "x")).join("\n")).toMatch(/favicon\.ico/);
    expect(pageProblems(VALID_PAGE.replace(/favicon\.svg/, "x")).join("\n")).toMatch(/favicon\.svg/);
    expect(pageProblems(VALID_PAGE.replace(/apple-touch-icon\.png/, "x")).join("\n")).toMatch(
      /apple-touch-icon/,
    );
    expect(pageProblems(VALID_PAGE.replace(/rel="manifest"/, 'rel="x"')).join("\n")).toMatch(
      /manifest/,
    );
  });

  it("catches Astro's default artwork inlined into a page", () => {
    const html = VALID_PAGE.replace("</head>", `<svg ${ASTRO_DEFAULT_SVG_MARKERS[0]}></svg></head>`);
    expect(pageProblems(html).join("\n")).toMatch(/Astro's default favicon/);
  });
});

describe("isSkippedPage", () => {
  it("skips satellite payloads, share _doc copies and redirect stubs", () => {
    expect(isSkippedPage("_payload/x/index.html", "<html></html>")).toBe(true);
    expect(isSkippedPage("a/_doc/b.html", "<html></html>")).toBe(true);
    expect(isSkippedPage("writing/index.html", "<title>Redirecting to: /x/</title>")).toBe(true);
    expect(isSkippedPage("x/index.html", '<meta http-equiv="refresh" content="0">')).toBe(true);
    expect(isSkippedPage("index.html", VALID_PAGE)).toBe(false);
  });
});

describe("D36 link-preview policy", () => {
  const WITH_OG = VALID_PAGE.replace(
    "</head>",
    `<meta property="og:image" content="/og-card.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="Jason Cusati — research hub">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:image" content="/og-card.png"></head>`,
  );

  it("accepts a public page with the large-card tags", () => {
    expect(pageProblems(WITH_OG, "page", "public")).toEqual([]);
  });

  it("reddens a public page without the card", () => {
    expect(pageProblems(VALID_PAGE, "page", "public").join("\n")).toMatch(/og:image/);
  });

  it("forbids og/twitter tags on a private page", () => {
    const privatePage = VALID_PAGE.replace(
      "</head>",
      '<meta property="og:title" content="Secret item"></head>',
    );
    expect(pageProblems(privatePage, "page", "private").join("\n")).toMatch(/og: tag/);
    expect(pageProblems('<meta name="twitter:title" content="x">', "p", "private").join("\n")).toMatch(
      /twitter: tag/,
    );
  });
});

describe("assetProblems", () => {
  let dir: string;
  beforeEach(() => {
    dir = fs.mkdtempSync(path.join(os.tmpdir(), "branding-assets-"));
  });
  afterEach(() => fs.rmSync(dir, { recursive: true, force: true }));

  it("accepts a complete, on-brand asset set", () => {
    writeAssets(dir);
    expect(assetProblems(dir)).toEqual([]);
  });

  it("catches Astro's default favicon.svg and .ico", () => {
    // The real Astro default .ico, base64, so the hash branch is genuinely
    // exercised rather than asserted about.
    const astroIco = Buffer.from(
      "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAMAAABEpIrGAAAA/FBMVEUAAAAAAACHh4dFRUUSEhIjIyPi4uIAAADExMQAAAAAAAAAAADw8PA0NDS1tbUAAAClpaVmZmYAAADx8fEAAABmZmaWlpZWVlZ2dnYSEhK2trZ3d3empqYuDBdnZ2dBEUF1HT3HMnCUJV1qG0k9DxxdGUuJJXmXl5chCSIfCA3ROMnRM125Ll6gJ118IXRKEiAfCA6FIlN6IGh3HUfLNI4/EDBaFjNMFDMPBAnHM3QgCBNcGEYfCBMuCxy2MKr////kOpjmO6fkOpnmO6jnPLfnPLbpPcbjOpLrPtbuQOzfN3HiOYviOYneN2rjOpHlO6DnPK/oPL7qPc7gOHk0vSv5AAAAP3RSTlPlAPLr5uj8rPg511b+6ver9e5y/XPv9O3w5/fw9eru6/L89fDr7vPz6Oj8/vr38u3o9PLy/Ovv7ef86O7o6vhIdwIeAAABA0lEQVR42n3T124DIRAF0DvLFm+PHSd2eu+995Dee/7/XyIttrOsB84DQozQZUYCRGEQgRfERKAmLJqEGFYhAljp5dRRPPREKPOlUgNPyC4XrHHZ5YAzkkhpzRiS/wQYtaKUFesS+nlFZUC1MmhMqMMxZfidBoVKQlVanI8CnQyXH0IdwHCxG+MTPACCHUWrdJqo1xgSehlOZQhJ1m556pabinaW+HoPwkXFpIeqiWkoU+DNv8zMzp0tLF4+L4O18v77dnV9//C0CoO19Y2Pz6/vn00YbG1j5+b2bhcWe4/7B9BE0By+Hll/Bo5PTlGWI4Tu/AJlMagBiwaBKM7Bi/KQ6A82EjDunK7k5QAAAABJRU5ErkJggg==",
      "base64",
    );
    writeAssets(dir, {
      "favicon.svg": Buffer.from(`<svg ${ASTRO_DEFAULT_SVG_MARKERS.join(" ")}></svg>`),
      "favicon.ico": astroIco,
    });
    const problems = assetProblems(dir).join("\n");
    expect(problems).toMatch(/favicon\.svg is Astro's default/);
    expect(problems).toMatch(/favicon\.ico is Astro's default/);
    expect(ASTRO_DEFAULT_ICO_SHA256).toMatch(/^[a-f0-9]{64}$/);
  });

  it("catches missing files and a bad manifest", () => {
    writeAssets(dir, { "site.webmanifest": Buffer.from("{not json") });
    fs.rmSync(path.join(dir, "icon-192.png"));
    const problems = assetProblems(dir).join("\n");
    expect(problems).toMatch(/missing icon-192\.png/);
    expect(problems).toMatch(/does not parse/);
  });

  it("the committed public assets are the real brand, not Astro's", () => {
    expect(assetProblems(path.resolve("public"))).toEqual([]);
  });
});

describe("checkDist / checkBranding", () => {
  let dist: string;
  beforeEach(() => {
    dist = fs.mkdtempSync(path.join(os.tmpdir(), "branding-dist-"));
    writeAssets(dist);
    fs.mkdirSync(path.join(dist, "section"), { recursive: true });
    fs.writeFileSync(path.join(dist, "index.html"), VALID_PAGE);
    fs.writeFileSync(path.join(dist, "section/index.html"), VALID_PAGE);
  });
  afterEach(() => fs.rmSync(dist, { recursive: true, force: true }));

  it("counts every rendered HTML page and passes", () => {
    const result = checkDist(dist);
    expect(result.pages).toBe(2);
    expect(result.problems).toEqual([]);
  });

  it("does not redden on a redirect stub with no icons", () => {
    fs.mkdirSync(path.join(dist, "legacy"), { recursive: true });
    fs.writeFileSync(
      path.join(dist, "legacy/index.html"),
      '<html><head><title>Redirecting to: /x/</title><meta http-equiv="refresh" content="0"></head></html>',
    );
    const result = checkDist(dist);
    expect(result.pages).toBe(2);
    expect(result.problems).toEqual([]);
  });

  it("reddens when one page loses its icons", () => {
    fs.writeFileSync(path.join(dist, "section/index.html"), "<html><head></head></html>");
    const result = checkDist(dist);
    expect(result.problems.join("\n")).toMatch(/section\/index\.html: no favicon/);
  });

  it("reddens on a missing output rather than passing vacuously", () => {
    const result = checkBranding([{ dir: path.join(dist, "does-not-exist"), assets: true }]);
    expect(result.problems.join("\n")).toMatch(/does not exist/);
  });
});
