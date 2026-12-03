// D34 VISUAL CHECK (Playwright): the owner Admin invitation UI.
//
// Synthetic principals, policy and member rows only. It mounts the real private
// Admin page against the local visual server, asserts the invitation controls,
// adds a synthetic member with the default-checked box, resends once, and
// writes a screenshot for the D34 evidence artifact.
import fs from "node:fs";
import path from "node:path";
import { chromium } from "playwright-core";
import { createVisualServer } from "./d25-visual-server.mjs";

const root = process.cwd();
const distPrivate = path.resolve(root, "dist-private");
const outDir = path.resolve(process.env.D34_SCREENSHOTS ?? "/tmp/d34-screenshots");
const principalsPath = process.env.D25_PRINCIPALS;
const policyPath = process.env.D25_POLICY;
if (!principalsPath || !policyPath) {
  console.error("D25_PRINCIPALS and D25_POLICY are required");
  process.exit(2);
}
const principals = JSON.parse(fs.readFileSync(principalsPath, "utf8"));
fs.mkdirSync(outDir, { recursive: true });

const { server, port } = await createVisualServer({
  distDir: distPrivate,
  catalogPath: path.join(distPrivate, "_hub", "catalog.json"),
  policyPath,
  principals: principals.map((principal) => ({
    id: principal.id,
    label: principal.label,
    role: principal.role ?? "member",
    groups: principal.groups ?? [],
  })),
  notFoundPath: path.resolve(root, "dist-public/404.html"),
});
const base = `http://127.0.0.1:${port}`;
const browser = await chromium.launch({
  executablePath: process.env.PLAYWRIGHT_CHROMIUM || "/usr/bin/google-chrome",
  args: ["--no-sandbox"],
});

const results = [];
let failures = 0;
const check = (condition, message) => {
  results.push({ check: message, result: condition ? "PASS" : "FAIL" });
  if (!condition) {
    failures += 1;
    console.error(`FAIL ${message}`);
  }
};
const screenshot = (page, name) =>
  page.screenshot({ path: path.join(outDir, `${name}.png`), fullPage: true });

const owner = principals.find((principal) => principal.role === "owner");
if (!owner) {
  console.error("no owner principal in D25_PRINCIPALS");
  process.exit(2);
}

const context = await browser.newContext({ viewport: { width: 1280, height: 1200 } });
await context.addCookies([{ name: "d25", value: owner.id, url: base }]);
const page = await context.newPage();
const response = await page.goto(`${base}/p/admin/`, { waitUntil: "networkidle" });
check((response?.status() ?? 0) === 200, "owner sees the admin page");

await page.locator('[data-admin-members] h2:text-is("Members & groups")').waitFor();
const headers = await page.locator("[data-admin-members] thead th").allTextContents();
check(headers.includes("Invite"), "members table has an Invite column");

const checkbox = page.locator('label:has-text("Send invitation") input[type="checkbox"]');
check((await checkbox.count()) === 1, "add form has a Send invitation checkbox");
check(await checkbox.isChecked(), "Send invitation defaults to checked");

const addForm = page.locator("[data-admin-members] form.admin-form");
await addForm.locator('input[type="email"]').fill("invitee@example.invalid");
check(await checkbox.isChecked(), "the default survives filling the form");
await addForm.locator('button[type="submit"]').click();
await page.locator('tr:has-text("invitee@example.invalid")').waitFor();

const row = page.locator('tr:has-text("invitee@example.invalid")');
check((await row.locator(".admin-pill").first().textContent()) === "sent", "new member shows sent");
check((await row.locator('button:has-text("Resend invite")').count()) === 1, "row offers Resend invite");

await row.locator('button:has-text("Resend invite")').click();
await page.waitForFunction(() => {
  const row = [...document.querySelectorAll("tr")].find((tr) =>
    tr.textContent.includes("invitee@example.invalid"),
  );
  return Boolean(row && row.textContent.includes("sent"));
});
check((await row.locator(".admin-pill").first().textContent()) === "sent", "resend keeps sent");

await screenshot(page, "admin-invite");

// A non-owner must not open the shell at all.
const member = principals.find((principal) => principal.role !== "owner");
if (member) {
  const memberContext = await browser.newContext();
  await memberContext.addCookies([{ name: "d25", value: member.id, url: base }]);
  const memberPage = await memberContext.newPage();
  const denied = await memberPage.goto(`${base}/p/admin/`, { waitUntil: "networkidle" });
  check((denied?.status() ?? 0) === 404, "a member gets a 404 for the admin shell");
  await memberContext.close();
}

await context.close();
await browser.close();
server.close();
fs.writeFileSync(path.join(outDir, "results.json"), `${JSON.stringify(results, null, 2)}\n`);
console.log(`D34 visual check: ${results.length - failures} passed, ${failures} failed`);
if (failures) process.exit(1);
