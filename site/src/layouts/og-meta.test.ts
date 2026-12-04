import { describe, it, expect } from "vitest";
import fs from "node:fs";
import path from "node:path";

// D36: the public layout advertises the generated 1200x630 card as a large
// Twitter card; the private layout must not advertise a title or image at all,
// because a private item title must never reach an unfurler.
const BASE = fs.readFileSync(path.resolve("src/layouts/Base.astro"), "utf8");
const PRIVATE = fs.readFileSync(path.resolve("src-private/layouts/PrivateBase.astro"), "utf8");

describe("public OG/Twitter meta", () => {
  it("defaults og:image to the generated card, not the square emblem", () => {
    expect(BASE).toContain("`${siteUrl}${base}og-card.png`");
    expect(BASE).not.toContain("`${siteUrl}${base}emblem/research-emblem.png`");
  });

  it("declares the card's dimensions and alt text", () => {
    expect(BASE).toContain('property="og:image:width"');
    expect(BASE).toContain('property="og:image:height"');
    expect(BASE).toContain('property="og:image:alt"');
    expect(BASE).toContain("ogImageWidth = 1200");
    expect(BASE).toContain("ogImageHeight = 630");
  });

  it("uses the large Twitter card with an image alt", () => {
    expect(BASE).toMatch(/name="twitter:card"\s+content="summary_large_image"/);
    expect(BASE).toContain('name="twitter:image:alt"');
  });
});

describe("private OG/Twitter meta", () => {
  it("emits no og: or twitter: meta tags", () => {
    // Match the meta attribute, not CSS like `.share-dialog::backdrop`.
    expect(PRIVATE).not.toMatch(/(?:property|name)=["']og:/);
    expect(PRIVATE).not.toMatch(/(?:property|name)=["']twitter:/);
  });
});
