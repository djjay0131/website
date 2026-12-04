// D35 VISUAL CHECK (Playwright): the tab icon and the site header, light/dark.
//
//   node scripts/d35-branding-check.mjs
//
// Serves the public build on a local port and captures:
//   tab-light.png / tab-dark.png        a browser-tab strip using the real favicon
//   header-light.png / header-dark.png  the real .site-band rendered on the home page
//   favicon-16-32.png                   the svg and ico at 16 and 32 px (+ pixel previews)
//
// The committed build uses the synthetic CV fixture, whose name is "Fixture
// Person"; the served HTML is rewritten to "Jason Cusati" so the screenshot
// shows the real wordmark. Nothing else is changed and no private content is
// involved. Set D35_BASE_URL to screenshot a running site instead.
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { chromium } from "playwright-core";

const root = process.cwd();
const dist = path.resolve(root, "dist-public");
const outDir = path.resolve(process.env.D35_SCREENSHOTS ?? "d35-screenshots");
const liveBase = process.env.D35_BASE_URL;
const executablePath = process.env.PLAYWRIGHT_CHROMIUM || "/usr/bin/google-chrome";

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".svg": "image/svg+xml",
  ".ico": "image/x-icon",
  ".png": "image/png",
  ".webmanifest": "application/manifest+json",
  ".json": "application/json",
};

function serve() {
  const server = http.createServer((req, res) => {
    const url = new URL(req.url ?? "/", "http://localhost");
    let rel = decodeURIComponent(url.pathname);
    if (rel.endsWith("/")) rel += "index.html";
    const file = path.join(dist, rel);
    if (!file.startsWith(dist) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) {
      res.writeHead(404).end("not found");
      return;
    }
    const type = MIME[path.extname(file)] ?? "application/octet-stream";
    let body = fs.readFileSync(file);
    if (type.startsWith("text/html")) {
      body = Buffer.from(body.toString("utf8").replaceAll("Fixture Person", "Jason Cusati"));
    }
    res.writeHead(200, { "content-type": type }).end(body);
  });
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => resolve({ server, port: server.address().port }));
  });
}

const results = [];
let failures = 0;
const check = (condition, message) => {
  results.push({ check: message, result: condition ? "PASS" : "FAIL" });
  if (!condition) {
    failures += 1;
    console.error(`FAIL ${message}`);
  }
};

const TABS = (title) => `<!doctype html><html><head><meta charset="utf-8">
<style>
  body { margin: 0; font-family: system-ui, -apple-system, "Segoe UI", sans-serif; }
  .chrome { padding: 18px 24px 24px; }
  .chrome.light { background: #dfe1e5; }
  .chrome.dark { background: #202124; }
  .tabs { display: flex; gap: 6px; align-items: flex-end; }
  .tab { display: flex; align-items: center; gap: 9px; min-width: 230px; height: 40px;
         padding: 0 12px; border-radius: 10px 10px 0 0; font-size: 13px; }
  .light .tab.active { background: #fff; color: #202124; }
  .light .tab.inactive { background: #c8cbd0; color: #4a4d52; }
  .dark .tab.active { background: #35363a; color: #e8eaed; }
  .dark .tab.inactive { background: #2a2b2f; color: #9aa0a6; }
  .tab img { width: 16px; height: 16px; }
  .tab span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .urlbar { margin-top: 8px; height: 34px; border-radius: 17px; display: flex; align-items: center;
            padding: 0 16px; font-size: 13px; }
  .light .urlbar { background: #fff; color: #5f6368; }
  .dark .urlbar { background: #35363a; color: #9aa0a6; }
</style></head><body>
  <div class="chrome ${title === "dark" ? "dark" : "light"}">
    <div class="tabs">
      <div class="tab active"><img src="/favicon.svg" alt=""><span>Jason Cusati</span></div>
      <div class="tab inactive"><img src="/favicon.svg" alt=""><span>Research — Jason Cusati</span></div>
    </div>
    <div class="urlbar">jason.cusati.us</div>
  </div>
</body></html>`;

const SIZES = `<!doctype html><html><head><meta charset="utf-8"><style>
  body { margin: 0; font-family: system-ui, sans-serif; background: #f4f5f1; color: #14181b; }
  .panel { display: flex; gap: 48px; padding: 28px 32px; align-items: center; }
  .group { display: flex; gap: 20px; align-items: center; }
  .cell { display: flex; flex-direction: column; align-items: center; gap: 6px; font-size: 11px; color: #636a68; }
  .s16 { width: 16px; height: 16px; } .s32 { width: 32px; height: 32px; }
  .p16 { width: 128px; height: 128px; image-rendering: pixelated; }
  .p32 { width: 128px; height: 128px; image-rendering: pixelated; }
  h1 { font-size: 15px; margin: 0 0 4px; }
</style></head><body>
  <div class="panel">
    <div><h1>Rendered 16 px / 32 px</h1>
      <div class="group">
        <div class="cell"><img class="s16" src="/favicon.svg" alt=""><span>svg 16</span></div>
        <div class="cell"><img class="s32" src="/favicon.svg" alt=""><span>svg 32</span></div>
        <div class="cell"><img class="s16" src="/favicon.ico" alt=""><span>ico 16</span></div>
        <div class="cell"><img class="s32" src="/favicon.ico" alt=""><span>ico 32</span></div>
      </div>
    </div>
    <div><h1>Pixel preview</h1>
      <div class="group">
        <div class="cell"><img class="p16" src="/favicon.svg" alt=""><span>16 → 128</span></div>
        <div class="cell"><img class="p32" src="/favicon.svg" alt=""><span>32 → 128</span></div>
      </div>
    </div>
  </div>
</body></html>`;

const { server, port } = liveBase ? { server: null, port: null } : await serve();
const base = liveBase ?? `http://127.0.0.1:${port}`;
fs.mkdirSync(outDir, { recursive: true });

const browser = await chromium.launch({ executablePath, args: ["--no-sandbox"] });
try {
  for (const scheme of ["light", "dark"]) {
    const context = await browser.newContext({
      viewport: { width: 1000, height: 700 },
      colorScheme: scheme,
    });
    const page = await context.newPage();
    // /about/site/ is real prose (not the synthetic CV fixture), so the captured
    // page top shows the light/dark theme without fixture text.
    const response = await page.goto(`${base}/about/site/`, { waitUntil: "networkidle" });
    check((response?.status() ?? 0) === 200, `${scheme}: about page responds 200`);
    check((await page.title()).includes("Jason Cusati"), `${scheme}: tab title names the site`);
    check(
      (await page.locator('meta[name="theme-color"]').count()) >= 1,
      `${scheme}: theme-color meta is present`,
    );
    check((await page.locator(".site-band").count()) === 1, `${scheme}: header band renders`);
    check(
      (await page.locator(".site-band .band-wordmark").innerText()).includes("Jason Cusati"),
      `${scheme}: wordmark is Jason Cusati`,
    );
    // The band itself is theme-invariant by design (ADR-0015), so capture the
    // page top — band plus the first of the home content — to show the theme.
    await page.screenshot({
      path: path.join(outDir, `header-${scheme}.png`),
      clip: { x: 0, y: 0, width: 1000, height: 300 },
    });

    // A browser tab strip, using the same favicon the tab would.
    await page.setContent(TABS(scheme), { waitUntil: "networkidle" });
    const loaded = await page.locator(".tab img").first().evaluate((img) => img.naturalWidth > 0);
    check(loaded, `${scheme}: tab favicon loads`);
    await page.screenshot({ path: path.join(outDir, `tab-${scheme}.png`) });
    await context.close();
  }

  const context = await browser.newContext({ viewport: { width: 760, height: 230 } });
  const page = await context.newPage();
  // setContent keeps the current document URL as the base, so visit the site
  // first: the icon srcs must resolve against it, not about:blank.
  await page.goto(`${base}/`, { waitUntil: "domcontentloaded" });
  await page.setContent(SIZES, { waitUntil: "networkidle" });
  const widths = await page.locator(".s16, .s32, .p16, .p32").evaluateAll((imgs) =>
    imgs.map((img) => img.naturalWidth),
  );
  check(widths.every((w) => w > 0), "both svg and ico render at 16 and 32");
  await page.screenshot({ path: path.join(outDir, "favicon-16-32.png"), fullPage: true });
  await context.close();
} finally {
  await browser.close();
  server?.close();
}

fs.writeFileSync(path.join(outDir, "results.json"), `${JSON.stringify(results, null, 2)}\n`);
console.log(`D35 visual check: ${results.length - failures} passed, ${failures} failed`);
console.log(`screenshots: ${outDir}`);
if (failures) process.exit(1);
