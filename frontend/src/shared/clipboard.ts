// i18n-technical-start: clipboard copy with LAN HTTP execCommand and selection fallback
export const COPY_FEEDBACK_MS = 1600;

export type CopyOutcome = "copied" | "selected" | "failed";

export async function copyToClipboard(
  text: string,
  fallbackNode?: Node | null,
): Promise<CopyOutcome> {
  if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return "copied";
    } catch {
      // Fall through to execCommand/selection fallback on non-secure origins.
    }
  }
  if (typeof document !== "undefined" && typeof document.execCommand === "function") {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.top = "-9999px";
    area.style.left = "-9999px";
    area.style.opacity = "0";
    document.body?.append(area);
    try {
      area.select();
      area.setSelectionRange(0, text.length);
      if (document.execCommand("copy")) {
        return "copied";
      }
    } catch {
      // Fall through to range selection below.
    } finally {
      area.remove();
    }
  }
  if (fallbackNode && typeof document !== "undefined" && typeof window !== "undefined") {
    try {
      const range = document.createRange();
      range.selectNodeContents(fallbackNode);
      const selection = window.getSelection();
      if (selection) {
        selection.removeAllRanges();
        selection.addRange(range);
        return "selected";
      }
    } catch {
      return "failed";
    }
  }
  return "failed";
}
// i18n-technical-end
