import assert from "node:assert/strict";
import { describe, it } from "node:test";
import * as tree from "../src/files/tree.ts";

describe("files/tree directory tree and classification", () => {
  it("compacts single-child directory chains, rolls up counts, and sorts naturally", () => {
    const files = [
      { name: "README.md", bytes: 100 },
      { name: "src/iter_pts/core/stokes.py", bytes: 420, change: "modified" },
      { name: "src/iter_pts/core/mueller.py", bytes: 310 },
      { name: "figures/fig10_pareto.png", bytes: 2048 },
      { name: "figures/fig2_stop.png", bytes: 1024, change: "created" },
      { name: "figures/fig1_matrix.png", bytes: 1024 },
    ];
    const root = tree.buildDirectoryTree(files);
    assert.equal(root.totalFiles, 6);
    assert.equal(root.editedCount, 2);
    assert.deepEqual(
      root.files.map((f) => f.name),
      ["README.md"],
    );
    assert.deepEqual(
      root.dirs.map((d) => [d.name, d.path, d.totalFiles, d.editedCount]),
      [
        ["figures", "figures", 3, 1],
        ["src/iter_pts/core", "src/iter_pts/core", 2, 1],
      ],
    );
    assert.deepEqual(
      root.dirs[0].files.map((f) => f.name),
      ["figures/fig1_matrix.png", "figures/fig2_stop.png", "figures/fig10_pareto.png"],
    );
  });

  it("uses auto tree for >=6 nested files, stays flat for small sets, and auto-flattens on filters", () => {
    const smallNested = [
      { name: "research/RESULTS.md" },
      { name: "research/imported/synthesis.json" },
      { name: "experiments/exp_001/workspace/result.json" },
    ];
    assert.equal(
      tree.shouldUseDirectoryTree(smallNested, {
        viewMode: "auto",
        searchQuery: "",
        filterMode: "all",
        kindFilter: "all",
      }),
      false,
    );
    assert.equal(
      tree.shouldUseDirectoryTree(smallNested, {
        viewMode: "tree",
        searchQuery: "",
        filterMode: "all",
        kindFilter: "all",
      }),
      true,
    );

    const largeNested = Array.from({ length: 8 }, (_, idx) => ({
      name: idx < 4 ? `results/run_${idx}.json` : `figures/fig_${idx}.png`,
    }));
    assert.equal(
      tree.shouldUseDirectoryTree(largeNested, {
        viewMode: "auto",
        searchQuery: "",
        filterMode: "all",
        kindFilter: "all",
      }),
      true,
    );
    assert.equal(
      tree.shouldUseDirectoryTree(largeNested, {
        viewMode: "auto",
        searchQuery: "fig",
        filterMode: "all",
        kindFilter: "all",
      }),
      false,
    );
    assert.equal(
      tree.shouldUseDirectoryTree(largeNested, {
        viewMode: "auto",
        searchQuery: "",
        filterMode: "edited",
        kindFilter: "all",
      }),
      false,
    );
    assert.equal(
      tree.shouldUseDirectoryTree(largeNested, {
        viewMode: "auto",
        searchQuery: "",
        filterMode: "all",
        kindFilter: "figures",
      }),
      false,
    );
  });

  it("opens deliverable, edited, and active folders while collapsing bulky folders on large projects", () => {
    const largeFiles = [
      { name: "report/paper.tex" },
      { name: "report/paper.pdf" },
      { name: "figures/fig1.png" },
      { name: "lean/Cert.lean" },
      ...Array.from({ length: 14 }, (_, i) => ({ name: `results/case_${i}.json` })),
      { name: "src/solver.py", change: "modified" },
      { name: "benchmarks/run.py" },
    ];
    const root = tree.buildDirectoryTree(largeFiles);
    const byName = new Map(root.dirs.map((d) => [d.name, d]));
    const check = (name, activeFilePath = null) =>
      tree.defaultFolderOpen(byName.get(name), {
        rootTotalFiles: root.totalFiles,
        depth: 0,
        activeFilePath,
      });

    assert.equal(check("report"), true);
    assert.equal(check("figures"), true);
    assert.equal(check("lean"), true);
    assert.equal(check("src"), true, "folder with edited file opens by default");
    assert.equal(check("results"), false, "bulky results folder folds by default");
    assert.equal(check("benchmarks"), false, "non-priority folder folds on large project");
    assert.equal(
      check("results", "results/case_3.json"),
      true,
      "folder containing active file opens automatically",
    );
  });

  it("classifies file kinds and maps icons cleanly", () => {
    const kinds = tree.countFileKinds([
      { name: "report/paper.tex" },
      { name: "report/paper.pdf" },
      { name: "figures/fig1.png" },
      { name: "lean/IterPtsCert.lean" },
      { name: "src/model.py" },
      { name: "results/summary.json" },
      { name: "notes.bin" },
    ]);
    assert.deepEqual(kinds, { docs: 2, figures: 1, code: 2, data: 1, other: 1 });
    assert.equal(tree.fileKindIcon("report/paper.tex"), "file-text");
    assert.equal(tree.fileKindIcon("figures/fig1.png"), "image");
    assert.equal(tree.fileKindIcon("lean/IterPtsCert.lean"), "code");
    assert.equal(tree.fileKindIcon("results/summary.json"), "database");
    assert.equal(tree.fileKindIcon("notes.bin"), "file");
  });
});
