import type { PublicHeartbeatResponse, PublicMeResponse } from "../../types/api-public.d.ts";
import { safeParseJson } from "../shared/api.ts";
import { createRequestKey } from "../shared/uuid.ts";

export interface HostedSessionOptions {
  fetchImpl?: typeof fetch;
  now?: () => number;
  intervalMs?: number;
  bootDelayMs?: number;
  visibilityCooldownMs?: number;
}

export interface HostedSessionHandle {
  heartbeat: (opts?: { fromVisibility?: boolean }) => Promise<void>;
  isStopped: () => boolean;
  dispose: () => void;
}

export const HOSTED_HEARTBEAT_INTERVAL_MS = 20_000;
export const HOSTED_BOOT_DELAY_MS = 3_000;
export const HOSTED_VISIBILITY_COOLDOWN_MS = 10_000;

// i18n-technical-start: hosted guest session lease heartbeat lifecycle
export function initHostedSession(options: HostedSessionOptions = {}): HostedSessionHandle | null {
  if (typeof document === "undefined") return null;
  if (!document.querySelector('meta[name="simjecture-hosted"]')) return null;

  const fetchFn = options.fetchImpl ?? globalThis.fetch;
  const now = options.now ?? (() => Date.now());
  const intervalMs = options.intervalMs ?? HOSTED_HEARTBEAT_INTERVAL_MS;
  const bootDelayMs = options.bootDelayMs ?? HOSTED_BOOT_DELAY_MS;
  const visibilityCooldownMs = options.visibilityCooldownMs ?? HOSTED_VISIBILITY_COOLDOWN_MS;
  const lease = createRequestKey();
  let csrf = "";
  let busy = false;
  let leaving = false;
  let stopped = false;
  let lastBeatAt = 0;
  let intervalId: ReturnType<typeof setInterval> | null = null;
  let bootTimeoutId: ReturnType<typeof setTimeout> | null = null;

  function stopPolling(): void {
    stopped = true;
    if (intervalId !== null) {
      clearInterval(intervalId);
      intervalId = null;
    }
    if (bootTimeoutId !== null) {
      clearTimeout(bootTimeoutId);
      bootTimeoutId = null;
    }
  }

  async function refreshCsrf(): Promise<"ok" | "unauthorized" | "error"> {
    const response = await fetchFn("/api/me");
    if (response.status === 401) {
      csrf = "";
      stopPolling();
      return "unauthorized";
    }
    if (!response.ok) return "error";
    const profile = safeParseJson(await response.text()) as PublicMeResponse | null;
    if (!profile || typeof profile.csrf_token !== "string" || !profile.csrf_token) {
      return "error";
    }
    csrf = profile.csrf_token;
    return "ok";
  }

  function postHeartbeat(token: string): Promise<Response> {
    return fetchFn("/api/session/heartbeat", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": token,
      },
      body: JSON.stringify({ lease }),
    });
  }

  async function heartbeat(
    { fromVisibility = false }: { fromVisibility?: boolean } = {},
  ): Promise<void> {
    if (busy || leaving || stopped || document.hidden) return;
    if (fromVisibility && lastBeatAt > 0 && now() - lastBeatAt < visibilityCooldownMs) return;
    busy = true;
    try {
      if (!csrf) {
        if ((await refreshCsrf()) !== "ok") return;
      }
      let hb = await postHeartbeat(csrf);
      if (hb.status === 403) {
        csrf = "";
        if ((await refreshCsrf()) !== "ok") return;
        hb = await postHeartbeat(csrf);
      }
      if (hb.status === 401) {
        csrf = "";
        stopPolling();
        return;
      }
      if (!hb.ok) return;
      lastBeatAt = now();
      const status = safeParseJson(await hb.text()) as PublicHeartbeatResponse | null;
      if (status && status.temporary === false) {
        stopPolling();
      }
    } catch {
      // Transient network errors are retried on the next interval tick.
    } finally {
      busy = false;
    }
  }

  const onPageHide = (): void => {
    leaving = true;
    if (csrf && !stopped && typeof navigator !== "undefined" && typeof navigator.sendBeacon === "function") {
      navigator.sendBeacon(
        "/api/session/leave",
        new Blob([JSON.stringify({ lease, csrf })], { type: "application/json" }),
      );
    }
  };
  const onPageShow = (event: PageTransitionEvent): void => {
    if (!event.persisted) return;
    leaving = false;
    if (!stopped) void heartbeat();
  };
  const onVisibilityChange = (): void => {
    if (!document.hidden && !stopped) void heartbeat({ fromVisibility: true });
  };

  window.addEventListener("pagehide", onPageHide);
  window.addEventListener("pageshow", onPageShow);
  document.addEventListener("visibilitychange", onVisibilityChange);

  intervalId = setInterval(() => {
    if (!document.hidden && !stopped) void heartbeat();
  }, intervalMs);

  // Workspace admission may create its cookie after this script starts.
  bootTimeoutId = setTimeout(() => {
    bootTimeoutId = null;
    if (!stopped) void heartbeat();
  }, bootDelayMs);

  return {
    heartbeat,
    isStopped: () => stopped,
    dispose: () => {
      stopPolling();
      window.removeEventListener("pagehide", onPageHide);
      window.removeEventListener("pageshow", onPageShow);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    },
  };
}
// i18n-technical-end
