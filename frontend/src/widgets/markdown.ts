import type {
  KatexAutoRenderOptions,
  MarkedOptions,
} from "../../types/vendor-globals.d.ts";
import type {
  SimjectureMarkdownApi,
  SimjectureMarkdownOptions,
} from "../../types/window-bridge.d.ts";
import { MARKDOWN_SANITIZE_OPTIONS } from "../shared/markdown-sanitize.ts";

const markdownOptions: MarkedOptions & { async: false } = {
  async: false,
  breaks: false,
  gfm: true,
};

const mathOptions: KatexAutoRenderOptions = {
  delimiters: [
    { left: "$$", right: "$$", display: true },
    { left: "\\[", right: "\\]", display: true },
    { left: "\\(", right: "\\)", display: false },
    { left: "$", right: "$", display: false },
  ],
  ignoredTags: ["script", "noscript", "style", "textarea", "pre", "code", "option"],
  output: "mathml",
  strict: "warn",
  throwOnError: false,
  trust: false,
};

const ALLOWED_PROTOCOLS = new Set(["http:", "https:", "mailto:"]);

const protectedMarkdownPattern =
  /(```[\s\S]*?```|~~~[\s\S]*?~~~|`[^`\n]*`|\$\$[\s\S]*?\$\$|(?<!\\)\$(?!\s)(?:\\\$|[^$\n])+?(?<!\s)\$(?![0-9])|\\\[[\s\S]*?\\\]|\\\([^\n]*?\\\))/g;
const subscriptVariablePattern =
  /\b(?:theta|alpha|beta|gamma|delta|lambda|mu|omega|Omega|[A-Za-z])_[A-Za-z0-9{}]+\b/g;
const chainedInequalityPattern =
  /(^|[^\w$])([+-]?\d+(?:\.\d+)?\s*(?:<=|>=|<|>)\s*(?:theta|alpha|beta|gamma|delta|lambda|mu|omega|Omega|[A-Za-z])_[A-Za-z0-9{}]+\s*(?:<=|>=|<|>)\s*[+-]?\d+(?:\.\d+)?(?:\s*(?:rad|deg|s))?)/g;
const assignmentPattern =
  /\b((?:theta|alpha|beta|gamma|delta|lambda|mu|omega|Omega|[A-Za-z])_[A-Za-z0-9{}]+\s*=\s*(?:(?:\d+(?:\.\d+)?|pi\b|sqrt\([^()\n]+\)|[A-Za-z](?:_[A-Za-z0-9{}]+)?(?![A-Za-z])|[*/+\-^()]|\s))+)/g;

const DOLLAR_TOKEN = "SIMJECTUREDOLLARTOKEN";

export function asciiMathToLatex(expression: string): string {
  let result = String(expression).trim();
  result = result.replace(/sqrt\(([^()]*)\)/g, (_, inner: string) => {
    return `\\sqrt{${asciiMathToLatex(inner)}}`;
  });
  result = result.replace(
    /(?<!\\)\b(theta|alpha|beta|gamma|delta|lambda|mu|omega|Omega)(?=\b|_)/g,
    "\\$1",
  );
  result = result.replace(/_([A-Za-z0-9]{2,})(?![A-Za-z0-9}])/g, "_{$1}");
  result = result.replace(/(?<!\\)\bpi\b/g, "\\pi");
  result = result.replace(/<=/g, "\\le ").replace(/>=/g, "\\ge ");
  result = result.replace(/\*/g, " ");
  result = result.replace(/\b(rad|deg|s)\b/g, "\\mathrm{$1}");
  return result.replace(/\s+/g, " ").trim();
}

function enhancePlainScientificText(value: string): string {
  const formulas: string[] = [];
  const stash = (expression: string): string => {
    const token = `\u0000SIMJECTUREMATH${formulas.length}\u0000`;
    formulas.push(`$${asciiMathToLatex(expression)}$`);
    return token;
  };
  let result = value.replace(chainedInequalityPattern, (_, prefix: string, expression: string) => {
    return `${prefix}${stash(expression)}`;
  });
  result = result.replace(assignmentPattern, (expression: string) => {
    const trailingSpace = expression.match(/\s+$/)?.[0] || "";
    return `${stash(expression.trimEnd())}${trailingSpace}`;
  });
  result = result.replace(subscriptVariablePattern, (identifier: string) => {
    return stash(identifier);
  });
  return result.replace(
    /\u0000SIMJECTUREMATH(\d+)\u0000/g,
    (_, index: string) => formulas[Number(index)],
  );
}

export function prepareMarkdown(
  markdown: unknown,
  options: SimjectureMarkdownOptions = {},
): string {
  const source = String(markdown ?? "");
  if (!options.autoMath) return source;
  return source
    .split(protectedMarkdownPattern)
    .map((part, index) => (index % 2 ? part : enhancePlainScientificText(part)))
    .join("");
}

function isValidInlineMathToken(part: string): boolean {
  if (!part.startsWith("$") || part.startsWith("$$")) return true;
  const inner = part.slice(1, -1);
  // Reject prose currency ranges like "$0.50 per run and $1.20" that lack math syntax.
  if (/^\d+(?:\.\d+)?\s+[A-Za-z]/.test(inner) && !/[=<>^_\\+\-*/()]/.test(inner)) {
    return false;
  }
  return true;
}

export function createSimjectureMarkdown(globalObj: Window = window): SimjectureMarkdownApi {
  function markdownDepsAvailable(): boolean {
    return Boolean(globalObj.marked && globalObj.DOMPurify);
  }

  function dependenciesAvailable(): boolean {
    return Boolean(globalObj.marked && globalObj.DOMPurify && globalObj.renderMathInElement);
  }

  function safeHtml(markdown: unknown, inline: boolean): string {
    const source = String(markdown ?? "");
    const rendered = inline
      ? globalObj.marked!.parseInline(source, markdownOptions)
      : globalObj.marked!.parse(source, markdownOptions);
    return globalObj.DOMPurify!.sanitize(rendered, MARKDOWN_SANITIZE_OPTIONS);
  }

  function normalizeLinks(root: HTMLElement): void {
    for (const link of root.querySelectorAll<HTMLAnchorElement>("a[href]")) {
      const rawHref = link.getAttribute("href") || "";
      let target: URL;
      try {
        target = new URL(rawHref, globalObj.location.href);
      } catch {
        link.replaceWith(document.createTextNode(link.textContent || ""));
        continue;
      }
      if (!ALLOWED_PROTOCOLS.has(target.protocol)) {
        link.replaceWith(document.createTextNode(link.textContent || ""));
        continue;
      }
      if (rawHref.startsWith("#")) {
        link.removeAttribute("target");
      } else if (target.protocol === "http:" || target.protocol === "https:") {
        link.target = "_blank";
        link.rel = "noopener noreferrer nofollow";
      }
    }
  }

  function render(
    target: HTMLElement,
    markdown: unknown,
    options: SimjectureMarkdownOptions = {},
  ): HTMLElement {
    target.classList.add("markdown-body");
    if (options.inline) target.classList.add("markdown-inline");
    else target.classList.remove("markdown-inline");
    const equations: string[] = [];
    const preparedParts = prepareMarkdown(markdown, options).split(protectedMarkdownPattern);
    let hasLiteralDollar = false;
    const prepared = preparedParts
      .map((part, index) => {
        if (index % 2 === 1) {
          if (part.startsWith("`") || part.startsWith("~~~")) return part;
          if (!isValidInlineMathToken(part)) {
            hasLiteralDollar = true;
            return part.replace(/\\?\$/g, DOLLAR_TOKEN);
          }
          const marker = `SIMJECTUREMATHBLOCK${equations.length}TOKEN`;
          equations.push(part);
          return marker;
        }
        if (part.includes("$")) {
          hasLiteralDollar = true;
          return part.replace(/\\?\$/g, DOLLAR_TOKEN);
        }
        return part;
      })
      .join("");
    if (!dependenciesAvailable()) {
      target.textContent = String(markdown ?? "");
      return target;
    }
    try {
      const template = document.createElement("template");
      template.innerHTML = safeHtml(prepared, Boolean(options.inline));
      target.replaceChildren(template.content.cloneNode(true));
      normalizeLinks(target);
      if (equations.length) {
        const walker = document.createTreeWalker(target, NodeFilter.SHOW_TEXT);
        while (walker.nextNode()) {
          const val = walker.currentNode.nodeValue;
          if (val && val.includes("SIMJECTUREMATHBLOCK")) {
            walker.currentNode.nodeValue = val.replace(
              /SIMJECTUREMATHBLOCK(\d+)TOKEN/g,
              (_, index: string) => equations[Number(index)] || "",
            );
          }
        }
      }
      globalObj.renderMathInElement!(target, mathOptions);
      if (hasLiteralDollar) {
        const walker = document.createTreeWalker(target, NodeFilter.SHOW_TEXT);
        while (walker.nextNode()) {
          const val = walker.currentNode.nodeValue;
          if (val && val.includes(DOLLAR_TOKEN)) {
            walker.currentNode.nodeValue = val.replaceAll(DOLLAR_TOKEN, "$");
          }
        }
      }
    } catch {
      target.textContent = String(markdown ?? "");
    }
    return target;
  }

  function plainText(markdown: unknown): string {
    const source = String(markdown ?? "");
    if (!markdownDepsAvailable()) return source;
    try {
      const template = document.createElement("template");
      template.innerHTML = safeHtml(source, false);
      return (template.content.textContent || "").replace(/\s+/g, " ").trim();
    } catch {
      return source;
    }
  }

  return Object.freeze({ plainText, prepare: prepareMarkdown, render });
}
