import type { PublicHeartbeatResponse, PublicMeResponse } from "../../types/api-public.d.ts";
import { safeParseJson } from "../shared/api.ts";
import { createRequestKey } from "../shared/uuid.ts";

// i18n-technical-start: hosted guest session lease heartbeat lifecycle
export function initHostedSession(): void {
  if (typeof document === "undefined") return;
  if (!document.querySelector('meta[name="simjecture-hosted"]')) return;

  const lease = createRequestKey();
  let csrf = "";
  let busy = false;
  let leaving = false;
  let permanent = false;
  let intervalId: ReturnType<typeof setInterval> | null = null;
  let bootTimeoutId: ReturnType<typeof setTimeout> | null = null;

  function stopPolling(): void {
    permanent = true;
    if (intervalId !== null) {
      clearInterval(intervalId);
      intervalId = null;
    }
    if (bootTimeoutId !== null) {
      clearTimeout(bootTimeoutId);
      bootTimeoutId = null;
    }
  }

  async function heartbeat(): Promise<void> {
    if (busy || leaving || permanent || document.hidden) return;
    busy = true;
    try {
      const response = await fetch("/api/me");
      if (!response.ok) return;
      const profile = safeParseJson(await response.text()) as PublicMeResponse | null;
      if (!profile || typeof profile.csrf_token !== "string" || !profile.csrf_token) return;
      csrf = profile.csrf_token;
      const hb = await fetch("/api/session/heartbeat", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": csrf,
        },
        body: JSON.stringify({ lease }),
      });
      if (!hb.ok) return;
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

  window.addEventListener("pagehide", () => {
    leaving = true;
    if (csrf && !permanent) {
      navigator.sendBeacon(
        "/api/session/leave",
        new Blob([JSON.stringify({ lease, csrf })], { type: "application/json" }),
      );
    }
  });

  window.addEventListener("pageshow", () => {
    leaving = false;
    if (!permanent) void heartbeat();
  });

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && !permanent) void heartbeat();
  });

  intervalId = setInterval(() => {
    if (!document.hidden && !permanent) void heartbeat();
  }, 20000);

  // Workspace admission may create its cookie after this script starts.
  bootTimeoutId = setTimeout(() => {
    bootTimeoutId = null;
    if (!permanent) void heartbeat();
  }, 3000);
}
// i18n-technical-end
