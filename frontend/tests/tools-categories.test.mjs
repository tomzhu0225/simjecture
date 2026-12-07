import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  TOOL_CATEGORY_ORDER,
  compareToolCategories,
  groupToolsByCategory,
  syncCategoryDividers,
} from "../src/workspace/tools-categories.ts";

function makeDivider(category) {
  const classes = new Set();
  const badge = { text: "0" };
  return {
    hidden: false,
    dataset: { toolCategoryHeader: category },
    classes,
    badge,
    classList: {
      toggle(token, force) {
        if (force === undefined) {
          if (classes.has(token)) classes.delete(token);
          else classes.add(token);
        } else if (force) {
          classes.add(token);
        } else {
          classes.delete(token);
        }
      },
    },
    querySelector(selector) {
      return selector === ".tool-category-count" ? badge : null;
    },
  };
}

describe("tools-categories", () => {
  it("orders known App Store categories canonically and sorts custom categories after", () => {
    const shuffled = [
      "Connected tools",
      "Zebra lab",
      "Materials & radiation",
      "Alpha lab",
      "Plasma & MHD",
      "CAD & simulation",
      "Analysis & data",
      "Fluid dynamics",
      "Workflow assistance",
    ];
    assert.deepEqual(shuffled.sort(compareToolCategories), [
      ...TOOL_CATEGORY_ORDER,
      "Alpha lab",
      "Zebra lab",
    ]);
  });

  it("groups tools by category while preserving order inside each shelf", () => {
    const tools = [
      { id: "gmsh", category: "CAD & simulation" },
      { id: "solps", category: "Plasma & MHD" },
      { id: "elmer", category: "CAD & simulation" },
      { id: "jorek", category: "Plasma & MHD" },
      { id: "warp-lbm", category: "Fluid dynamics" },
    ];
    const grouped = groupToolsByCategory(tools, (item) => item.category);
    assert.deepEqual(
      grouped.map((g) => [g.category, g.items.map((item) => item.id)]),
      [
        ["Plasma & MHD", ["solps", "jorek"]],
        ["Fluid dynamics", ["warp-lbm"]],
        ["CAD & simulation", ["gmsh", "elmer"]],
      ],
    );
  });

  it("hides empty category dividers and marks only the first visible divider", () => {
    const dividers = [
      makeDivider("Plasma & MHD"),
      makeDivider("Fluid dynamics"),
      makeDivider("Materials & radiation"),
    ];
    const grid = { querySelectorAll: () => dividers };
    const setBadge = (badge, count) => {
      badge.text = String(count);
    };

    syncCategoryDividers(
      grid,
      new Map([
        ["Fluid dynamics", 2],
        ["Materials & radiation", 5],
      ]),
      setBadge,
    );

    assert.equal(dividers[0].hidden, true);
    assert.equal(dividers[0].classes.has("is-first-visible"), false);
    assert.equal(dividers[0].badge.text, "0");

    assert.equal(dividers[1].hidden, false);
    assert.equal(dividers[1].classes.has("is-first-visible"), true);
    assert.equal(dividers[1].badge.text, "2");

    assert.equal(dividers[2].hidden, false);
    assert.equal(dividers[2].classes.has("is-first-visible"), false);
    assert.equal(dividers[2].badge.text, "5");
  });
});
