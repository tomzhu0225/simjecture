import { workspaceURL } from "./url.ts";

// i18n-technical-start: HTTP error model and safe JSON parsing helpers
export class ApiError extends Error {
  readonly status: number;
  readonly data: unknown;

  constructor(message: string, status: number, data: unknown = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.data = data;
  }
}

export function safeParseJson(raw: string): unknown {
  if (!raw || !raw.trim()) return null;
  try {
    return JSON.parse(raw);
  } catch {
    return null;
  }
}

export function formatFastApiDetail(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((entry) => {
        if (typeof entry === "string") return entry;
        if (entry && typeof entry === "object") {
          const item = entry as { loc?: unknown[]; msg?: string };
          const loc = Array.isArray(item.loc)
            ? item.loc.filter((part) => part !== "body").join(".")
            : "";
          const msg = typeof item.msg === "string" ? item.msg : "";
          return loc && msg ? `${loc}: ${msg}` : msg || loc;
        }
        return "";
      })
      .filter(Boolean)
      .join("; ");
  }
  return "";
}

function defaultRequestErrorMessage(status: number): string {
  const i18n = globalThis.SimjectureI18n;
  if (i18n && typeof i18n.t === "function") {
    return i18n.t("ui.request-failed", { p0: status });
  }
  return `Request failed (${status})`;
}

export function extractApiErrorMessage(data: unknown, status: number): string {
  if (data && typeof data === "object" && !Array.isArray(data)) {
    const rec = data as Record<string, unknown>;
    if (typeof rec.error === "string" && rec.error) return rec.error;
    if (typeof rec.message === "string" && rec.message) return rec.message;
    const formattedDetail = formatFastApiDetail(rec.detail);
    if (formattedDetail) return formattedDetail;
  }
  return defaultRequestErrorMessage(status);
}
// i18n-technical-end

export interface ApiRequestOptions {
  signal?: AbortSignal;
  space?: string | null;
  skipWorkspacePrefix?: boolean;
  token?: string;
  hosted?: boolean;
  csrfToken?: string;
  credentials?: RequestCredentials;
  fetchImpl?: typeof fetch;
  onHosting?: (hosting: unknown) => void;
  onUnauthorizedBootstrap?: () => Promise<string | null>;
  onCsrfRefresh?: () => Promise<string | null>;
}

// i18n-technical-start: fetch wrapper with safe JSON parsing, workspace URL, and CSRF retry
export async function apiRequest<T = Record<string, unknown>>(
  path: string,
  payload?: unknown,
  options: ApiRequestOptions = {},
): Promise<T> {
  const fetchFn = options.fetchImpl ?? globalThis.fetch;
  const resolveUrl = (target: string): string => {
    if (options.skipWorkspacePrefix) return target;
    const raw = target.startsWith("/api/") ? target : `/api/workspace/${target}`;
    return workspaceURL(raw, options.space);
  };

  const makeInit = (csrfOverride?: string): RequestInit => {
    const init: RequestInit = {};
    if (options.signal) init.signal = options.signal;
    if (options.credentials) init.credentials = options.credentials;
    if (payload !== undefined) {
      const headers: Record<string, string> = { "Content-Type": "application/json" };
      const authToken = csrfOverride ?? options.token;
      if (authToken) headers["X-Simjecture-Token"] = authToken;
      const csrf = csrfOverride ?? options.csrfToken ?? (options.hosted ? options.token : undefined);
      if (csrf) headers["X-CSRF-Token"] = csrf;
      init.method = "POST";
      init.headers = headers;
      init.body = JSON.stringify(payload);
    }
    return init;
  };

  const url = resolveUrl(path);
  let response = await fetchFn(url, makeInit());

  if (options.hosted && response.status === 401 && path === "bootstrap" && options.onUnauthorizedBootstrap) {
    const nextToken = await options.onUnauthorizedBootstrap();
    response = await fetchFn(resolveUrl(path), makeInit(nextToken ?? undefined));
  } else if (
    (response.status === 401 || response.status === 403) &&
    payload !== undefined &&
    options.onCsrfRefresh
  ) {
    const nextCsrf = await options.onCsrfRefresh();
    if (nextCsrf) {
      response = await fetchFn(url, makeInit(nextCsrf));
    }
  }

  const raw = await response.text();
  const data = safeParseJson(raw);

  if (!response.ok) {
    throw new ApiError(extractApiErrorMessage(data, response.status), response.status, data);
  }
  if (raw.trim() && data === null) {
    throw new ApiError(defaultRequestErrorMessage(response.status), response.status, null);
  }
  if (options.hosted && data && typeof data === "object" && "hosting" in data && options.onHosting) {
    options.onHosting((data as { hosting: unknown }).hosting);
  }
  return (data ?? {}) as T;
}

export function createApiClient(
  getDefaults: () => ApiRequestOptions,
): <T = Record<string, unknown>>(
  path: string,
  payload?: unknown,
  overrides?: ApiRequestOptions,
) => Promise<T> {
  return <T = Record<string, unknown>>(
    path: string,
    payload?: unknown,
    overrides?: ApiRequestOptions,
  ) => apiRequest<T>(path, payload, { ...getDefaults(), ...overrides });
}
// i18n-technical-end
