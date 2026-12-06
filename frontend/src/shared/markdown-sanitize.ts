import type { DOMPurifyConfig } from "../../types/vendor-globals.d.ts";

// i18n-technical-start: DOMPurify HTML sanitization policy constants
export const MARKDOWN_FORBID_TAGS: readonly string[] = [
  "audio",
  "button",
  "canvas",
  "embed",
  "form",
  "iframe",
  "img",
  "input",
  "object",
  "select",
  "style",
  "svg",
  "textarea",
  "video",
];

export const MARKDOWN_SANITIZE_OPTIONS: DOMPurifyConfig = {
  USE_PROFILES: { html: true },
  SANITIZE_NAMED_PROPS: true,
  FORBID_TAGS: [...MARKDOWN_FORBID_TAGS],
  FORBID_ATTR: ["style"],
};

export const MARKDOWN_FRAGMENT_SANITIZE_OPTIONS: DOMPurifyConfig & {
  RETURN_DOM_FRAGMENT: true;
} = {
  ...MARKDOWN_SANITIZE_OPTIONS,
  RETURN_DOM_FRAGMENT: true,
};

export function sanitizeMarkdownHtml(html: string): string {
  const purifier = globalThis.DOMPurify;
  if (!purifier) return html;
  return purifier.sanitize(html, MARKDOWN_SANITIZE_OPTIONS);
}

export function sanitizeMarkdownFragment(html: string): DocumentFragment {
  const purifier = globalThis.DOMPurify;
  if (!purifier) {
    const fragment = document.createDocumentFragment();
    fragment.append(document.createTextNode(html));
    return fragment;
  }
  return purifier.sanitize(html, MARKDOWN_FRAGMENT_SANITIZE_OPTIONS);
}
// i18n-technical-end
