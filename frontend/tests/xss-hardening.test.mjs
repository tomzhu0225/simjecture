import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { before, describe, it } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { buildSync } from "esbuild";

const here = dirname(fileURLToPath(import.meta.url));
const frontendRoot = resolve(here, "..");
const outDir = resolve(frontendRoot, "dist-test");

let urlSafetyMod;
let sanitizeMod;

before(async () => {
  mkdirSync(outDir, { recursive: true });
  buildSync({
    entryPoints: [
      resolve(frontendRoot, "src/shared/url-safety.ts"),
      resolve(frontendRoot, "src/shared/markdown-sanitize.ts"),
    ],
    outdir: outDir,
    outbase: resolve(frontendRoot, "src"),
    bundle: true,
    format: "esm",
    target: "node22",
  });
  urlSafetyMod = await import(pathToFileURL(resolve(outDir, "shared/url-safety.js")).href);
  sanitizeMod = await import(pathToFileURL(resolve(outDir, "shared/markdown-sanitize.js")).href);
});

describe("frontend URL safety and fail-closed markdown sanitizer", () => {
  it("allows safe fragments, relative paths, and http(s) while blocking javascript/data/protocol-relative URLs", () => {
    const { safeHref, safeExternalHttpUrl } = urlSafetyMod;
    assert.equal(safeHref("#knowledge=doc1&chunk=0"), "#knowledge=doc1&chunk=0");
    assert.equal(safeHref("/api/knowledge/doc1"), "/api/knowledge/doc1");
    assert.equal(safeHref("https://example.com/paper"), "https://example.com/paper");
    assert.equal(safeHref("http://example.com/a"), "http://example.com/a");

    for (const bad of [
      "javascript:alert(1)",
      "  JaVaScRiPt:alert(1)",
      "data:text/html,<script>alert(1)</script>",
      "vbscript:msgbox(1)",
      "//evil.example/phish",
      "/\\evil.example",
      "/\t/evil.example",
      "/\n/evil.example",
      "/\r/evil.example",
      "https://example.com/\nfoo",
      "",
      null,
      undefined,
    ]) {
      assert.equal(safeHref(bad), null, `safeHref should reject ${String(bad)}`);
      assert.equal(safeExternalHttpUrl(bad), null, `safeExternalHttpUrl should reject ${String(bad)}`);
    }
    assert.equal(safeExternalHttpUrl("#frag"), null);
    assert.equal(safeExternalHttpUrl("/relative"), null);
    assert.equal(safeExternalHttpUrl("https://docs.example.org/pricing"), "https://docs.example.org/pricing");
  });

  it("fails closed in sanitizeMarkdownHtml when DOMPurify is unavailable", () => {
    const prev = globalThis.DOMPurify;
    try {
      delete globalThis.DOMPurify;
      const out = sanitizeMod.sanitizeMarkdownHtml('<img src=x onerror="alert(1)"><script>x</script>');
      assert.equal(out.includes("<script>"), false);
      assert.equal(out.includes("<img"), false);
      assert.ok(out.includes("&lt;img") && out.includes("&lt;script&gt;"));
    } finally {
      if (prev !== undefined) globalThis.DOMPurify = prev;
    }
  });
});
