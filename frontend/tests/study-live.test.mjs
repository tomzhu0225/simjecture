import assert from "node:assert/strict";
import { mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { before, describe, it } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { buildSync } from "esbuild";

const here = dirname(fileURLToPath(import.meta.url));
const frontendRoot = resolve(here, "..");
const outDir = resolve(frontendRoot, "dist-test");

let stateMod;
let timelineMod;
let mountMod;

before(async () => {
  mkdirSync(outDir, { recursive: true });
  buildSync({
    entryPoints: [
      resolve(frontendRoot, "src/study-live/state.ts"),
      resolve(frontendRoot, "src/study-live/timeline.ts"),
      resolve(frontendRoot, "src/study-live/mount.ts"),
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
  [stateMod, timelineMod, mountMod] = await Promise.all([
    load("study-live/state.mjs"),
    load("study-live/timeline.mjs"),
    load("study-live/mount.mjs"),
  ]);
});

describe("ACTIVE_STUDY_STATUSES and path/preview helpers", () => {
  it("recognizes backend initialized status instead of nonexistent initializing", () => {
    assert.equal(stateMod.ACTIVE_STUDY_STATUSES.has("initialized"), true);
    assert.equal(stateMod.ACTIVE_STUDY_STATUSES.has("initializing"), false);
    assert.equal(stateMod.isActiveStudyStatus("initialized"), true);
    assert.equal(stateMod.isActiveStudyStatus("running"), true);
    assert.equal(stateMod.isActiveStudyStatus("stopping"), true);
    assert.equal(stateMod.isTerminalStudyStatus("completed_with_issues"), true);
    assert.equal(stateMod.isTerminalStudyStatus("budget_exhausted"), true);
  });

  it("rejects .pid files in inline study viewer and preserves underscores in markdown previews", () => {
    assert.equal(stateMod.isInlineViewableStudyPath("research/RESULTS.md"), true);
    assert.equal(stateMod.isInlineViewableStudyPath("experiments/exp_1/workspace/result.json"), true);
    assert.equal(stateMod.isInlineViewableStudyPath("swarm_results/sw_1/w_1/plan.json"), true);
    assert.equal(stateMod.isInlineViewableStudyPath("workspace/run.pid"), false);
    assert.equal(stateMod.isInlineViewableStudyPath("experiments/exp_1/workspace/worker.PID"), false);

    const preview = stateMod.summarizeMarkdownPreview(
      "Check **STUDY_LEDGER.md** with *plasma_beta_max* and T_e > 0.",
    );
    assert.equal(preview, "Check STUDY_LEDGER.md with plasma_beta_max and T_e > 0.");
  });
});

describe("director decision, runs pack, and swarm pack status classification", () => {
  it("maps director decision === finish to finish badge and ui.finished-3", () => {
    assert.deepEqual(timelineMod.resolveDirectorDecision("finish"), {
      status: "finish",
      key: "ui.finished-3",
    });
    assert.deepEqual(timelineMod.resolveDirectorDecision("replan"), {
      status: "replan",
      key: "ui.stop-replan",
    });
    assert.deepEqual(timelineMod.resolveDirectorDecision("continue"), {
      status: "continue",
      key: "ui.continue-strategy",
    });
  });

  it("classifies queued and stopped multi-run packs without marking them completed", () => {
    const queuedPack = timelineMod.classifyRunsPack([
      { id: "e1", status: "queued", data: { status: "queued" } },
      { id: "e2", status: "waiting_deps", data: { status: "waiting_deps" } },
    ]);
    assert.equal(queuedPack.badgeStatus, "queued");

    const stoppedPack = timelineMod.classifyRunsPack([
      { id: "e1", status: "cancelled", data: { status: "cancelled" } },
      { id: "e2", status: "completed", data: { status: "completed" } },
    ]);
    assert.equal(stoppedPack.badgeStatus, "stopped");

    const donePack = timelineMod.classifyRunsPack([
      { id: "e1", status: "completed", data: { status: "completed" } },
      { id: "e2", status: "completed", data: { status: "completed" } },
    ]);
    assert.equal(donePack.badgeStatus, "completed");
  });

  it("computes swarm stats with members fallback and styles stopped or incomplete swarms accurately", () => {
    const stoppedStats = timelineMod.computeSwarmPackStats(null, [
      { id: "w1", status: "succeeded" },
      { id: "w2", status: "stopped" },
      { id: "w3", status: "cancelled" },
    ]);
    assert.equal(stoppedStats.total, 3);
    assert.equal(stoppedStats.done, 1);
    assert.equal(stoppedStats.stoppedCount, 2);
    assert.equal(stoppedStats.badgeStatus, "stopped");

    const partialStats = timelineMod.computeSwarmPackStats(
      { total: 4, succeeded: 2, active: 0, failed: 0 },
      [],
    );
    assert.equal(partialStats.badgeStatus, "partial");
  });
});

describe("composer target fallback when swarm workers finish", () => {
  it("falls back to swarm:<id>:all instead of silently hijacking to lead when swarm stays active", () => {
    const specs = [
      { value: "lead", key: "workspace.studyLive.targetLead", params: {} },
      { value: "swarm:sw_1:all", key: "workspace.studyLive.targetSwarmAll", params: {} },
      { value: "swarm:sw_1:analyst-2", key: "workspace.studyLive.targetSwarmWorker", params: { worker: "analyst-2" } },
    ];
    const res = timelineMod.resolveComposerTarget("swarm:sw_1:analyst-1", specs);
    assert.equal(res.target, "swarm:sw_1:all");
    assert.equal(res.fellBack, true);
    assert.equal(res.previousWorker, "analyst-1");
  });

  it("falls back to lead with fellBack notice only when the targeted swarm itself has ended", () => {
    const specs = [{ value: "lead", key: "workspace.studyLive.targetLead", params: {} }];
    const res = timelineMod.resolveComposerTarget("swarm:sw_1:analyst-1", specs);
    assert.equal(res.target, "lead");
    assert.equal(res.fellBack, true);
    assert.equal(res.previousWorker, "analyst-1");

    const unchanged = timelineMod.resolveComposerTarget("lead", specs);
    assert.equal(unchanged.target, "lead");
    assert.equal(unchanged.fellBack, false);
  });
});

describe("optimistic guidance dedup, timeline sorting, and swarm packing", () => {
  it("preserves repeated prompts with unique request_keys and expires stale unmatched entries", () => {
    const uiState = stateMod.getCampaignState("camp-opt-test");
    const nowMs = 1_700_000_100_000;
    uiState.optimisticGuidance = [
      {
        id: "opt:rk-new",
        kind: "guidance",
        timestamp: new Date(nowMs - 2000).toISOString(),
        status: "queued",
        title: "Continue",
        _optimistic: true,
        _optimisticAt: nowMs - 2000,
        data: { request_key: "rk-new", message: "Continue", created_at: (nowMs - 2000) / 1000 },
      },
      {
        id: "opt:rk-confirmed",
        kind: "guidance",
        timestamp: new Date(nowMs - 1000).toISOString(),
        status: "queued",
        title: "Check CFL",
        _optimistic: true,
        _optimisticAt: nowMs - 1000,
        data: { request_key: "rk-confirmed", message: "Check CFL", created_at: (nowMs - 1000) / 1000 },
      },
      {
        id: "opt:rk-expired",
        kind: "guidance",
        timestamp: new Date(nowMs - 90_000).toISOString(),
        status: "queued",
        title: "Old unmatched",
        _optimistic: true,
        _optimisticAt: nowMs - 90_000,
        data: { request_key: "rk-expired", message: "Old unmatched", created_at: (nowMs - 90_000) / 1000 },
      },
    ];
    const items = timelineMod.collectTimelineItems(
      {
        steering: [
          { id: "g1", request_key: "rk-old", message: "Continue", created_at: (nowMs - 30_000) / 1000 },
          { id: "g2", request_key: "rk-confirmed", message: "Check CFL", created_at: (nowMs - 500) / 1000 },
        ],
      },
      uiState,
      false,
      nowMs,
    );
    assert.deepEqual(
      uiState.optimisticGuidance.map((x) => x.data.request_key),
      ["rk-new"],
    );
    assert.ok(items.some((it) => it.id === "opt:rk-new"));
  });

  it("keeps untagged swarm_import separate from tagged swarm lifecycle events", () => {
    const packs = timelineMod.packTimelineItems([
      { id: "imp:1", kind: "swarm_import", data: { artifact: "a.json" } },
      { id: "sw:1", kind: "swarm_event", data: { swarm_id: "sw_1" } },
    ]);
    assert.equal(packs.length, 2);
    assert.equal(packs[0].swarmId, null);
    assert.equal(packs[1].swarmId, "sw_1");
  });
});

describe("consoleCache destroy() cleanup and terminal revalidation", () => {
  it("aborts in-flight console fetches and deletes loading entries on destroy cleanup", () => {
    const uiState = stateMod.getCampaignState("camp-console-cleanup");
    const controller = new AbortController();
    uiState.consoleCache.set("exp_loading", {
      loading: true,
      data: null,
      error: null,
      seq: 1,
      controller,
    });
    uiState.consoleCache.set("exp_done", {
      loading: false,
      data: { stdout: "ok\n" },
      error: null,
      status: "completed",
      seq: 2,
      controller: null,
    });

    const genBefore = uiState.consoleGen;
    stateMod.cleanupCampaignConsoleCache(uiState);
    assert.equal(uiState.consoleGen, genBefore + 1);
    assert.equal(controller.signal.aborted, true);
    assert.equal(uiState.consoleCache.has("exp_loading"), false);
    assert.equal(uiState.consoleCache.has("exp_done"), true);
  });

  it("revalidates cached console when an experiment transitions from running to completed", () => {
    const runningEntry = {
      loading: false,
      data: { stdout: "partial\n" },
      error: null,
      status: "running",
      finishedAt: null,
      seq: 1,
      controller: null,
    };
    assert.equal(
      stateMod.needsConsoleRevalidation(runningEntry, { id: "e1", status: "running", finished_at: null }),
      false,
    );
    assert.equal(
      stateMod.needsConsoleRevalidation(runningEntry, { id: "e1", status: "completed", finished_at: 12345 }),
      true,
    );
  });
});

describe("per-slot structural fingerprints and inactive tab skipping", () => {
  it("skips rebuilds on inactive tabs while marking dirty, and skips unchanged active tabs", () => {
    assert.deepEqual(mountMod.shouldSkipSlotRender("sig-2", "sig-1", false, true, false), {
      skip: true,
      markDirty: true,
    });
    assert.deepEqual(mountMod.shouldSkipSlotRender("sig-1", "sig-1", false, true, false), {
      skip: true,
      markDirty: false,
    });
    assert.deepEqual(mountMod.shouldSkipSlotRender("sig-1", "sig-1", true, true, false), {
      skip: true,
      markDirty: false,
    });
    assert.deepEqual(mountMod.shouldSkipSlotRender("sig-1", "sig-1", true, true, true), {
      skip: false,
      markDirty: false,
    });
    assert.deepEqual(mountMod.shouldSkipSlotRender("sig-2", "sig-1", true, true, false), {
      skip: false,
      markDirty: false,
    });
  });

  it("detects middle edits in 100 KB markdown results via computeResultsSig", () => {
    const head = "A".repeat(50_000);
    const tail = "B".repeat(50_000);
    const sig1 = stateMod.computeResultsSig("camp-1", `${head}X${tail}`);
    const sig2 = stateMod.computeResultsSig("camp-1", `${head}Y${tail}`);
    assert.notEqual(sig1, sig2);
  });
});
