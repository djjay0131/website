import { describe, it, expect } from "vitest";
import { renderOgCardSvg } from "./og-card.mjs";

// D36 (2026-12-04): the link-preview card is now the default og:image. It is
// built from the site's own parts: the research emblem, the Spectral "Jason
// Cusati" wordmark (real glyph outlines) and a one-line role. No portrait, no
// VT mark. Before Wave 0c the default was the portrait, so this remains the
// guard that a face cannot come back as a link preview.
describe("the D36 OpenGraph card", () => {
  const svg = renderOgCardSvg({ name: "Jason Cusati" });

  it("is a 1200x630 SVG with no raster/image element", () => {
    expect(svg).toMatch(/<svg[^>]*width="1200"[^>]*height="630"/);
    expect(svg).toMatch(/viewBox="0 0 1200 630"/);
    expect(svg).not.toMatch(/<image\b/i);
    expect(svg).not.toMatch(/\.jpe?g/i);
    expect(svg).not.toMatch(/photo/i);
  });

  it("uses the maroon/orange band palette", () => {
    expect(svg).toContain("#861f41");
    expect(svg).toContain("#e5751f");
  });

  it("draws the research emblem and the Spectral wordmark from vectors", () => {
    expect(svg).toContain('data-emblem="research"');
    expect(svg).toContain('data-wordmark="jason-cusati"');
    expect(svg).toContain("<path");
  });

  it("carries the name and a one-line role in accessible text", () => {
    expect(svg).toContain("<title>Jason Cusati — research hub</title>");
    expect(svg).toMatch(/aria-label="Jason Cusati — /);
    expect(svg).toContain("PhD student · Software engineer");
    expect(svg).toContain("VIRGINIA TECH · COMPUTER SCIENCE");
  });

  it("ignores any portrait argument, so the card can never embed one", () => {
    const withPortrait = renderOgCardSvg({
      name: "Jason Cusati",
      // @ts-expect-error a portrait is deliberately not part of the shape
      portrait: "photo_jason_1.jpeg",
    });
    expect(withPortrait).toBe(svg);
  });
});
