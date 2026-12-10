export interface UnclosedFenceInfo {
  marker: string;
  lang: string;
  body: string;
}

export interface StreamingMarkdownSplit {
  /** Completed top-level Markdown blocks that will not change as more tokens stream. */
  stable: string[];
  /** Active trailing block still receiving tokens (empty when input ends on a blank line). */
  tail: string;
  /** Present when the active tail itself is a single unclosed fenced code block. */
  unclosedFence: UnclosedFenceInfo | null;
}

interface OpenFenceState {
  char: "`" | "~";
  len: number;
  marker: string;
  lang: string;
  blockLineIndex: number;
}

const FENCE_OPEN_RE = /^[ \t]{0,3}(`{3,}|~{3,})(.*)$/;

function matchFenceOpen(line: string): { char: "`" | "~"; len: number; marker: string; lang: string } | null {
  const m = line.match(FENCE_OPEN_RE);
  if (!m) return null;
  const marker = m[1];
  const info = m[2] || "";
  const char = marker[0] as "`" | "~";
  // Per CommonMark, backtick fence info strings cannot contain backticks (prevents inline ```code```).
  if (char === "`" && info.includes("`")) return null;
  const lang = (info.trim().split(/\s+/)[0] || "").replace(/[^A-Za-z0-9_+-]/g, "");
  return { char, len: marker.length, marker, lang };
}

function isFenceClose(line: string, fence: OpenFenceState): boolean {
  const trimmed = line.replace(/^[ \t]{0,3}/, "").replace(/[ \t]*$/, "");
  if (trimmed.length < fence.len) return false;
  for (let i = 0; i < trimmed.length; i += 1) {
    if (trimmed[i] !== fence.char) return false;
  }
  return true;
}

/**
 * Split streaming Markdown into frozen completed blocks (`stable`) plus one live
 * trailing block (`tail`), never splitting inside fenced code blocks or multi-line
 * display math (`$$...$$` / `\[...\]`).
 */
export function splitStreamingMarkdown(raw: unknown): StreamingMarkdownSplit {
  const source = String(raw ?? "").replace(/\r\n?/g, "\n");
  if (!source) return { stable: [], tail: "", unclosedFence: null };

  const lines = source.split("\n");
  const stable: string[] = [];
  let blockLines: string[] = [];
  let fence: OpenFenceState | null = null;
  let mathDelim: "$$" | "\\[" | null = null;

  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i];

    if (fence) {
      blockLines.push(line);
      if (isFenceClose(line, fence)) {
        fence = null;
      }
      continue;
    }

    if (mathDelim) {
      blockLines.push(line);
      if (mathDelim === "$$" && line.includes("$$")) {
        mathDelim = null;
      } else if (mathDelim === "\\[" && line.includes("\\]")) {
        mathDelim = null;
      }
      continue;
    }

    const openedFence = matchFenceOpen(line);
    if (openedFence) {
      fence = { ...openedFence, blockLineIndex: blockLines.length };
      blockLines.push(line);
      continue;
    }

    const trimmed = line.trim();
    if (trimmed === "$$" || (trimmed.startsWith("$$") && trimmed.indexOf("$$", 2) === -1)) {
      mathDelim = "$$";
      blockLines.push(line);
      continue;
    }
    if (trimmed.startsWith("\\[") && !trimmed.includes("\\]")) {
      mathDelim = "\\[";
      blockLines.push(line);
      continue;
    }

    if (trimmed === "") {
      if (blockLines.length) {
        stable.push(blockLines.join("\n"));
        blockLines = [];
      }
      continue;
    }

    blockLines.push(line);
  }

  const tail = blockLines.join("\n");
  let unclosedFence: UnclosedFenceInfo | null = null;
  if (fence && fence.blockLineIndex === 0) {
    unclosedFence = {
      marker: fence.marker,
      lang: fence.lang,
      body: blockLines.slice(1).join("\n"),
    };
  }
  return { stable, tail, unclosedFence };
}

/**
 * Make an active trailing Markdown block safe for immediate rendering by virtually
 * closing any unclosed fenced code block that started mid-block.
 */
export function sanitizeStreamingTail(tail: string): string {
  if (!tail) return "";
  const lines = tail.split("\n");
  let fence: OpenFenceState | null = null;
  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i];
    if (fence) {
      if (isFenceClose(line, fence)) fence = null;
      continue;
    }
    const opened = matchFenceOpen(line);
    if (opened) {
      fence = { ...opened, blockLineIndex: i };
    }
  }
  if (fence) {
    return `${tail}\n${fence.marker}`;
  }
  return tail;
}
