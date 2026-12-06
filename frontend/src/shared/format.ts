// i18n-technical-start: cached numeric, byte, duration, and CJK text formatters
const formatterCache = new Map<string, Intl.NumberFormat>();

function currentLocale(locale?: string): string {
  if (locale) return locale;
  const i18n = globalThis.SimjectureI18n;
  return i18n && typeof i18n.getLanguage === "function" ? i18n.getLanguage() : "en";
}

export function getNumberFormatter(
  locale?: string,
  options: Intl.NumberFormatOptions = {},
): Intl.NumberFormat {
  const loc = currentLocale(locale);
  const key = `${loc}:${JSON.stringify(options)}`;
  let formatter = formatterCache.get(key);
  if (!formatter) {
    formatter = new Intl.NumberFormat(loc, options);
    formatterCache.set(key, formatter);
  }
  return formatter;
}

export function formatNumber(value: number, locale?: string): string {
  if (!Number.isFinite(value)) return "0";
  return getNumberFormatter(locale).format(value);
}

export function compactNumber(value: number, locale?: string): string {
  if (!Number.isFinite(value)) return "0";
  return getNumberFormatter(locale, { notation: "compact", maximumFractionDigits: 1 }).format(
    value,
  );
}

export function formatBytes(bytes: number | null | undefined): string {
  const value = Number(bytes ?? 0);
  if (!Number.isFinite(value) || value <= 0) return "0 B";
  const kb = 1024;
  const mb = kb * 1024;
  const gb = mb * 1024;
  if (value < kb) return `${Math.round(value)} B`;
  if (value < mb) return `${(value / kb).toFixed(1)} KB`;
  if (value < gb) return `${(value / mb).toFixed(1)} MB`;
  return `${(value / gb).toFixed(2)} GB`;
}

export function formatDuration(seconds: number | null | undefined): string {
  const total = Number(seconds);
  if (!Number.isFinite(total) || total < 0) return "0s";
  const whole = Math.floor(total);
  if (whole < 60) return `${whole}s`;
  const hours = Math.floor(whole / 3600);
  const minutes = Math.floor((whole % 3600) / 60);
  const rem = whole % 60;
  if (hours > 0) return `${hours}h ${minutes}m`;
  return `${minutes}m ${rem}s`;
}

export function formatAgo(
  timestampSeconds: number | null | undefined,
  nowSeconds: number = Date.now() / 1000,
): string {
  if (!Number.isFinite(timestampSeconds) || timestampSeconds == null) return "";
  const diff = Math.max(0, Math.floor(nowSeconds - timestampSeconds));
  if (diff < 60) return `${diff}s`;
  if (diff < 3600) return `${Math.floor(diff / 60)}m`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h`;
  return `${Math.floor(diff / 86400)}d`;
}

const WIDE_CHAR_RE = /[\u1100-\u115f\u2e80-\ua4cf\uac00-\ud7a3\uf900-\ufaff\ufe10-\ufe6f\uff00-\uff60\uffe0-\uffe6]/;

export function truncateCJK(text: string, maxUnits: number): string {
  const input = String(text ?? "");
  if (maxUnits <= 0) return "";
  let units = 0;
  let result = "";
  for (const ch of input) {
    const step = WIDE_CHAR_RE.test(ch) ? 2 : 1;
    if (units + step > maxUnits) {
      return result.trimEnd() + "\u2026";
    }
    units += step;
    result += ch;
  }
  return input;
}
// i18n-technical-end
