import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  attachWritingSplitResizer,
  clampSplitRatio,
  WRITING_SPLIT_RATIO_KEY,
} from "../src/writing/split-resizer.ts";

class FakeNode {
  tagName;
  className = "";
  title = "";
  attrs = new Map();
  styles = new Map();
  listeners = new Map();
  classes = new Set();
  rect = { left: 100, width: 1000 };
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
  }
  get style() {
    return {
      setProperty: (k, v) => this.styles.set(k, v),
      getPropertyValue: (k) => this.styles.get(k) || "",
    };
  }
  get classList() {
    return {
      add: (c) => this.classes.add(c),
      remove: (c) => this.classes.delete(c),
      contains: (c) => this.classes.has(c),
    };
  }
  setAttribute(k, v) { this.attrs.set(k, String(v)); }
  getAttribute(k) { return this.attrs.get(k) ?? null; }
  getBoundingClientRect() { return this.rect; }
  addEventListener(type, fn) {
    const list = this.listeners.get(type) || [];
    list.push(fn);
    this.listeners.set(type, list);
  }
  removeEventListener(type, fn) {
    const list = this.listeners.get(type) || [];
    this.listeners.set(type, list.filter((f) => f !== fn));
  }
  dispatch(type, event) {
    for (const fn of [...(this.listeners.get(type) || [])]) fn(event);
  }
}

describe("writing split-pane resizer", () => {
  it("drags, clamps 20%-80%, persists ratio, supports keyboard and dblclick reset", () => {
    const storage = new Map();
    const winListeners = new Map();
    const prev = {
      document: globalThis.document,
      window: globalThis.window,
      localStorage: globalThis.localStorage,
      SimjectureI18n: globalThis.SimjectureI18n,
    };
    const body = new FakeNode("body");
    globalThis.SimjectureI18n = { t: (k) => k };
    globalThis.document = {
      body,
      createElement: (tag) => new FakeNode(tag),
    };
    globalThis.window = {
      addEventListener: (t, fn) => {
        const list = winListeners.get(t) || [];
        list.push(fn);
        winListeners.set(t, list);
      },
      removeEventListener: (t, fn) => {
        winListeners.set(t, (winListeners.get(t) || []).filter((f) => f !== fn));
      },
    };
    globalThis.localStorage = {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
    };
    try {
      assert.equal(clampSplitRatio(5), 20);
      assert.equal(clampSplitRatio(95), 80);
      const grid = new FakeNode("div");
      const resizer = attachWritingSplitResizer(grid);
      assert.equal(resizer.getAttribute("role"), "separator");
      assert.equal(grid.style.getPropertyValue("--writing-split-ratio"), "50%");

      resizer.dispatch("pointerdown", { button: 0, pointerId: 1, preventDefault() {} });
      assert.equal(resizer.classList.contains("is-dragging"), true);
      for (const fn of [...(winListeners.get("pointermove") || [])]) {
        fn({ pointerId: 1, clientX: 740 });
      }
      assert.equal(grid.style.getPropertyValue("--writing-split-ratio"), "64%");
      for (const fn of [...(winListeners.get("pointerup") || [])]) {
        fn({ pointerId: 1 });
      }
      assert.equal(storage.get(WRITING_SPLIT_RATIO_KEY), "64");

      resizer.dispatch("keydown", { key: "ArrowLeft", shiftKey: true, preventDefault() {} });
      assert.equal(grid.style.getPropertyValue("--writing-split-ratio"), "59%");
      resizer.dispatch("dblclick", {});
      assert.equal(grid.style.getPropertyValue("--writing-split-ratio"), "50%");
    } finally {
      globalThis.document = prev.document;
      globalThis.window = prev.window;
      globalThis.localStorage = prev.localStorage;
      globalThis.SimjectureI18n = prev.SimjectureI18n;
    }
  });
});
