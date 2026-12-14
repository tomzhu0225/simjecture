import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { runInNewContext } from "node:vm";
import { sanitizeStreamingTail, splitStreamingMarkdown } from "../src/widgets/stream-markdown.ts";
import { createWorkspaceRich } from "../src/widgets/workspace-rich.ts";

describe("stream-markdown block splitting and tail sanitization", () => {
  it("splits completed top-level paragraphs into stable blocks and keeps the active paragraph as tail", () => {
    const out = splitStreamingMarkdown("# Results\n\nFirst paragraph.\n\nSecond still streaming");
    assert.deepEqual(out.stable, ["# Results", "First paragraph."]);
    assert.equal(out.tail, "Second still streaming");
    assert.equal(out.unclosedFence, null);
  });

  it("never splits on blank lines inside fenced code blocks or multi-line display math", () => {
    const src = [
      "Intro paragraph.",
      "",
      "```python",
      "def f(x):",
      "",
      "    return x * x",
      "```",
      "",
      "$$",
      "E = mc^2",
      "",
      "+ p^2 c^2",
      "$$",
      "",
      "Still typing...",
    ].join("\n");
    const out = splitStreamingMarkdown(src);
    assert.equal(out.stable.length, 3);
    assert.equal(out.stable[0], "Intro paragraph.");
    assert.ok(out.stable[1].startsWith("```python") && out.stable[1].endsWith("```"));
    assert.ok(out.stable[2].startsWith("$$") && out.stable[2].endsWith("$$"));
    assert.equal(out.tail, "Still typing...");
    assert.equal(out.unclosedFence, null);
  });

  it("detects an unclosed trailing code fence and sanitizes its language tag", () => {
    const out = splitStreamingMarkdown("Summary:\n\n```python!!bad\ndef run():\n\n    pass");
    assert.deepEqual(out.stable, ["Summary:"]);
    assert.deepEqual(out.unclosedFence, {
      marker: "```",
      lang: "pythonbad",
      body: "def run():\n\n    pass",
    });
  });

  it("does not misclassify inline backtick spans as unclosed fences and closes mid-block fences in tail", () => {
    const inline = splitStreamingMarkdown("Use ```code``` inline right now");
    assert.equal(inline.unclosedFence, null);
    assert.equal(sanitizeStreamingTail("Use ```code``` inline right now"), "Use ```code``` inline right now");

    const midBlock = "Lead line\n~~~bash\necho hi";
    assert.equal(sanitizeStreamingTail(midBlock), "Lead line\n~~~bash\necho hi\n~~~");
  });

  it("keeps unclosed display math intact in tail without splitting on internal blank lines", () => {
    const out = splitStreamingMarkdown("Eq:\n\n\\[\n\\int_0^1 x\\,dx\n\n= 1/2");
    assert.deepEqual(out.stable, ["Eq:"]);
    assert.ok(out.tail.startsWith("\\["));
    assert.equal(out.unclosedFence, null);
  });
});

class FakeEl {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.className = "";
    this.children = [];
    this.parentElement = null;
    this._text = "";
    this.attributes = new Map();
    const self = this;
    this.classList = {
      add(...names) {
        const set = new Set(self.className.split(/\s+/).filter(Boolean));
        for (const n of names) set.add(n);
        self.className = [...set].join(" ");
      },
      remove(...names) {
        const set = new Set(self.className.split(/\s+/).filter(Boolean));
        for (const n of names) set.delete(n);
        self.className = [...set].join(" ");
      },
      contains(name) {
        return self.className.split(/\s+/).includes(name);
      },
    };
  }
  get childNodes() {
    return this.children;
  }
  get textContent() {
    if (this.children.length) return this.children.map((c) => c.textContent).join("");
    return this._text;
  }
  set textContent(v) {
    this.children = [];
    this._text = String(v ?? "");
  }
  append(...nodes) {
    for (const n of nodes) {
      if (n.parentElement) n.remove();
      n.parentElement = this;
      this.children.push(n);
    }
  }
  insertBefore(node, ref) {
    if (node.parentElement) node.remove();
    node.parentElement = this;
    const idx = ref ? this.children.indexOf(ref) : -1;
    if (idx === -1) this.children.push(node);
    else this.children.splice(idx, 0, node);
  }
  before(node) {
    if (this.parentElement) this.parentElement.insertBefore(node, this);
  }
  replaceChildren(...nodes) {
    for (const c of this.children) c.parentElement = null;
    this.children = [];
    this._text = "";
    this.append(...nodes);
  }
  remove() {
    if (!this.parentElement) return;
    const idx = this.parentElement.children.indexOf(this);
    if (idx >= 0) this.parentElement.children.splice(idx, 1);
    this.parentElement = null;
  }
  contains(node) {
    if (node === this) return true;
    return this.children.some((c) => c.contains(node));
  }
  querySelector(sel) {
    return this.querySelectorAll(sel)[0] || null;
  }
  querySelectorAll(sel) {
    const out = [];
    const wantTag = sel.replace(/\[.*\]$/, "").toUpperCase();
    const walk = (n) => {
      for (const c of n.children) {
        if (c.tagName === wantTag) out.push(c);
        walk(c);
      }
    };
    walk(this);
    return out;
  }
  getAttribute(k) {
    return this.attributes.get(k) ?? null;
  }
  setAttribute(k, v) {
    this.attributes.set(k, String(v));
  }
  removeAttribute(k) {
    this.attributes.delete(k);
  }
  closest() {
    return null;
  }
}

describe("WorkspaceRich.renderStreaming DOM memoization", () => {
  it("keeps a partial report link responsive and resolves it when the destination closes", () => {
    const prevWindow = globalThis.window;
    const prevDocument = globalThis.document;
    globalThis.document = { createElement: (tag) => new FakeEl(tag) };
    globalThis.window = {
      SimjectureMarkdown: {
        render(target, source) {
          target.textContent = source;
        },
      },
    };

    try {
      const rich = createWorkspaceRich();
      const target = new FakeEl("div");
      const project = { id: "example" };
      const partial = "[Report](research/temperature/comparison/results";
      // A normal test timeout cannot interrupt a synchronous render.
      runInNewContext("rich.renderStreaming(target, partial, project)", {
        rich, target, partial, project,
      }, { timeout: 1000 });
      assert.equal(target.textContent, partial);

      rich.renderStreaming(target, partial + "(final).md)", project);
      assert.equal(
        target.textContent,
        "[Report](/api/workspace/file?id=example&path=research%2Ftemperature%2Fcomparison%2Fresults%28final%29.md)",
      );
    } finally {
      globalThis.window = prevWindow;
      globalThis.document = prevDocument;
    }
  });

  it("freezes completed blocks, patches streaming code fences in place, and highlights on close", () => {
    const prevWindow = globalThis.window;
    const prevDocument = globalThis.document;
    const prevI18n = globalThis.SimjectureI18n;

    let renderCalls = 0;
    let highlightCalls = 0;
    const fakeDocument = { createElement: (tag) => new FakeEl(tag) };
    const fakeWindow = {
      SimjectureMarkdown: {
        render(target, src) {
          renderCalls += 1;
          target.classList.add("markdown-body");
          if (src.startsWith("```")) {
            const lines = src.split("\n");
            const lang = lines[0].slice(3).trim();
            const pre = new FakeEl("pre");
            const code = new FakeEl("code");
            if (lang) code.className = `language-${lang}`;
            code.textContent = lines.slice(1, -1).join("\n");
            pre.append(code);
            target.replaceChildren(pre);
          } else {
            const p = new FakeEl("p");
            p.textContent = src;
            target.replaceChildren(p);
          }
          return target;
        },
      },
      hljs: {
        getLanguage: (lang) => lang === "python",
        highlightElement: () => {
          highlightCalls += 1;
        },
      },
    };
    globalThis.document = fakeDocument;
    globalThis.window = fakeWindow;
    globalThis.SimjectureI18n = {
      bindText: (el, fn) => {
        el.textContent = fn();
      },
      attribute: () => {},
      t: (k) => k,
      text: (el, k) => {
        el.textContent = k;
        return el;
      },
      content: (el, v) => {
        el.textContent = String(v ?? "");
      },
    };

    try {
      const rich = createWorkspaceRich();
      const target = new FakeEl("div");
      const proj = { id: "p-1", files: [], studies: [], simulations: [] };

      // 1) Paragraph 1 + unclosed python fence streaming.
      rich.renderStreaming(target, "Intro paragraph.\n\n```python\nx = 1", proj);
      assert.equal(target.children.length, 2);
      const stable0 = target.children[0];
      assert.equal(stable0.className, "stream-block");
      const tailNode = target.children[1];
      assert.equal(tailNode.className, "stream-tail");
      const codeEl = tailNode.querySelector("code");
      assert.equal(codeEl.textContent, "x = 1");
      assert.equal(highlightCalls, 0, "must not highlight while code fence is still open");
      const callsAfterFirst = renderCalls;

      // 2) More tokens inside the SAME unclosed code fence -> zero Markdown re-renders, exact same nodes!
      rich.renderStreaming(target, "Intro paragraph.\n\n```python\nx = 1\ny = 2", proj);
      assert.equal(target.children[0], stable0, "completed block DOM node must be frozen");
      assert.equal(target.children[1].querySelector("code"), codeEl, "streaming code node must be patched in place");
      assert.equal(codeEl.textContent, "x = 1\ny = 2");
      assert.equal(renderCalls, callsAfterFirst, "unclosed fence delta must skip marked/DOMPurify");
      assert.equal(highlightCalls, 0);

      // 3) Fence closes + trailing blank line -> promotes code block to stable & highlights ONCE!
      rich.renderStreaming(target, "Intro paragraph.\n\n```python\nx = 1\ny = 2\n```\n\nDone.", proj);
      assert.equal(target.children[0], stable0, "earlier stable block still untouched");
      assert.equal(target.children.length, 3);
      assert.equal(target.children[1].className, "stream-block");
      assert.equal(highlightCalls, 1, "completed code block should highlight once");
      assert.equal(target.children[2].textContent, "Done.");

      // 4) Finalize with render() -> clears streaming cache cleanly.
      rich.render(target, "Final answer.", proj);
      assert.equal(target.textContent, "Final answer.");
    } finally {
      globalThis.window = prevWindow;
      globalThis.document = prevDocument;
      globalThis.SimjectureI18n = prevI18n;
    }
  });
});
