import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { before, describe, it } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { buildSync } from "esbuild";

const here = dirname(fileURLToPath(import.meta.url));
const frontendRoot = resolve(here, "..");
const outDir = resolve(frontendRoot, "dist-test");

let uuidMod;
let pollerMod;
let apiMod;
let iconsMod;
let markdownMod;
let formatMod;
let urlMod;
let rootsMod;
let swarmMod;

before(async () => {
  mkdirSync(outDir, { recursive: true });
  buildSync({
    entryPoints: [
      resolve(frontendRoot, "src/shared/uuid.ts"),
      resolve(frontendRoot, "src/shared/poller.ts"),
      resolve(frontendRoot, "src/shared/api.ts"),
      resolve(frontendRoot, "src/shared/icons.ts"),
      resolve(frontendRoot, "src/shared/format.ts"),
      resolve(frontendRoot, "src/shared/url.ts"),
      resolve(frontendRoot, "src/shared/roots.ts"),
      resolve(frontendRoot, "src/shared/swarm-model.ts"),
      resolve(frontendRoot, "src/widgets/markdown.ts"),
    ],
    outdir: outDir,
    outbase: resolve(frontendRoot, "src"),
    bundle: true,
    format: "esm",
    target: "node22",
    platform: "neutral",
    mainFields: ["module", "main"],
    outExtension: { ".js": ".mjs" },
  });

  const load = (rel) => import(pathToFileURL(resolve(outDir, rel)).href);
  [uuidMod, pollerMod, apiMod, iconsMod, formatMod, urlMod, rootsMod, swarmMod, markdownMod] =
    await Promise.all([
      load("shared/uuid.mjs"),
      load("shared/poller.mjs"),
      load("shared/api.mjs"),
      load("shared/icons.mjs"),
      load("shared/format.mjs"),
      load("shared/url.mjs"),
      load("shared/roots.mjs"),
      load("shared/swarm-model.mjs"),
      load("widgets/markdown.mjs"),
    ]);
});

const UUID_V4_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

describe("createRequestKey", () => {
  it("generates unique RFC 4122 UUIDv4 strings across secure and LAN HTTP fallbacks", () => {
    const a = uuidMod.createRequestKey();
    const b = uuidMod.createRequestKey();
    assert.match(a, UUID_V4_RE);
    assert.match(b, UUID_V4_RE);
    assert.notEqual(a, b);

    const origDescriptor = Object.getOwnPropertyDescriptor(globalThis, "crypto");
    try {
      // Simulate non-secure LAN HTTP context where crypto.randomUUID is absent.
      Object.defineProperty(globalThis, "crypto", {
        configurable: true,
        value: {
          getRandomValues(arr) {
            for (let i = 0; i < arr.length; i += 1) arr[i] = (i * 37 + 11) & 0xff;
            return arr;
          },
        },
      });
      const lanKey = uuidMod.createRequestKey();
      assert.match(lanKey, UUID_V4_RE);

      // Simulate missing crypto entirely.
      Object.defineProperty(globalThis, "crypto", {
        configurable: true,
        value: undefined,
      });
      const fallbackKey = uuidMod.createRequestKey();
      assert.match(fallbackKey, UUID_V4_RE);
    } finally {
      if (origDescriptor) Object.defineProperty(globalThis, "crypto", origDescriptor);
    }
  });
});

describe("SmartPoller", () => {
  it("aborts superseded in-flight polls on triggerNow, tracks seq, and backs off on error", async () => {
    const signals = [];
    const seqs = [];
    let failNext = true;
    const errors = [];

    const poller = new pollerMod.SmartPoller({
      intervalMs: 60,
      maxBackoffMs: 240,
      onTick: async (signal, seq) => {
        signals.push(signal);
        seqs.push(seq);
        if (seq === 1) {
          await new Promise((resolve) => {
            signal.addEventListener("abort", resolve, { once: true });
            setTimeout(resolve, 400);
          });
          return;
        }
        if (failNext) {
          failNext = false;
          throw new Error("transient failure");
        }
      },
      onError: (err, count) => {
        errors.push({ message: err.message, count });
      },
    });

    try {
      const firstTick = poller.triggerNow();
      await new Promise((resolve) => setTimeout(resolve, 15));
      assert.equal(signals.length, 1);
      assert.equal(signals[0].aborted, false);

      // Explicit user trigger aborts tick #1 and advances seq to #2 (which fails).
      await poller.triggerNow();
      await firstTick;
      assert.equal(signals[0].aborted, true);
      assert.deepEqual(seqs, [1, 2]);
      assert.equal(errors.length, 1);
      assert.equal(poller.errorCount, 1);

      // Next explicit trigger succeeds and resets consecutive error count.
      await poller.triggerNow();
      assert.equal(poller.errorCount, 0);
      assert.equal(poller.currentSeq, 3);
    } finally {
      poller.dispose();
    }
  });
});

describe("ApiError and safe JSON apiRequest", () => {
  it("handles proxy HTML 502 responses without throwing SyntaxError", async () => {
    const htmlFetch = async () =>
      new Response("<html><body>502 Bad Gateway</body></html>", {
        status: 502,
        headers: { "Content-Type": "text/html" },
      });

    await assert.rejects(
      () => apiMod.apiRequest("projects", undefined, { fetchImpl: htmlFetch }),
      (err) => {
        assert.ok(err instanceof apiMod.ApiError);
        assert.equal(err.status, 502);
        assert.equal(err.data, null);
        assert.match(err.message, /502/);
        return true;
      },
    );
  });

  it("formats FastAPI 422 array detail and preserves workspace query on hosted 401 retry", async () => {
    const formatted = apiMod.formatFastApiDetail([
      { loc: ["body", "hours"], msg: "must be > 0" },
      { loc: ["body", "reason"], msg: "field required" },
    ]);
    assert.equal(formatted, "hours: must be > 0; reason: field required");

    const seenUrls = [];
    let attempt = 0;
    const mockFetch = async (url) => {
      seenUrls.push(String(url));
      attempt += 1;
      if (attempt === 1) {
        return new Response(JSON.stringify({ detail: "Auth required" }), { status: 401 });
      }
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    };

    const res = await apiMod.apiRequest("bootstrap", undefined, {
      hosted: true,
      space: "lab-team",
      fetchImpl: mockFetch,
      onUnauthorizedBootstrap: async () => "fresh-csrf-token",
    });
    assert.deepEqual(res, { ok: true });
    assert.deepEqual(seenUrls, [
      "/api/workspace/bootstrap?workspace=lab-team",
      "/api/workspace/bootstrap?workspace=lab-team",
    ]);
  });
});

describe("icons registry", () => {
  it("exposes at least 28 currentColor inline SVGs with zero external URLs", () => {
    assert.ok(iconsMod.ICON_NAMES.length >= 28);
    for (const name of [
      "menu",
      "plus",
      "settings",
      "monitor",
      "home",
      "library",
      "tools",
      "benchmarks",
      "server",
      "folder",
      "folder-open",
      "file",
      "lock",
      "close",
      "chevron-left",
      "chevron-right",
      "chevron-down",
      "expand",
      "collapse",
      "sun",
      "moon",
      "swarm",
      "terminal",
      "wave",
      "edit",
      "clock",
      "role-director",
      "role-agent",
    ]) {
      assert.equal(iconsMod.hasIcon(name), true, `missing icon ${name}`);
      const markup = iconsMod.iconMarkup(name, { size: 18, className: "test-icon" });
      assert.match(markup, /<svg[^>]+stroke="currentColor"[^>]+aria-hidden="true"/);
      assert.doesNotMatch(markup, /https?:\/\//i);
    }
  });
});

describe("markdown autoMath and currency safety", () => {
  it("avoids double-escaped Greek, braces multi-char subscripts, and rejects currency pairs", () => {
    assert.equal(markdownMod.asciiMathToLatex("theta_0"), "\\theta_0");
    assert.equal(markdownMod.asciiMathToLatex("alpha_max"), "\\alpha_{max}");
    assert.equal(
      markdownMod.asciiMathToLatex("0 <= theta_0 <= 1 rad"),
      "0 \\le \\theta_0 \\le 1 \\mathrm{rad}",
    );
    assert.equal(markdownMod.asciiMathToLatex("2*pi*sqrt(L/g)"), "2 \\pi \\sqrt{L/g}");

    const greekAuto = markdownMod.prepareMarkdown("Observe theta_0 and alpha_max.", {
      autoMath: true,
    });
    assert.equal(greekAuto, "Observe $\\theta_0$ and $\\alpha_{max}$.");
    assert.ok(!greekAuto.includes("\\\\theta_0"));

    const currencyAuto = markdownMod.prepareMarkdown(
      "Cost is $0.50 per run and $1.20 for theta_0, or $5-$10.",
      { autoMath: true },
    );
    assert.equal(currencyAuto, "Cost is $0.50 per run and $1.20 for $\\theta_0$, or $5-$10.");

    const preservedExisting = markdownMod.prepareMarkdown("Already $\\theta_0$ stays intact.", {
      autoMath: true,
    });
    assert.equal(preservedExisting, "Already $\\theta_0$ stays intact.");
  });
});

describe("formatBytes, url, roots, and swarm-model", () => {
  it("formats bytes up to GB, handles workspaceURL, allows .pid files, and maps initialized status", () => {
    assert.equal(formatMod.formatBytes(0), "0 B");
    assert.equal(formatMod.formatBytes(-10), "0 B");
    assert.equal(formatMod.formatBytes(512), "512 B");
    assert.equal(formatMod.formatBytes(1536), "1.5 KB");
    assert.equal(formatMod.formatBytes(2.5 * 1024 ** 2), "2.5 MB");
    assert.equal(formatMod.formatBytes(3.25 * 1024 ** 3), "3.25 GB");
    assert.equal(formatMod.formatDuration(125), "2m 5s");
    assert.equal(formatMod.truncateCJK("动力学研究测试", 6), "动力学\u2026");

    assert.equal(urlMod.workspaceURL("/api/workspace/projects", "personal"), "/api/workspace/projects");
    assert.equal(
      urlMod.workspaceURL("/api/workspace/projects", "team-alpha"),
      "/api/workspace/projects?workspace=team-alpha",
    );

    assert.equal(rootsMod.isAllowedViewerFile("run/worker.pid"), true);
    assert.equal(rootsMod.isAllowedViewerFile("../etc/passwd"), false);
    assert.equal(swarmMod.isActiveStudyStatus("initialized"), true);
    assert.equal(swarmMod.swarmFilterBucket({ status: "completed" }), "done");
    assert.equal(swarmMod.swarmFilterBucket({ status: "running" }), "active");
    assert.equal(swarmMod.swarmFilterBucket({ status: "failed" }), "failed");
  });
});
