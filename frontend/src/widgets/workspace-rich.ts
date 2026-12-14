import type { WorkspaceProject } from "../../types/api-workspace.d.ts";
import type { WorkspaceRichApi } from "../../types/window-bridge.d.ts";
import { COPY_FEEDBACK_MS, copyToClipboard } from "../shared/clipboard.ts";
import { sanitizeStreamingTail, splitStreamingMarkdown } from "./stream-markdown.ts";

interface StreamRenderState {
  projectId: string;
  stableSources: string[];
  stableNodes: HTMLElement[];
  tailNode: HTMLElement | null;
  tailCodeEl: HTMLElement | null;
  tailCodeLang: string | null;
  lastSource: string;
}

/* Rich conversation rendering uses the existing sanitizer and KaTeX plus highlight.js. */
export function createWorkspaceRich(): WorkspaceRichApi {
  const figureTypes = /\.(png|jpe?g|gif|webp|svg)$/i;
  const copyTimers = new WeakMap<HTMLButtonElement, ReturnType<typeof setTimeout>>();
  const streamStates = new WeakMap<HTMLElement, StreamRenderState>();

  function wrapWorkspaceURL(path: string): string {
    return typeof window.workspaceURL === "function" ? window.workspaceURL(path) : path;
  }

  function artifactURL(
    source: string | null | undefined,
    project?: WorkspaceProject | null,
    preview = false,
  ): string | null {
    if (!project || !source) return null;
    if (source.startsWith("/api/workspace/")) {
      let url: URL;
      try {
        url = new URL(source, location.origin);
      } catch {
        return null;
      }
      if (url.searchParams.get("id") !== project.id) return null;
      if (
        ![
          "/api/workspace/file",
          "/api/workspace/preview",
          "/api/workspace/simulation-file",
        ].includes(url.pathname)
      ) {
        return null;
      }
      if (preview) {
        if (url.pathname === "/api/workspace/file") url.pathname = "/api/workspace/preview";
        url.searchParams.set("preview", "1");
      }
      return wrapWorkspaceURL(url.pathname + url.search);
    }
    if (source.startsWith("study:")) {
      const slash = source.indexOf("/", 6);
      const campaign = source.slice(6, slash);
      const path = source.slice(slash + 1).split("?")[0];
      if (
        slash < 7 ||
        !path ||
        !project.studies?.some((s) => s.campaign === campaign) ||
        path.startsWith("/") ||
        path.split("/").includes("..")
      ) {
        return null;
      }
      const params = new URLSearchParams({ campaign, path });
      if (preview) params.set("preview", "1");
      return `/api/artifact?${params}`;
    }
    let path = source.split("?")[0];
    let simulation: string | null = null;
    if (source.startsWith("simulation:")) {
      const split = source.slice(11).indexOf("/");
      if (split < 1) return null;
      simulation = source.slice(11, 11 + split);
      path = source.slice(12 + split).split("?")[0];
      if (!path || !project.simulations?.some((j) => j.id === simulation)) return null;
    } else {
      if (project.files_directory && path.startsWith(project.files_directory + "/")) {
        path = path.slice(project.files_directory.length + 1);
      }
      path = path.replace(/^\.\//, "").replace(/^files\//, "");
      // The file index is capped; explicit local links can refer to later results.
      // The file endpoint checks containment and existence independently.
      if (!path || path.startsWith("#") || /^[a-z][a-z0-9+.-]*:/i.test(path)) return null;
    }
    if (path.startsWith("/") || path.split("/").includes("..")) return null;
    const params = new URLSearchParams({ id: project.id, path });
    if (simulation) params.set("simulation", simulation);
    if (preview) params.set("preview", "1");
    const url = `/api/workspace/${simulation ? "simulation-file" : preview ? "preview" : "file"}?${params}`;
    return wrapWorkspaceURL(url);
  }

  function figure(
    source: string,
    caption: string,
    project?: WorkspaceProject | null,
  ): HTMLElement | null {
    const cleanSource = source.split("?")[0];
    if (!figureTypes.test(cleanSource)) return null;
    const previewUrl = artifactURL(source, project, true);
    if (!previewUrl) return null;
    const fullUrl = artifactURL(source, project, false) || previewUrl;
    const node = document.createElement("figure");
    const link = document.createElement("a");
    const img = document.createElement("img");
    node.className = "chat-figure";
    img.src = previewUrl;
    SimjectureI18n.attribute(img, "alt", () => caption || SimjectureI18n.t("ui.research-figure"));
    img.loading = "lazy";
    link.href = fullUrl;
    link.target = "_blank";
    link.rel = "noopener";
    link.append(img);
    node.append(link);
    const label = document.createElement("figcaption");
    SimjectureI18n.content(label, caption || cleanSource.split("/").pop() || source);
    node.append(label);
    return node;
  }

  function renderInto(
    target: HTMLElement,
    text: unknown,
    project: WorkspaceProject | null | undefined,
    options: { highlightCode?: boolean } = {},
  ): void {
    const highlightCode = options.highlightCode !== false;
    const figureMap = new Map<string, HTMLElement>();
    const fallbackLabels = new Map<string, string>();
    // Consume one path character or balanced pair per iteration. A streamed
    // destination may still be missing its closing parenthesis.
    const source = String(text || "").replace(
      /```[\s\S]*?```|~~~[\s\S]*?~~~|`[^`\n]*`|(!?)\[([^\]]*)\]\(((?:[^\s()]|\([^\s()]*\))+)(?:\s+"[^"]*")?\)/g,
      (full: string, image: string, caption: string, path: string) => {
        if (!path) return full;
        if (!image) {
          const local = artifactURL(path, project, false);
          return local ? `[${caption}](${local})` : full;
        }
        const node = figure(path, caption, project);
        if (!node) {
          if (caption) return `[${caption}](${path})`;
          const marker = `SIMJECTUREFIGURELINK${fallbackLabels.size}PLACEHOLDER`;
          fallbackLabels.set(marker, "ui.figure");
          return `[${marker}](${path})`;
        }
        const marker = `SIMJECTUREFIGURE${figureMap.size}PLACEHOLDER`;
        figureMap.set(marker, node);
        return `\n\n${marker}\n\n`;
      },
    );
    window.SimjectureMarkdown.render(target, source);
    if (figureMap.size) {
      for (const p of target.querySelectorAll("p")) {
        const marker = (p.textContent || "").trim();
        const fig = figureMap.get(marker);
        if (fig) {
          p.replaceWith(fig);
          figureMap.delete(marker);
          if (!figureMap.size) break;
        }
      }
    }
    for (const link of target.querySelectorAll<HTMLAnchorElement>("a[href]")) {
      const key = fallbackLabels.get(link.textContent || "");
      if (key) SimjectureI18n.text(link, key);
      if (link.closest("figure.chat-figure")) continue;
      const raw = link.getAttribute("href") || "";
      const local = artifactURL(raw, project, false);
      if (local) {
        link.href = local;
        link.removeAttribute("target");
      } else if (raw.startsWith("#project=")) {
        link.removeAttribute("target");
      }
    }
    if (!highlightCode) {
      for (const pre of target.querySelectorAll("pre")) {
        pre.classList.add("streaming-code");
      }
      return;
    }
    for (const pre of target.querySelectorAll("pre")) {
      const code = pre.querySelector("code");
      if (!code) continue;
      const raw = code.textContent || "";
      const lang = (code.className.match(/language-([\w+-]+)/) || [])[1];
      if (lang && window.hljs?.getLanguage?.(lang)) {
        window.hljs.highlightElement(code);
      }
      const bar = document.createElement("div");
      bar.className = "code-toolbar";
      const languageEl = document.createElement("span");
      SimjectureI18n.bindText(languageEl, () => lang || SimjectureI18n.t("ui.code"));
      const copy = document.createElement("button");
      copy.type = "button";
      SimjectureI18n.bindText(copy, () => SimjectureI18n.t("ui.copy"));
      SimjectureI18n.attribute(copy, "aria-label", () => SimjectureI18n.t("ui.copy-code"));
      copy.onclick = async () => {
        const prevTimer = copyTimers.get(copy);
        if (prevTimer !== undefined) clearTimeout(prevTimer);
        const outcome = await copyToClipboard(raw, code);
        if (outcome === "copied") {
          SimjectureI18n.bindText(copy, () => SimjectureI18n.t("ui.copied"));
        } else {
          SimjectureI18n.bindText(copy, () => SimjectureI18n.t("ui.press-ctrl-c-to-copy"));
        }
        const nextTimer = setTimeout(() => {
          copyTimers.delete(copy);
          SimjectureI18n.bindText(copy, () => SimjectureI18n.t("ui.copy"));
        }, COPY_FEEDBACK_MS);
        copyTimers.set(copy, nextTimer);
      };
      bar.append(languageEl, copy);
      pre.before(bar);
      pre.classList.add("highlighted-code");
    }
  }

  function render(
    target: HTMLElement,
    text: unknown,
    project?: WorkspaceProject | null,
  ): void {
    streamStates.delete(target);
    renderInto(target, text, project, { highlightCode: true });
  }

  function renderStreaming(
    target: HTMLElement,
    text: unknown,
    project?: WorkspaceProject | null,
  ): void {
    const source = String(text ?? "");
    if (!window.SimjectureMarkdown?.render || typeof document === "undefined") {
      target.textContent = source;
      return;
    }
    const projectId = project?.id || "";
    let cache = streamStates.get(target);
    const targetCleared = Boolean(cache?.lastSource && target.childNodes.length === 0);
    if (!cache || cache.projectId !== projectId || targetCleared) {
      cache = {
        projectId,
        stableSources: [],
        stableNodes: [],
        tailNode: null,
        tailCodeEl: null,
        tailCodeLang: null,
        lastSource: "",
      };
      streamStates.set(target, cache);
      target.replaceChildren();
    } else if (cache.lastSource === source) {
      return;
    }

    target.classList.add("markdown-body");
    const split = splitStreamingMarkdown(source);

    // Keep longest unchanged prefix of already-rendered stable blocks untouched (zero flicker).
    let matchCount = 0;
    while (
      matchCount < cache.stableSources.length &&
      matchCount < split.stable.length &&
      cache.stableSources[matchCount] === split.stable[matchCount] &&
      cache.stableNodes[matchCount]?.parentElement === target
    ) {
      matchCount += 1;
    }

    for (let i = matchCount; i < cache.stableNodes.length; i += 1) {
      cache.stableNodes[i]?.remove();
    }
    cache.stableSources.length = matchCount;
    cache.stableNodes.length = matchCount;

    const anchor = cache.tailNode && cache.tailNode.parentElement === target ? cache.tailNode : null;
    for (let i = matchCount; i < split.stable.length; i += 1) {
      const block = document.createElement("div");
      block.className = "stream-block";
      renderInto(block, split.stable[i], project, { highlightCode: true });
      block.classList.remove("markdown-body");
      if (anchor) target.insertBefore(block, anchor);
      else target.append(block);
      cache.stableSources.push(split.stable[i]);
      cache.stableNodes.push(block);
    }

    if (!split.tail) {
      cache.tailNode?.remove();
      cache.tailNode = null;
      cache.tailCodeEl = null;
      cache.tailCodeLang = null;
      cache.lastSource = source;
      return;
    }

    if (!cache.tailNode || cache.tailNode.parentElement !== target) {
      const tail = document.createElement("div");
      tail.className = "stream-tail";
      target.append(tail);
      cache.tailNode = tail;
      cache.tailCodeEl = null;
      cache.tailCodeLang = null;
    }

    if (split.unclosedFence) {
      const lang = split.unclosedFence.lang;
      if (cache.tailCodeEl && cache.tailCodeLang === lang && cache.tailNode.contains(cache.tailCodeEl)) {
        cache.tailCodeEl.textContent = split.unclosedFence.body;
      } else {
        const pre = document.createElement("pre");
        pre.className = "streaming-code";
        const code = document.createElement("code");
        if (lang) code.className = `language-${lang}`;
        code.textContent = split.unclosedFence.body;
        pre.append(code);
        cache.tailNode.replaceChildren(pre);
        cache.tailCodeEl = code;
        cache.tailCodeLang = lang;
      }
    } else {
      cache.tailCodeEl = null;
      cache.tailCodeLang = null;
      renderInto(cache.tailNode, sanitizeStreamingTail(split.tail), project, {
        highlightCode: false,
      });
      cache.tailNode.classList.remove("markdown-body");
    }

    cache.lastSource = source;
  }

  return { render, renderStreaming, figure, artifactURL };
}
