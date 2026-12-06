/* Calm Narrative Study Stream (Center) + Default Right-Bar Slots for Study tab. */
"use strict";

window.SimjectureStudyLive = (() => {
  const TERMINAL_STATUSES = new Set([
    "completed",
    "failed",
    "stopped",
    "cancelled",
    "budget_exhausted",
    "completed_with_issues",
  ]);
  const ACTIVE_STUDY_STATUSES = new Set([
    "running",
    "starting",
    "initializing",
    "pausing",
    "stopping",
  ]);
  const ACTIVE_WORKER_STATUSES = new Set(["waiting_deps", "queued", "running"]);
  const DONE_WORKER_STATUSES = new Set(["succeeded", "completed"]);
  const KNOWN_SWARM_ROLES = [
    "coordinator",
    "explorer",
    "analyst",
    "solver",
    "verifier",
    "falsifier",
    "critic",
    "synthesizer",
    "worker",
  ];
  const FEEDBACK_TTL_MS = 6000;
  const AUTO_SCROLL_THRESHOLD_PX = 80;
  const MARKDOWN_SANITIZE_OPTIONS = {
    USE_PROFILES: { html: true },
    SANITIZE_NAMED_PROPS: true,
    FORBID_TAGS: [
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
    ],
    FORBID_ATTR: ["style"],
    RETURN_DOM_FRAGMENT: true,
  };

  const stateByCampaign = new Map();
  const mountedContainers = new Map();
  let globalListenersReady = false;

  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text !== undefined) SimjectureI18n.content(node, text);
    if (cls) node.className = cls;
    return node;
  }

  function isTerminal(status) {
    return TERMINAL_STATUSES.has(String(status || ""));
  }

  function isWorkerActive(member) {
    if (!member || member.cancel_requested) return false;
    const st = String(member.status || "queued");
    return Boolean(member.live) || ACTIVE_WORKER_STATUSES.has(st);
  }

  function swarmBucket(member) {
    const st = String(member?.status || "queued");
    if (member?.live || ACTIVE_WORKER_STATUSES.has(st)) return "active";
    if (DONE_WORKER_STATUSES.has(st)) return "done";
    return "failed";
  }

  function statusLabelUpper(status) {
    const raw = String(status || "starting");
    const fallback = raw.replaceAll("_", " ").toUpperCase();
    return SimjectureI18n.live(() => SimjectureI18n.label(raw, fallback).toUpperCase());
  }

  function statusLabel(status) {
    const raw = String(status || "queued");
    const fallback = raw.replaceAll("_", " ");
    return SimjectureI18n.live(() => SimjectureI18n.label(raw, fallback));
  }

  function feasibilityLabel(value) {
    const raw = String(value || "unknown");
    return SimjectureI18n.label(raw, raw.replaceAll("_", " "));
  }

  function roleLabel(role) {
    if (!role) return "";
    if (KNOWN_SWARM_ROLES.includes(role)) {
      return SimjectureI18n.message(`workspace.swarm.role.${role}`);
    }
    return statusLabel(role);
  }

  function truncateText(text, maxLen) {
    const clean = String(text || "").trim().replace(/\s+/g, " ");
    if (clean.length <= maxLen) return clean;
    return `${clean.slice(0, Math.max(1, maxLen - 1)).trimEnd()}…`;
  }

  function sentenceCase(text) {
    const clean = String(text || "");
    return clean ? clean.charAt(0).toUpperCase() + clean.slice(1) : "";
  }

  function extractFirstSentence(text, maxLen = 150) {
    const clean = String(text || "").trim().replace(/\s+/g, " ");
    if (!clean) return "";
    const match = clean.match(/^.+?(?:[.!?](?=\s|$)|[。！？])/);
    const first = match ? match[0].trim() : clean;
    return truncateText(first, maxLen);
  }

  function pathBasename(path) {
    const clean = String(path || "").replace(/\/+$/, "");
    const idx = clean.lastIndexOf("/");
    return idx >= 0 ? clean.slice(idx + 1) : clean;
  }

  function summarizeMarkdownPreview(markdown, maxLen = 280) {
    const plain = String(markdown || "")
      .replace(/```[\s\S]*?```/g, " ")
      .replace(/`([^`]+)`/g, "$1")
      .replace(/!\[[^\]]*\]\([^)]*\)/g, " ")
      .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
      .replace(/^#{1,6}\s+/gm, "")
      .replace(/[*_~>]/g, "")
      .replace(/\s+/g, " ")
      .trim();
    return truncateText(plain, maxLen);
  }

  function getCampaignState(campaign) {
    let entry = stateByCampaign.get(campaign);
    if (!entry) {
      entry = {
        selectedExperimentId: null,
        consoleCache: new Map(),
        consoleGen: 0,
        swarmTab: "agents",
        swarmFilter: "all",
        selectedSwarmId: null,
        stageOpenOverrides: new Map(),
        openDetails: new Set(),
        closedDetails: new Set(),
        streamMounted: false,
        forceScrollBottom: false,
        composerDraft: "",
        composerTarget: "lead",
        composerCaret: null,
        composerFocused: false,
        composerSubmitting: false,
        composerError: "",
        inlineFeedback: null,
        optimisticGuidance: [],
      };
      stateByCampaign.set(campaign, entry);
    }
    return entry;
  }

  function ensureGlobalListeners() {
    if (globalListenersReady || typeof document === "undefined") return;
    globalListenersReady = true;
    document.addEventListener(
      "focusin",
      (event) => {
        const target = event.target;
        const centerEl = target?.closest?.(".study-live-center") || target?.closest?.(".study-live-composer");
        const activeCampaign =
          centerEl && target?.classList?.contains?.("study-live-composer-input")
            ? centerEl.dataset.campaign
            : null;
        for (const [campaign, st] of stateByCampaign.entries()) {
          st.composerFocused = campaign === activeCampaign;
        }
      },
      true,
    );
    document.addEventListener(
      "pointerdown",
      (event) => {
        if (!event.target?.closest?.(".study-live-composer")) {
          for (const st of stateByCampaign.values()) st.composerFocused = false;
        }
      },
      true,
    );
  }

  function compactNumber(value) {
    return new Intl.NumberFormat(undefined, {
      notation: "compact",
      maximumFractionDigits: 1,
    }).format(Number(value) || 0);
  }

  function formatDuration(seconds) {
    const value = Math.max(0, Number(seconds) || 0);
    if (value < 9.95 && value !== Math.floor(value)) {
      return `${value.toFixed(1)}s`;
    }
    const totalSec = Math.max(0, Math.round(value));
    if (totalSec < 60) return `${totalSec}s`;
    if (totalSec < 3600) {
      const m = Math.floor(totalSec / 60);
      const s = totalSec % 60;
      return s ? `${m}m ${s}s` : `${m}m`;
    }
    const h = Math.floor(totalSec / 3600);
    const m = Math.floor((totalSec % 3600) / 60);
    return m ? `${h}h ${m}m` : `${h}h`;
  }

  function defaultFormatBytes(n) {
    const value = Math.max(0, Number(n) || 0);
    if (value < 1024) return `${Math.round(value)} B`;
    if (value < 1024 ** 2) return `${(value / 1024).toFixed(1)} KB`;
    if (value < 1024 ** 3) return `${(value / 1024 ** 2).toFixed(1)} MB`;
    return `${(value / 1024 ** 3).toFixed(1)} GB`;
  }

  function parseTimestampMs(ts) {
    if (ts == null || ts === "") return null;
    if (typeof ts === "number" && Number.isFinite(ts)) {
      return ts > 1e12 ? ts : ts * 1000;
    }
    const parsed = Date.parse(String(ts));
    return Number.isFinite(parsed) ? parsed : null;
  }

  function formatClock(ts) {
    const ms = parseTimestampMs(ts);
    if (ms == null) return "";
    const lang = SimjectureI18n.getLanguage?.() || undefined;
    return new Date(ms).toLocaleTimeString(lang, { hour: "2-digit", minute: "2-digit" });
  }

  function formatShortTime(ts) {
    const ms = parseTimestampMs(ts);
    if (ms == null) return "";
    const lang = SimjectureI18n.getLanguage?.() || undefined;
    return new Date(ms).toLocaleTimeString(lang, {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  }

  function artifactHref(campaign, path) {
    return `/api/artifact?campaign=${encodeURIComponent(campaign)}&path=${encodeURIComponent(path)}`;
  }

  // i18n-technical-start: study file viewer root prefix and backend path allowlist
  const STUDY_ROOT_PREFIX = "study:";
  const STUDY_EXPERIMENTS_DIR = "experiments";
  const STUDY_WORKSPACE_DIR = "workspace";
  const INLINE_STUDY_TOP_FILES = new Set([
    "RESULTS_INDEX.md",
    "STUDY_LEDGER.md",
    "claim_summary.md",
    "report.md",
    "research_report.json",
  ]);
  const INLINE_STUDY_DIR_PREFIXES = new Set([
    "research",
    "workspace",
    "swarm_results",
    "figures",
    "plots",
    "paper",
    "artifacts",
    "deliverables",
  ]);
  // i18n-technical-end

  function normalizeStudyRelPath(relPath) {
    if (typeof relPath !== "string") return "";
    const trimmed = relPath.trim().replaceAll("\\", "/");
    if (!trimmed || trimmed.includes("\0") || trimmed.startsWith("/")) return "";
    const stripped = trimmed.replace(/^(?:\.\/)+/, "");
    if (!stripped) return "";
    const parts = stripped.split("/");
    if (
      parts.some(
        (seg) => !seg || seg === "." || seg === ".." || seg.startsWith(".") || seg === "__pycache__",
      )
    ) {
      return "";
    }
    return parts.join("/");
  }

  function isInlineViewableStudyPath(relPath) {
    const clean = normalizeStudyRelPath(relPath);
    if (!clean) return false;
    if (INLINE_STUDY_TOP_FILES.has(clean)) return true;
    const parts = clean.split("/");
    if (parts.length >= 2 && INLINE_STUDY_DIR_PREFIXES.has(parts[0])) return true;
    if (
      parts.length >= 4 &&
      parts[0] === STUDY_EXPERIMENTS_DIR &&
      parts[2] === STUDY_WORKSPACE_DIR
    ) {
      return true;
    }
    return false;
  }

  function bindInlineStudyFileLink(link, campaign, relPath, rightSlots, ctx) {
    const clean = normalizeStudyRelPath(relPath);
    if (!clean || ctx?.hosted || !isInlineViewableStudyPath(clean)) return false;
    const studyRoot = `${STUDY_ROOT_PREFIX}${campaign}`;
    link.dataset.viewFile = clean;
    link.dataset.viewRoot = studyRoot;
    link.addEventListener("click", (event) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) {
        return;
      }
      if (typeof window.WorkspaceFiles?.open !== "function") return;
      event.preventDefault();
      openRightTab(rightSlots, "files", ctx);
      window.WorkspaceFiles.open(clean, { source: "files", root: studyRoot });
    });
    return true;
  }

  function safeHref(url, fallback) {
    if (typeof url !== "string") return fallback;
    const trimmed = url.trim();
    if (!trimmed) return fallback;
    if (trimmed.startsWith("#")) return trimmed;
    if (trimmed.startsWith("/") && !trimmed.startsWith("//")) return trimmed;
    try {
      const parsed = new URL(trimmed);
      if (parsed.protocol === "http:" || parsed.protocol === "https:") return trimmed;
    } catch {}
    return fallback;
  }

  function steeringMessages(data) {
    const s = data?.steering;
    if (Array.isArray(s)) return s;
    if (s && Array.isArray(s.messages)) return s.messages;
    return [];
  }

  function capBadgeMessage(liveSwarm, swarmPolicy) {
    const cap = liveSwarm?.effective_max_workers ?? swarmPolicy?.effective_max_workers;
    if (cap === 0) return SimjectureI18n.message("monitor.swarmPausedBadge");
    if (cap != null) return SimjectureI18n.message("monitor.swarmCapBadge", { cap });
    return SimjectureI18n.message("monitor.swarmUncappedBadge");
  }

  function hasSwarmSurface(live, hosted) {
    if (hosted) return false;
    const sw = live?.swarm;
    return Boolean(
      sw?.enabled ||
        (sw?.counts?.total || 0) > 0 ||
        (sw?.swarms?.length || 0) > 0 ||
        live?.swarm_policy?.enabled,
    );
  }

  function findActiveSwarm(liveSwarm, preferredId) {
    const swarms = liveSwarm?.swarms || [];
    const isSwarmActive = (s) =>
      s &&
      (s.status === "running" ||
        (s.counts?.active || 0) > 0 ||
        (s.members || []).some((m) => isWorkerActive(m)));
    const preferred = swarms.find((s) => s.id === preferredId && isSwarmActive(s));
    return preferred || swarms.find(isSwarmActive) || null;
  }

  function autoSizeTextarea(textarea) {
    if (!textarea) return;
    textarea.style.height = "auto";
    const next = Math.min(Math.max(textarea.scrollHeight || 36, 36), 112);
    textarea.style.height = `${next}px`;
  }

  function bindDisclosureState(details, key, uiState, defaultOpen = false) {
    details.dataset.key = key;
    details.open = defaultOpen ? !uiState.closedDetails.has(key) : uiState.openDetails.has(key);
    details.addEventListener("toggle", () => {
      if (defaultOpen) {
        if (details.open) uiState.closedDetails.delete(key);
        else uiState.closedDetails.add(key);
      } else if (details.open) {
        uiState.openDetails.add(key);
      } else {
        uiState.openDetails.delete(key);
      }
    });
    return details;
  }

  function openRightTab(rightSlots, tabName, ctx) {
    if (typeof rightSlots?.selectTab === "function") {
      rightSlots.selectTab(tabName);
    } else {
      ctx?.onOpenInspector?.();
    }
  }

  function rerenderCampaign(campaign) {
    for (const [centerHost, rec] of mountedContainers.entries()) {
      if (rec.campaign === campaign && centerHost.isConnected) {
        render(centerHost, rec.rightSlots, rec.ctx);
      }
    }
  }

  function setInlineFeedback(campaign, message) {
    const uiState = getCampaignState(campaign);
    if (uiState.inlineFeedback?.timer) {
      clearTimeout(uiState.inlineFeedback.timer);
    }
    const timer = setTimeout(() => {
      const cur = stateByCampaign.get(campaign);
      if (cur?.inlineFeedback?.timer === timer) {
        cur.inlineFeedback = null;
        rerenderCampaign(campaign);
      }
    }, FEEDBACK_TTL_MS);
    uiState.inlineFeedback = { text: message, at: Date.now(), timer };
    rerenderCampaign(campaign);
  }

  async function fetchExperimentConsole(campaign, expId, ctx, force) {
    const uiState = getCampaignState(campaign);
    const prev = uiState.consoleCache.get(expId);
    if (!force && prev && (prev.loading || (prev.data && !prev.error))) return;
    const gen = uiState.consoleGen;
    uiState.consoleCache.set(expId, {
      loading: true,
      data: prev?.data || null,
      error: null,
    });
    rerenderCampaign(campaign);
    try {
      const url = `study-experiment?id=${encodeURIComponent(campaign)}&experiment=${encodeURIComponent(expId)}`;
      const payload = await ctx.api(url);
      if (uiState.consoleGen !== gen) return;
      uiState.consoleCache.set(expId, { loading: false, data: payload, error: null });
    } catch (error) {
      if (uiState.consoleGen !== gen) return;
      uiState.consoleCache.set(expId, {
        loading: false,
        data: prev?.data || null,
        error: error?.message || String(error),
      });
    }
    rerenderCampaign(campaign);
  }

  function renderArtifactLinks(campaign, artifacts, fmtBytes) {
    if (!artifacts?.length) return null;
    const box = el("div", undefined, "study-live-artifacts");
    for (const art of artifacts) {
      if (!art || typeof art !== "object") continue;
      const path =
        typeof art.path === "string" ? art.path : typeof art.name === "string" ? art.name : "";
      if (!path) continue;
      const name = typeof art.name === "string" && art.name ? art.name : path;
      const label = art.bytes != null ? `${name} (${fmtBytes(art.bytes)})` : name;
      const link = el("a", label, "study-live-artifact-link");
      link.href = artifactHref(campaign, path);
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      box.append(link);
    }
    return box.childElementCount ? box : null;
  }

  function renderCompactTokenChip(live) {
    const u = live?.usage;
    if (!u || (u.input_tokens == null && u.output_tokens == null)) return null;
    const input = Number(u.input_tokens || 0);
    const output = Number(u.output_tokens || 0);
    const cached = u.cached_input_tokens ?? u.cached_tokens;
    const reasoning = u.reasoning_output_tokens ?? u.reasoning_tokens;
    const total = input + output;
    const chip = el(
      "span",
      SimjectureI18n.message("workspace.studyLive.tokensSummary", {
        total: compactNumber(total),
      }),
      "study-live-tokens",
    );
    const details = live?.usage_details;
    const hasExtra = cached != null || reasoning != null;
    if (hasExtra) {
      const cachedText =
        details?.cache_usage_complete === false || cached == null ? "—" : compactNumber(cached);
      const reasoningText =
        details?.reasoning_usage_complete === false || reasoning == null
          ? "—"
          : compactNumber(reasoning);
      SimjectureI18n.attribute(chip, "title", () =>
        SimjectureI18n.t("workspace.studyLive.tokensBreakdown", {
          input: compactNumber(input),
          output: compactNumber(output),
          cached: cachedText,
          reasoning: reasoningText,
        }),
      );
    } else {
      SimjectureI18n.attribute(chip, "title", () =>
        SimjectureI18n.t("workspace.studyLive.tokensBreakdownBasic", {
          input: compactNumber(input),
          output: compactNumber(output),
        }),
      );
    }
    return chip;
  }

  function renderTimeChip(live, snap, terminal) {
    if (!terminal) {
      if (live?.remaining === null) {
        return el("span", SimjectureI18n.message("ui.unlimited-2"), "study-live-time");
      }
      if (typeof live?.remaining === "number") {
        const remaining = formatDuration(live.remaining);
        const chip = el(
          "span",
          SimjectureI18n.message("workspace.studyLive.timeRemaining", { remaining }),
          "study-live-time",
        );
        const deadline =
          live.budget_control?.deadline ||
          snap?.snapshot?.deadline ||
          (live.remaining > 0 ? Date.now() / 1000 + live.remaining : null);
        if (deadline) {
          SimjectureI18n.attribute(chip, "title", () =>
            SimjectureI18n.t("workspace.studyLive.timeRemainingEnds", {
              remaining,
              ends: formatClock(deadline),
            }),
          );
        }
        return chip;
      }
      return null;
    }
    if (typeof live?.elapsed === "number" && live.elapsed > 0) {
      return el(
        "span",
        SimjectureI18n.message("workspace.studyLive.elapsedLabel", {
          elapsed: formatDuration(live.elapsed),
        }),
        "study-live-time",
      );
    }
    return null;
  }

  function renderSlimBar(ctx, status) {
    const { study, data } = ctx;
    const snap = data?.snapshot || {};
    const live = data?.live || {};
    const terminal = isTerminal(status);

    const bar = el("header", undefined, "study-slim-bar");
    const pill = el("span", statusLabelUpper(status), "study-live-status-pill");
    pill.dataset.status = status;
    bar.append(pill);

    if (study.external_cli) {
      bar.append(
        el("span", SimjectureI18n.message("workspace.studyLive.cliBadge"), "study-live-chip study-live-cli-chip"),
      );
    }

    const timeChip = renderTimeChip(live, snap, terminal);
    if (timeChip) bar.append(timeChip);
    const tokenChip = renderCompactTokenChip(live);
    if (tokenChip) bar.append(tokenChip);
    return bar;
  }

  function resolveNowMessage(live, status) {
    const info = live?.now || null;
    const code = info?.code || "";
    const detail = String(info?.detail || live?.activity || "").trim();
    if (code === "running_experiments") {
      const count = Number(info.active_experiments || 1);
      return count === 1
        ? SimjectureI18n.message("workspace.studyLive.nowRunningExperimentOne", { detail })
        : SimjectureI18n.message("workspace.studyLive.nowRunningExperiments", { count, detail });
    }
    if (code === "swarm_active") {
      const count = Number(info.active_swarm_workers || live?.swarm?.counts?.active || 0);
      return SimjectureI18n.message("workspace.studyLive.nowSwarmActive", { count, detail });
    }
    if (code === "director_check") {
      return SimjectureI18n.message("workspace.studyLive.nowDirectorCheck", { detail });
    }
    if (code === "drafting_report") return SimjectureI18n.message("workspace.studyLive.nowDraftingReport");
    if (code === "worker_wait") return SimjectureI18n.message("workspace.studyLive.nowWorkerWait");
    if (code === "provider_wait") {
      return SimjectureI18n.message("workspace.studyLive.nowProviderWait", {
        detail: detail || String(live?.provider_attention || ""),
      });
    }
    if (code === "paused" || (!code && status === "paused")) {
      return SimjectureI18n.message("workspace.studyLive.nowPaused");
    }
    if (code === "completed" || (!code && status === "completed")) {
      return SimjectureI18n.message("workspace.studyLive.nowCompleted");
    }
    if (code === "stopped" || code === "cancelled" || (!code && ["stopped", "cancelled"].includes(status))) {
      return SimjectureI18n.message("workspace.studyLive.nowStopped");
    }
    if (code === "failed" || (!code && ["failed", "completed_with_issues"].includes(status))) {
      return SimjectureI18n.message("workspace.studyLive.nowFailed");
    }
    if (code === "budget_exhausted" || (!code && status === "budget_exhausted")) {
      return SimjectureI18n.message("workspace.studyLive.nowBudgetExhausted");
    }
    if (detail) {
      return SimjectureI18n.message("workspace.studyLive.nowLeadActive", { detail });
    }
    return SimjectureI18n.message("workspace.studyLive.nowIdle");
  }

  function renderNowBar(live, status) {
    const info = live?.now || null;
    const isActive =
      info && typeof info.active === "boolean"
        ? info.active
        : ACTIVE_STUDY_STATUSES.has(String(status || ""));
    const bar = el("div", undefined, "study-live-now");
    const dot = el("span", undefined, "study-live-pulse");
    dot.dataset.active = String(isActive);
    dot.setAttribute("aria-hidden", "true");
    bar.append(
      dot,
      el("span", SimjectureI18n.message("workspace.studyLive.nowLabel"), "study-live-now-label"),
      el("span", resolveNowMessage(live, status), "study-live-now-text"),
    );
    const updated = info?.updated_at || live?.last_activity || live?.heartbeat;
    const clock = formatShortTime(updated);
    if (clock) bar.append(el("time", clock, "study-live-now-time"));
    return bar;
  }

  function renderStreamAlerts(live) {
    const items = [];
    if (live?.provider_attention) {
      items.push(el("p", String(live.provider_attention), "study-live-alert"));
    }
    if (live?.recorded_error) {
      items.push(el("p", String(live.recorded_error), "study-live-alert"));
    }
    if (live?.background_review) {
      items.push(
        el("p", SimjectureI18n.message("ui.director-reviewing-alongside-the-worker"), "field-help study-live-bg-note"),
      );
    }
    if (!items.length) return null;
    const box = el("div", undefined, "study-live-alerts");
    box.append(...items);
    return box;
  }

  function collectTimelineItems(data, uiState, hosted) {
    const live = data?.live || {};
    const steering = steeringMessages(data);
    let base = [];
    if (Array.isArray(live.timeline)) {
      base = [...live.timeline].reverse();
    } else {
      for (const exp of live.experiments || []) {
        base.push({
          id: `exp:${exp.id}`,
          kind: "experiment",
          timestamp: exp.started_at || exp.created_at || exp.finished_at || "",
          status: exp.status || "queued",
          title: exp.purpose || exp.key || exp.id || "",
          data: exp,
        });
      }
      for (const d of live.director_decisions || []) {
        base.push({
          id: `dir:${d.id || d.created_at || base.length}`,
          kind: "director",
          timestamp: d.created_at || "",
          status: d.decision || "continue",
          title: d.next_action || d.rationale || "",
          data: d,
        });
      }
      if (!hosted) {
        for (const sw of live.swarm?.swarms || []) {
          if (!sw?.id) continue;
          base.push({
            id: `swarm:${sw.id}`,
            kind: "swarm_event",
            timestamp: sw.updated_at || sw.finished_at || sw.created_at || "",
            status: sw.status || "running",
            title: sw.title || sw.id,
            data: { event_type: "lifecycle", swarm_id: sw.id, swarm_title: sw.title, counts: sw.counts },
          });
        }
        for (const imp of live.swarm_imports || []) {
          base.push({
            id: `imp:${imp.id || base.length}`,
            kind: "swarm_import",
            timestamp: imp.imported_at || "",
            status: "verified",
            title: imp.artifact || "",
            data: imp,
          });
        }
      }
      for (const g of steering) {
        base.push({
          id: `guid:${g.id || g.request_key || g.created_at || base.length}`,
          kind: "guidance",
          timestamp: g.created_at || "",
          status: g.delivered_at ? "applied" : "queued",
          title: g.message || "",
          data: g,
        });
      }
    }

    if (hosted) {
      base = base.filter((item) => item.kind !== "swarm_event" && item.kind !== "swarm_import");
    } else {
      const lifecycleSwarms = new Set();
      for (const item of base) {
        if (item.kind === "swarm_event" && item.data?.event_type !== "board" && !item.data?.sender) {
          if (item.data?.swarm_id) lifecycleSwarms.add(item.data.swarm_id);
        }
      }
      const seenBoardOnlySwarms = new Set();
      const filtered = [];
      for (const item of base) {
        if (item.kind === "swarm_event" && (item.data?.event_type === "board" || item.data?.sender)) {
          const sid = item.data?.swarm_id || "";
          if (!sid || lifecycleSwarms.has(sid) || seenBoardOnlySwarms.has(sid)) continue;
          seenBoardOnlySwarms.add(sid);
          filtered.push({
            id: `swarm:${sid}`,
            kind: "swarm_event",
            timestamp: item.timestamp,
            status: item.status || "running",
            title: item.data?.swarm_title || sid,
            data: { event_type: "lifecycle", swarm_id: sid, swarm_title: item.data?.swarm_title },
          });
          continue;
        }
        filtered.push(item);
      }
      base = filtered;
    }

    const seenKeys = new Set();
    const seenMessages = new Set();
    for (const item of base) {
      if (item.kind === "guidance") {
        if (item.data?.request_key) seenKeys.add(item.data.request_key);
        if (item.data?.message) seenMessages.add(item.data.message);
      }
    }
    for (const g of steering) {
      if (g.request_key) seenKeys.add(g.request_key);
      if (g.message) seenMessages.add(g.message);
    }
    uiState.optimisticGuidance = uiState.optimisticGuidance.filter(
      (opt) => !seenKeys.has(opt.data?.request_key) && !seenMessages.has(opt.data?.message),
    );

    const combined = [...base, ...uiState.optimisticGuidance];
    return combined
      .map((item, idx) => ({
        item,
        idx,
        ms: parseTimestampMs(item.timestamp),
        opt: Boolean(item._optimistic),
      }))
      .sort((a, b) => {
        if (a.opt !== b.opt) return a.opt ? 1 : -1;
        const am = a.ms ?? 0;
        const bm = b.ms ?? 0;
        if (am !== bm) return am - bm;
        return a.idx - b.idx;
      })
      .map((entry) => entry.item);
  }

  function packTimelineItems(items) {
    const packs = [];
    for (const item of items) {
      const kind = String(item.kind || "");
      if (kind === "experiment") {
        const last = packs.at(-1);
        if (last && last.packKind === "runs") last.items.push(item);
        else packs.push({ packKind: "runs", items: [item] });
      } else if (kind === "swarm_event" || kind === "swarm_import") {
        const sid = item.data?.swarm_id || null;
        const last = packs.at(-1);
        const sameSwarm =
          last &&
          last.packKind === "swarm" &&
          (!sid || !last.swarmId || last.swarmId === sid);
        if (sameSwarm) {
          last.items.push(item);
          if (sid && !last.swarmId) last.swarmId = sid;
        } else {
          packs.push({ packKind: "swarm", swarmId: sid, items: [item] });
        }
      } else if (kind === "director") {
        packs.push({ packKind: "director", items: [item] });
      } else if (kind === "guidance") {
        packs.push({ packKind: "guidance", items: [item] });
      } else {
        packs.push({ packKind: "other", items: [item] });
      }
    }
    return packs;
  }

  // i18n-technical-start: SVG role avatar geometry and namespace constants
  const SVG_NS = "http://www.w3.org/2000/svg";
  const ROLE_AVATAR_SHAPES = {
    director: [
      ["circle", { cx: "12", cy: "12", r: "9" }],
      ["polygon", { points: "16.24 7.76 14.12 14.12 7.76 16.24 9.88 9.88 16.24 7.76" }],
    ],
    agent: [["polyline", { points: "22 12 18 12 15 20 9 4 6 12 2 12" }]],
    swarm: [
      ["circle", { cx: "18", cy: "5", r: "2.75" }],
      ["circle", { cx: "6", cy: "12", r: "2.75" }],
      ["circle", { cx: "18", cy: "19", r: "2.75" }],
      ["line", { x1: "8.5", y1: "10.7", x2: "15.5", y2: "6.3" }],
      ["line", { x1: "8.5", y1: "13.3", x2: "15.5", y2: "17.7" }],
    ],
    brief: [
      ["path", { d: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" }],
      ["polyline", { points: "14 2 14 8 20 8" }],
      ["line", { x1: "8", y1: "13", x2: "16", y2: "13" }],
      ["line", { x1: "8", y1: "17", x2: "13", y2: "17" }],
    ],
  };

  function roleAvatar(kind) {
    const safeKind = Object.prototype.hasOwnProperty.call(ROLE_AVATAR_SHAPES, kind) ? kind : "brief";
    const cls = safeKind === kind ? `study-chat-avatar is-${safeKind}` : "study-chat-avatar is-other";
    const wrap = el("span", undefined, cls);
    wrap.setAttribute("aria-hidden", "true");
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("class", "study-chat-avatar-svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    for (const [tag, attrs] of ROLE_AVATAR_SHAPES[safeKind]) {
      const shape = document.createElementNS(SVG_NS, tag);
      for (const [k, v] of Object.entries(attrs)) shape.setAttribute(k, v);
      svg.append(shape);
    }
    wrap.append(svg);
    return wrap;
  }
  // i18n-technical-end

  function renderMsgHead(senderKey, timestamp, extraBadge, senderExtraCls) {
    const head = el("div", undefined, "study-msg-head");
    const lead = el("div", undefined, "study-msg-head-lead");
    const senderCls = senderExtraCls ? `study-msg-sender ${senderExtraCls}` : "study-msg-sender";
    lead.append(el("span", SimjectureI18n.message(senderKey), senderCls));
    if (extraBadge) lead.append(extraBadge);
    head.append(lead);
    const stamp = formatShortTime(timestamp);
    if (stamp) head.append(el("time", stamp, "study-msg-time"));
    return head;
  }

  function renderOpeningBrief(ctx, uiState) {
    const { study, data } = ctx;
    const snap = data?.snapshot || {};
    const opening = el("section", undefined, "study-chat-row is-brief study-stream-opening");
    const bubble = el("div", undefined, "study-chat-bubble is-brief");
    bubble.append(renderMsgHead("workspace.studyLive.openingLabel", null, null, "study-opening-label"));

    const body = el("div", undefined, "study-msg-body");
    const questionText = String(study.question || snap.hypothesis || study.campaign_id || study.campaign);
    const isLong = questionText.length > 280;
    const briefKey = `brief-${study.campaign}`;
    const expanded = uiState?.openDetails?.has(briefKey);
    const prose = el(
      "p",
      questionText,
      isLong && !expanded ? "study-opening-prose is-clamped" : "study-opening-prose",
    );
    body.append(prose);
    if (isLong) {
      const toggle = el(
        "button",
        SimjectureI18n.message(expanded ? "workspace.studyLive.showLess" : "workspace.studyLive.showMore"),
        "study-brief-toggle",
      );
      toggle.type = "button";
      toggle.onclick = () => {
        if (uiState.openDetails.has(briefKey)) uiState.openDetails.delete(briefKey);
        else uiState.openDetails.add(briefKey);
        rerenderCampaign(study.campaign);
      };
      body.append(toggle);
    }
    if (study.parent_campaign) {
      const parent = el("a", SimjectureI18n.message("ui.continues-an-earlier-study"), "study-stream-parent-link");
      parent.href = safeHref(`/monitor?campaign=${encodeURIComponent(study.parent_campaign)}`, "#");
      body.append(parent);
    }
    bubble.append(body);
    opening.append(roleAvatar("brief"), bubble);
    return opening;
  }

  function renderRunsPack(pack, ctx, rightSlots) {
    const article = el("article", undefined, "study-msg-pack study-chat-row is-agent");
    article.dataset.packKind = "runs";
    const last = pack.items.at(-1);
    const count = pack.items.length;
    const running = pack.items.filter((it) => String(it.data?.status || it.status) === "running");
    const failed = pack.items.filter((it) =>
      ["failed", "timed_out", "partial"].includes(String(it.data?.status || it.status)),
    );
    const onlySt = String(pack.items[0]?.data?.status || pack.items[0]?.status || "queued");
    const badgeStatus = count === 1 ? onlySt : running.length ? "running" : failed.length ? "failed" : "completed";
    const statusPill = el(
      "span",
      count === 1
        ? SimjectureI18n.live(() => sentenceCase(SimjectureI18n.label(onlySt, onlySt.replaceAll("_", " "))))
        : SimjectureI18n.message("workspace.studyLive.packRunsCount", { count }),
      "study-live-badge",
    );
    statusPill.dataset.status = badgeStatus;

    const bubble = el("div", undefined, "study-chat-bubble is-agent");
    bubble.append(
      renderMsgHead(
        "workspace.studyLive.senderAgent",
        last?.timestamp || last?.data?.started_at || last?.data?.created_at,
        statusPill,
      ),
    );

    const body = el("div", undefined, "study-msg-body");
    const rest = pack.items.filter((it) => !running.includes(it) && !failed.includes(it)).reverse();
    const featured = [...running, ...failed, ...rest].slice(0, 3);
    if (featured.length) {
      body.append(
        el(
          "p",
          SimjectureI18n.live(() =>
            featured
              .map((it) => {
                const exp = it.data || {};
                const title = truncateText(
                  exp.purpose || it.title || exp.key || exp.id || "",
                  count === 1 ? 140 : 88,
                );
                const st = String(exp.status || it.status || "");
                if (count > 1 && (st === "running" || st === "failed" || st === "timed_out")) {
                  return `${title} (${SimjectureI18n.label(st, st.replaceAll("_", " "))})`;
                }
                return title;
              })
              .filter(Boolean)
              .join(" · "),
          ),
          "study-bubble-headline",
        ),
      );
    }

    const actions = el("div", undefined, "study-pack-actions");
    const openBtn = el(
      "button",
      SimjectureI18n.message("workspace.studyLive.viewInSimulations"),
      "study-pack-link",
    );
    openBtn.type = "button";
    openBtn.dataset.openRight = "simulations";
    openBtn.onclick = () => openRightTab(rightSlots, "simulations", ctx);
    actions.append(openBtn);
    body.append(actions);

    bubble.append(body);
    article.append(roleAvatar("agent"), bubble);
    return article;
  }

  function buildSwarmStatusBadge(counts, members, stoppedCount, failedCount, importOnly) {
    if (importOnly) {
      const b = el(
        "span",
        SimjectureI18n.live(() => sentenceCase(SimjectureI18n.label("verified", "verified"))),
        "study-live-badge",
      );
      b.dataset.status = "verified";
      return b;
    }
    const total = counts?.total || members.length || 0;
    const done = counts?.succeeded || 0;
    const active = counts?.active || 0;
    if (!total) return null;
    const badge = el(
      "span",
      SimjectureI18n.live(() => {
        const parts = [];
        if (active > 0) parts.push(SimjectureI18n.t("workspace.studyLive.swarmActiveCount", { count: active }));
        if (stoppedCount > 0) parts.push(SimjectureI18n.t("workspace.studyLive.swarmStoppedCount", { count: stoppedCount }));
        if (failedCount > 0) parts.push(SimjectureI18n.t("workspace.studyLive.swarmFailedCount", { count: failedCount }));
        if (parts.length) return parts.join(" · ");
        if (done >= total) return sentenceCase(SimjectureI18n.label("completed", "completed"));
        return SimjectureI18n.t("workspace.swarm.progressPill", { done, total });
      }),
      "study-live-badge",
    );
    badge.dataset.status =
      active > 0 ? "running" : failedCount > 0 ? "failed" : stoppedCount > 0 && !done ? "stopped" : "completed";
    return badge;
  }

  function renderSwarmPack(pack, ctx, uiState, rightSlots) {
    const campaign = ctx.study.campaign;
    const liveSwarm = ctx.data?.live?.swarm || {};
    const swarms = liveSwarm.swarms || [];
    const swarmId = pack.swarmId || pack.items.map((it) => it.data?.swarm_id).find(Boolean) || null;
    const lifecycleItem = pack.items.find((it) => it.kind === "swarm_event") || null;
    const importItems = pack.items.filter((it) => it.kind === "swarm_import");
    const firstImp = importItems[0]?.data || null;
    const matchedByWorker =
      !swarmId && firstImp && (firstImp.worker_id || firstImp.worker_name)
        ? swarms.find((s) =>
            (s.members || []).some(
              (m) =>
                (firstImp.worker_id && m.id === firstImp.worker_id) ||
                (firstImp.worker_name && m.name === firstImp.worker_name),
            ),
          ) || null
        : null;
    const matched =
      (swarmId && swarms.find((s) => s.id === swarmId)) ||
      matchedByWorker ||
      (lifecycleItem ? findActiveSwarm(liveSwarm, uiState.selectedSwarmId) || swarms[0] || null : null);

    const counts = matched?.counts || lifecycleItem?.data?.counts || (lifecycleItem ? liveSwarm.counts : null) || null;
    const members = matched?.members || [];
    const stoppedCount =
      (counts?.stopped || 0) +
      (counts?.cancelled || 0) +
      (counts?.stopped == null && counts?.cancelled == null
        ? members.filter((m) => ["stopped", "cancelled"].includes(String(m.status || ""))).length
        : 0);
    const failedCount = counts?.failed ?? members.filter((m) => String(m.status || "") === "failed").length;
    const importOnly = !lifecycleItem && importItems.length > 0;

    const article = el("article", undefined, "study-msg-pack study-chat-row is-swarm");
    article.dataset.packKind = "swarm";
    const last = pack.items.at(-1);
    const bubble = el("div", undefined, "study-chat-bubble is-swarm");
    bubble.append(
      renderMsgHead(
        "workspace.studyLive.senderSwarm",
        last?.timestamp || last?.data?.timestamp || last?.data?.imported_at,
        buildSwarmStatusBadge(counts, members, stoppedCount, failedCount, importOnly),
      ),
    );

    const body = el("div", undefined, "study-msg-body");
    const total = counts?.total || members.length || 0;
    const done = counts?.succeeded || 0;
    const active = counts?.active || 0;

    if (importOnly) {
      const imp = importItems[0].data || {};
      body.append(
        el(
          "p",
          SimjectureI18n.message("workspace.studyLive.swarmImportTitle", {
            artifact: imp.artifact || "",
            destination: imp.destination || "",
          }),
          "study-bubble-headline",
        ),
      );
      if (importItems.length > 1) {
        body.append(
          el(
            "p",
            SimjectureI18n.live(() =>
              importItems
                .slice(1, 3)
                .map((x) =>
                  SimjectureI18n.t("workspace.studyLive.swarmImportTitle", {
                    artifact: x.data?.artifact || "",
                    destination: x.data?.destination || "",
                  }),
                )
                .join(" · "),
            ),
            "study-pack-highlights",
          ),
        );
      }
    } else {
      body.append(
        el(
          "p",
          SimjectureI18n.live(() => {
            const titleText =
              matched?.title ||
              pack.items.map((it) => it.data?.swarm_title).find(Boolean) ||
              swarmId ||
              SimjectureI18n.t("workspace.swarm.defaultTitle");
            if (total > 0) {
              return `${titleText} · ${SimjectureI18n.t("workspace.swarm.progressPill", { done, total })}`;
            }
            return String(titleText);
          }),
          "study-bubble-headline",
        ),
      );
      if (total > 0) {
        const pct = Math.max(0, Math.min(100, Math.round((done / total) * 100)));
        const track = el("div", undefined, active > 0 ? "study-swarm-progress is-running" : "study-swarm-progress");
        track.setAttribute("role", "progressbar");
        track.setAttribute("aria-valuenow", String(done));
        track.setAttribute("aria-valuemin", "0");
        track.setAttribute("aria-valuemax", String(total));
        const fill = el(
          "span",
          undefined,
          pct === 0 && active > 0 ? "study-swarm-progress-fill is-zero" : "study-swarm-progress-fill",
        );
        fill.style.width = `${pct}%`;
        track.append(fill);
        body.append(track);
      }
      if (importItems.length) {
        body.append(
          el(
            "p",
            SimjectureI18n.live(() =>
              importItems
                .slice(0, 2)
                .map((x) =>
                  `${SimjectureI18n.t("workspace.studyLive.swarmImportTitle", {
                    artifact: x.data?.artifact || "",
                    destination: x.data?.destination || "",
                  })} (${SimjectureI18n.label("verified", "verified")})`,
                )
                .join(" · "),
            ),
            "study-pack-highlights",
          ),
        );
      }
    }

    if (hasSwarmSurface(ctx.data?.live, ctx.hosted)) {
      const actions = el("div", undefined, "study-pack-actions");
      const openBtn = el(
        "button",
        SimjectureI18n.message("workspace.studyLive.inspectSwarmSidebar"),
        "study-pack-link",
      );
      openBtn.type = "button";
      openBtn.dataset.openRight = "swarm";
      openBtn.onclick = () => {
        if (matched?.id || swarmId) uiState.selectedSwarmId = matched?.id || swarmId;
        uiState.swarmTab = "agents";
        openRightTab(rightSlots, "swarm", ctx);
        rerenderCampaign(campaign);
      };
      actions.append(openBtn);
      body.append(actions);
    }

    bubble.append(body);
    article.append(roleAvatar("swarm"), bubble);
    return article;
  }

  function renderDirectorDetailsBody(d, fullRationale, headline) {
    const inner = el("div", undefined, "study-bubble-details-body");
    if (fullRationale && fullRationale !== headline) {
      inner.append(el("p", fullRationale, "study-live-event-body"));
    }
    if (d.budget_feasibility || d.scientific_feasibility) {
      const badges = el("div", undefined, "study-director-badges");
      badges.append(
        el(
          "span",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.budget-science", {
              p0: SimjectureI18n.t("ui.director"),
              p1: feasibilityLabel(d.budget_feasibility),
              p2: feasibilityLabel(d.scientific_feasibility),
            }),
          ),
          "study-live-chip",
        ),
      );
      inner.append(badges);
    }
    if ((d.swarm_control_actions || []).length) {
      const chips = el("div", undefined, "study-live-chips");
      for (const act of d.swarm_control_actions) {
        chips.append(
          el(
            "span",
            SimjectureI18n.live(
              () =>
                SimjectureI18n.t("monitor.directorSwarmAction", {
                  target: act.worker_id || act.swarm_id || SimjectureI18n.t("workspace.swarm.tab"),
                  status: SimjectureI18n.label(
                    act.status || "stopped",
                    String(act.status || "stopped").replaceAll("_", " "),
                  ),
                }) + (act.error ? ` · ${act.error}` : ""),
            ),
            "study-live-chip study-live-chip-warn",
          ),
        );
      }
      inner.append(chips);
    }
    for (const act of d.control_actions || []) {
      inner.append(
        el(
          "p",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.stop-requested-partial-data-retained-when-available", {
              p0: act.experiment || "",
              p1: SimjectureI18n.label(act.status),
              p2: act.cancellation_confirmed
                ? SimjectureI18n.t("ui.stop-confirmed")
                : SimjectureI18n.t("ui.awaiting-confirmation"),
              p3: act.error ? SimjectureI18n.t("ui.recorded-control-error", { p0: act.error }) : "",
            }),
          ),
          "study-live-event-sub",
        ),
      );
    }
    if (d.next_action) {
      inner.append(
        el("p", SimjectureI18n.message("ui.next-action", { p0: d.next_action }), "study-live-event-sub"),
      );
    }
    if (d.acknowledgement) {
      inner.append(
        el(
          "p",
          SimjectureI18n.live(
            () =>
              SimjectureI18n.t("workspace.studyLive.directorAck", {
                response: SimjectureI18n.label(
                  d.acknowledgement.response,
                  String(d.acknowledgement.response ?? "").replaceAll("_", " "),
                ),
              }) + (d.acknowledgement.reason ? ` — ${d.acknowledgement.reason}` : ""),
          ),
          "study-live-event-ack",
        ),
      );
    }
    return inner;
  }

  function renderDirectorPack(item, uiState) {
    const d = item.data || {};
    const decision = String(d.decision || item.status || "continue");
    const article = el("article", undefined, "study-msg-pack study-chat-row is-director");
    article.dataset.packKind = "director";

    const decBadge = el(
      "span",
      SimjectureI18n.live(() =>
        decision === "replan"
          ? SimjectureI18n.t("ui.stop-replan")
          : SimjectureI18n.t("ui.continue-strategy"),
      ),
      "study-live-badge",
    );
    decBadge.dataset.status = decision;

    const bubble = el("div", undefined, "study-chat-bubble is-director");
    bubble.append(
      renderMsgHead("workspace.studyLive.senderDirector", item.timestamp || d.created_at, decBadge),
    );

    const body = el("div", undefined, "study-msg-body");
    const fullRationale = String(d.rationale || "").trim();
    const headline = extractFirstSentence(fullRationale || d.next_action || "", 150);
    if (headline) body.append(el("p", headline, "study-bubble-headline"));

    const detailsBody = renderDirectorDetailsBody(d, fullRationale, headline);
    if (detailsBody.childElementCount) {
      const stopCount = (d.swarm_control_actions || []).length + (d.control_actions || []).length;
      const detailId = String(d.id || item.id || d.created_at || item.timestamp || "0");
      const details = bindDisclosureState(
        el("details", undefined, "study-bubble-details"),
        `director:${detailId}`,
        uiState,
      );
      details.append(
        el(
          "summary",
          stopCount > 0
            ? SimjectureI18n.message("workspace.studyLive.directorDetailsStops", { count: stopCount })
            : SimjectureI18n.message("workspace.studyLive.directorDetails"),
          "study-bubble-details-summary",
        ),
        detailsBody,
      );
      body.append(details);
    }

    bubble.append(body);
    article.append(roleAvatar("director"), bubble);
    return article;
  }

  function renderGuidancePack(item) {
    const g = item.data || {};
    const applied = Boolean(g.delivered_at || item.status === "applied");
    const article = el("article", undefined, "study-msg-pack study-chat-row is-user");
    article.dataset.packKind = "guidance";
    const badge = el(
      "span",
      SimjectureI18n.message(
        applied ? "workspace.studyLive.guidanceApplied" : "workspace.studyLive.guidanceQueued",
      ),
      "study-live-badge",
    );
    badge.dataset.status = applied ? "applied" : "queued";
    const bubble = el("div", undefined, "study-chat-bubble is-user");
    bubble.append(renderMsgHead("workspace.studyLive.senderYou", item.timestamp || g.created_at, badge));
    const body = el("div", undefined, "study-msg-body");
    const msg = String(g.message || item.title || item.summary || "");
    if (msg) body.append(el("p", msg, "study-guidance-body"));
    bubble.append(body);
    article.append(bubble);
    return article;
  }

  function renderFinishedPack(ctx, uiState, status, rightSlots) {
    const { study, data, project, readonly } = ctx;
    const campaign = study.campaign;
    const report = data?.report || {};
    const verdicts = (report.reviews || []).filter((r) => r?.verdict);
    const hasApproved = verdicts.some((r) => r.verdict?.decision === "approved");

    const article = el("article", undefined, "study-msg-pack study-chat-row is-finished");
    article.dataset.packKind = "finished";
    const bubble = el("div", undefined, "study-chat-bubble is-finished");
    bubble.dataset.status = status;

    const head = el("div", undefined, "study-msg-head");
    const lead = el("div", undefined, "study-msg-head-lead");
    const dot = el("span", undefined, "study-finished-dot");
    dot.dataset.status = hasApproved ? "completed" : status;
    dot.setAttribute("aria-hidden", "true");
    const pill = el(
      "span",
      hasApproved
        ? SimjectureI18n.message("ui.accepted")
        : SimjectureI18n.live(() => sentenceCase(SimjectureI18n.label(status, status.replaceAll("_", " ")))),
      "study-live-badge",
    );
    pill.dataset.status = hasApproved ? "completed" : status;
    lead.append(
      dot,
      el(
        "strong",
        SimjectureI18n.message(
          status === "completed"
            ? "ui.all-model-actions-have-ended"
            : "ui.study-stopped-before-an-accepted-outcome-the-report-records-the-part",
        ),
        "study-live-finished-label",
      ),
      pill,
    );
    head.append(lead);
    bubble.append(head);

    const body = el("div", undefined, "study-msg-body");
    if (verdicts.length) {
      const vBox = el("div", undefined, "study-live-verdicts");
      for (const review of verdicts) {
        const v = review.verdict;
        vBox.append(
          el(
            "p",
            SimjectureI18n.live(() =>
              SimjectureI18n.t("workspace.reviewVerdictSummary", {
                decision:
                  v.decision === "approved"
                    ? SimjectureI18n.t("ui.accepted")
                    : SimjectureI18n.t("ui.more-evidence-needed"),
                disposition: SimjectureI18n.label(v.disposition),
                rationale: v.rationale || "",
              }),
            ),
            "study-live-verdict",
          ),
        );
      }
      body.append(vBox);
    }

    if (data?.results) {
      const preview = summarizeMarkdownPreview(data.results, 280);
      if (preview) body.append(el("p", preview, "study-finished-results-preview"));
    }

    const row = el("div", undefined, "study-live-finished-row");
    const returnLink = el(
      "a",
      SimjectureI18n.live(() =>
        study.report_turn
          ? SimjectureI18n.t("ui.read-the-agent-s-explanation-in-conversation")
          : SimjectureI18n.t("ui.return-to-the-conversation"),
      ),
      "secondary study-live-return-link",
    );
    const defaultProjectHref =
      "#" +
      new URLSearchParams({
        project: project?.id || "",
        view: "interactive",
        study: study.campaign,
        ...(study.report_turn ? { turn: study.report_turn } : {}),
      }).toString();
    returnLink.href = safeHref(ctx.projectHref, defaultProjectHref);
    row.append(returnLink);

    if (!study.explain_on_finish && !study.report_turn) {
      const explainBtn = el(
        "button",
        SimjectureI18n.message("ui.explain-in-conversation"),
        "secondary study-live-explain-btn",
      );
      explainBtn.type = "button";
      explainBtn.disabled = Boolean(readonly);
      explainBtn.onclick = () => ctx.onExplain?.(explainBtn, study);
      row.append(explainBtn);
    }

    const detailsBtn = el(
      "button",
      SimjectureI18n.live(() => `${SimjectureI18n.t("ui.study-details")} →`),
      "study-pack-link study-finished-details-link",
    );
    detailsBtn.type = "button";
    detailsBtn.dataset.openRight = "study";
    detailsBtn.onclick = () => {
      uiState.openDetails.add(`results-${campaign}`);
      openRightTab(rightSlots, "study", ctx);
      rerenderCampaign(campaign);
    };
    row.append(detailsBtn);

    body.append(row);
    bubble.append(body);
    article.append(bubble);
    return article;
  }

  function renderCenterStream(ctx, uiState, status, items, rightSlots) {
    const live = ctx.data?.live || {};
    const terminal = isTerminal(status);
    const frag = document.createDocumentFragment();
    const feed = el("div", undefined, "study-stream-feed");

    feed.append(renderOpeningBrief(ctx, uiState));

    if (!items.length && !terminal) {
      feed.append(
        el("p", SimjectureI18n.message("workspace.studyLive.streamEmpty"), "field-help study-live-empty"),
      );
    } else {
      for (const pack of packTimelineItems(items)) {
        if (pack.packKind === "runs") {
          feed.append(renderRunsPack(pack, ctx, rightSlots));
        } else if (pack.packKind === "swarm") {
          feed.append(renderSwarmPack(pack, ctx, uiState, rightSlots));
        } else if (pack.packKind === "director") {
          feed.append(renderDirectorPack(pack.items[0], uiState));
        } else if (pack.packKind === "guidance") {
          feed.append(renderGuidancePack(pack.items[0]));
        } else {
          const item = pack.items[0];
          const card = el("article", undefined, "study-msg-pack study-chat-row is-other");
          card.dataset.packKind = "other";
          const bubble = el("div", undefined, "study-chat-bubble is-other");
          const body = el("div", undefined, "study-msg-body");
          body.append(el("strong", String(item.title || item.kind || ""), "study-bubble-headline"));
          if (item.summary) body.append(el("p", String(item.summary), "study-live-event-body"));
          bubble.append(body);
          card.append(roleAvatar("other"), bubble);
          feed.append(card);
        }
      }
    }

    if (terminal) {
      feed.append(renderFinishedPack(ctx, uiState, status, rightSlots));
    }

    frag.append(feed);
    const alerts = renderStreamAlerts(live);
    if (alerts) frag.append(alerts);
    if (!terminal) frag.append(renderNowBar(live, status));
    return frag;
  }

  function composerTargetSpecs(live, hosted, preferredSwarmId) {
    const specs = [{ value: "lead", key: "workspace.studyLive.targetLead", params: {} }];
    if (hosted) return specs;
    const activeSwarm = findActiveSwarm(live?.swarm, preferredSwarmId);
    if (!activeSwarm) return specs;
    specs.push({
      value: `swarm:${activeSwarm.id}:all`,
      key: "workspace.studyLive.targetSwarmAll",
      params: {},
    });
    const seen = new Set();
    for (const member of activeSwarm.members || []) {
      if (!isWorkerActive(member)) continue;
      const worker = String(member.name || member.id || "");
      if (!worker || seen.has(worker)) continue;
      seen.add(worker);
      specs.push({
        value: `swarm:${activeSwarm.id}:${worker}`,
        key: "workspace.studyLive.targetSwarmWorker",
        params: { worker },
      });
    }
    return specs;
  }

  function setComposerError(errEl, uiState, message) {
    const clean = String(message || "").trim();
    if (uiState) uiState.composerError = clean;
    if (!errEl) return;
    if (errEl.textContent !== clean) errEl.textContent = clean;
    errEl.hidden = !clean;
  }

  async function submitComposer(form, textarea, select, sendBtn, errEl) {
    const ctx = form._ctx;
    const readOnlyBlocked = Boolean(!ctx || ctx.hosted || ctx.readonly);
    if (readOnlyBlocked) return;
    const campaign = ctx.study.campaign;
    const uiState = getCampaignState(campaign);
    const text = textarea.value.trim();
    if (!text) return;

    const isSlashBtw = /^\/btw(?:\s|$)/i.test(text);
    if (isSlashBtw && window.WorkspaceRefs?.tryHandleSlashText?.(text, { campaign })) {
      uiState.composerDraft = "";
      uiState.composerCaret = [0, 0];
      textarea.value = "";
      textarea.style.height = "";
      setComposerError(errEl, uiState, "");
      return;
    }

    if (uiState.composerSubmitting) return;
    const terminal = Boolean(form._terminal);
    const canFollowUp =
      terminal && !readOnlyBlocked && typeof ctx.onContinueFromChat === "function";
    if (terminal && !canFollowUp) return;

    const draft = textarea.value;
    setComposerError(errEl, uiState, "");
    uiState.composerDraft = "";
    uiState.composerCaret = [0, 0];
    textarea.value = "";
    textarea.style.height = "";
    autoSizeTextarea(textarea);
    uiState.composerSubmitting = true;
    sendBtn.disabled = true;
    if (canFollowUp) SimjectureI18n.apply(form);

    try {
      if (terminal && canFollowUp) {
        await ctx.onContinueFromChat(campaign, text);
        return;
      }
      const target = select.value || "lead";
      if (target === "lead") {
        const requestKey =
          globalThis.crypto?.randomUUID?.() ||
          `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
        await ctx.api("study-guidance", {
          campaign,
          message: text,
          request_key: requestKey,
        });
        uiState.optimisticGuidance.push({
          id: `opt:${requestKey}`,
          kind: "guidance",
          timestamp: new Date().toISOString(),
          status: "queued",
          title: text,
          summary: text,
          _optimistic: true,
          data: {
            id: requestKey,
            request_key: requestKey,
            message: text,
            created_at: Date.now() / 1000,
            delivered_at: null,
          },
        });
        uiState.forceScrollBottom = true;
        setInlineFeedback(campaign, SimjectureI18n.message("workspace.studyLive.queuedFeedback"));
        ctx.toast?.(SimjectureI18n.message("ui.guidance-queued-for-the-next-agent-checkpoint"));
        await ctx.onRefresh?.();
      } else if (target.startsWith("swarm:")) {
        const parts = target.split(":");
        const swarmId = parts[1] || "";
        const recipient = parts.slice(2).join(":") || "all";
        const res = await ctx.api("study-swarm-control", {
          campaign,
          action: "post_board",
          swarm_id: swarmId,
          recipient,
          message: text,
          steer_live: true,
        });
        const steered =
          res?.result?.steered_workers?.length || res?.steered_workers?.length || 0;
        const notice = steered
          ? SimjectureI18n.message("workspace.swarm.steeredWorkersNotice", { count: steered })
          : SimjectureI18n.message("workspace.swarm.boardPostedNotice");
        setInlineFeedback(campaign, notice);
        ctx.toast?.(notice);
        await ctx.onRefresh?.();
      }
    } catch (error) {
      const errMsg = error?.message || String(error);
      if (!uiState.composerDraft) {
        uiState.composerDraft = draft;
        if (textarea.isConnected && !textarea.value) {
          textarea.value = draft;
          autoSizeTextarea(textarea);
        }
      }
      setComposerError(errEl, uiState, errMsg);
      ctx.toast?.(errMsg, true);
    } finally {
      uiState.composerSubmitting = false;
      if (form.isConnected && sendBtn.isConnected && textarea.isConnected) {
        const curBlocked = Boolean(!form._ctx || form._ctx.hosted || form._ctx.readonly);
        const curCanFollowUp =
          Boolean(form._terminal) &&
          !curBlocked &&
          typeof form._ctx?.onContinueFromChat === "function";
        const disabled = curBlocked || (Boolean(form._terminal) && !curCanFollowUp);
        textarea.disabled = disabled;
        sendBtn.disabled = disabled;
        SimjectureI18n.apply(form);
      } else {
        rerenderCampaign(campaign);
      }
    }
  }

  function createComposerForm(campaign, uiState) {
    const form = el("form", undefined, "study-live-composer");
    form.dataset.campaign = campaign;
    SimjectureI18n.attribute(form, "aria-label", () =>
      SimjectureI18n.t("workspace.studyLive.composerLabel"),
    );

    const topBar = el("div", undefined, "study-steering-bar-header");
    const modeTag = el(
      "span",
      SimjectureI18n.live(() =>
        SimjectureI18n.t(
          form._canFollowUp
            ? "workspace.studyLive.followupTag"
            : form._terminal
              ? "workspace.studyLive.steeringTagEnded"
              : uiState.composerTarget === "lead"
                ? "workspace.studyLive.steeringTagLead"
                : "workspace.studyLive.steeringTagSwarm",
        ),
      ),
      "study-steering-mode-tag",
    );
    const feedbackEl = el("div", undefined, "study-live-composer-feedback");
    feedbackEl.setAttribute("role", "status");
    feedbackEl.setAttribute("aria-live", "polite");
    feedbackEl.hidden = true;
    topBar.append(modeTag, feedbackEl);

    const row = el("div", undefined, "study-live-composer-row");
    const select = el("select", undefined, "study-live-composer-target");
    SimjectureI18n.attribute(select, "aria-label", () =>
      SimjectureI18n.t("workspace.studyLive.composerTargetLabel"),
    );
    const inputWrap = el("div", undefined, "study-live-composer-input-wrap");
    const textarea = el("textarea", undefined, "study-live-composer-input");
    textarea.rows = 1;
    textarea.maxLength = 8000;
    const sendBtn = el(
      "button",
      SimjectureI18n.live(() =>
        SimjectureI18n.t(
          form._canFollowUp
            ? uiState.composerSubmitting
              ? "workspace.studyLive.continuing"
              : "workspace.studyLive.continueBtn"
            : uiState.composerTarget === "lead"
              ? "workspace.studyLive.composerQueueGuidance"
              : "workspace.studyLive.composerSteerSwarm",
        ),
      ),
      "study-live-composer-send",
    );
    sendBtn.type = "submit";

    const footer = el("div", undefined, "study-live-composer-footer");
    const hintEl = el(
      "span",
      SimjectureI18n.message("workspace.studyLive.composerHint"),
      "study-live-composer-hint",
    );
    const errEl = el("p", undefined, "study-live-composer-error");
    errEl.setAttribute("role", "alert");
    errEl.hidden = true;
    footer.append(hintEl, errEl);

    select.onchange = () => {
      uiState.composerTarget = select.value || "lead";
      form.dataset.targetMode = form._canFollowUp
        ? "followup"
        : form._terminal
          ? "ended"
          : uiState.composerTarget === "lead"
            ? "lead"
            : "swarm";
      SimjectureI18n.apply(form);
    };
    const captureCaret = () => {
      uiState.composerDraft = textarea.value;
      uiState.composerCaret = [textarea.selectionStart, textarea.selectionEnd];
    };
    textarea.oninput = () => {
      captureCaret();
      autoSizeTextarea(textarea);
      if (uiState.composerError) setComposerError(errEl, uiState, "");
    };
    textarea.onblur = () => {
      captureCaret();
      if (!textarea.value) textarea.style.height = "";
    };
    textarea.onkeyup = captureCaret;
    textarea.onmouseup = captureCaret;
    textarea.onselect = captureCaret;
    textarea.onkeydown = (event) => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
        event.preventDefault();
        form.requestSubmit();
      }
    };
    form.onsubmit = (event) => {
      event.preventDefault();
      submitComposer(form, textarea, select, sendBtn, errEl);
    };

    SimjectureI18n.attribute(textarea, "placeholder", () =>
      SimjectureI18n.t(
        form._canFollowUp
          ? "workspace.studyLive.followupPlaceholder"
          : form._terminal
            ? "workspace.studyLive.composerEndedPlaceholder"
            : uiState.composerTarget === "lead"
              ? "workspace.studyLive.composerLeadPlaceholder"
              : "workspace.studyLive.composerSwarmPlaceholder",
      ),
    );
    inputWrap.append(textarea, sendBtn);
    row.append(select, inputWrap);
    form.append(topBar, row, footer);
    form._els = { modeTag, feedbackEl, select, textarea, sendBtn, hintEl, errEl };
    return form;
  }

  function syncComposerSlot(slot, ctx, uiState, status) {
    const { study, data, readonly, hosted } = ctx;
    const readOnlyBlocked = Boolean(readonly || hosted);
    if (readOnlyBlocked) {
      slot.replaceChildren();
      return;
    }
    const campaign = study.campaign;
    const terminal = isTerminal(status);
    const canFollowUp =
      terminal && !readOnlyBlocked && typeof ctx.onContinueFromChat === "function";
    const disabled = readOnlyBlocked || (terminal && !canFollowUp);
    let form = slot.querySelector(":scope > form.study-live-composer");
    let newlyCreated = false;

    if (!form || form.dataset.campaign !== campaign) {
      newlyCreated = true;
      form = createComposerForm(campaign, uiState);
      slot.replaceChildren(form);
    }

    form._ctx = ctx;
    form._terminal = terminal;
    form._canFollowUp = canFollowUp;
    const { feedbackEl, select, textarea, sendBtn, errEl } = form._els;
    if (!form._slashBtwBound && typeof window.WorkspaceRefs?.bindSlashBtw === "function") {
      window.WorkspaceRefs.bindSlashBtw(textarea, form, {
        getCampaign: () => form._ctx?.study?.campaign || form.dataset.campaign || campaign,
      });
      form._slashBtwBound = true;
    }

    const specs = composerTargetSpecs(data?.live, hosted, uiState.selectedSwarmId);
    const sig = specs.map((s) => s.value).join("\n");
    if (form.dataset.targetSig !== sig) {
      form.dataset.targetSig = sig;
      select.replaceChildren();
      for (const spec of specs) {
        const opt = new Option("", spec.value);
        SimjectureI18n.bindText(opt, () => SimjectureI18n.t(spec.key, spec.params));
        select.add(opt);
      }
    }

    const validTarget = specs.some((s) => s.value === uiState.composerTarget)
      ? uiState.composerTarget
      : "lead";
    uiState.composerTarget = validTarget;
    if (select.value !== validTarget) select.value = validTarget;

    form.classList.toggle("is-followup", canFollowUp);
    form.dataset.terminal = String(terminal);
    form.dataset.targetMode = canFollowUp
      ? "followup"
      : terminal
        ? "ended"
        : validTarget === "lead"
          ? "lead"
          : "swarm";
    select.hidden = canFollowUp;
    select.disabled = terminal;
    textarea.disabled = disabled;
    sendBtn.disabled = disabled || uiState.composerSubmitting;
    SimjectureI18n.apply(form);

    if (uiState.inlineFeedback?.text) {
      feedbackEl.hidden = false;
      SimjectureI18n.content(feedbackEl, uiState.inlineFeedback.text);
    } else {
      feedbackEl.hidden = true;
    }
    setComposerError(errEl, uiState, uiState.composerError || "");

    if (newlyCreated) {
      textarea.value = uiState.composerDraft || "";
      autoSizeTextarea(textarea);
      if (uiState.composerFocused && !disabled) {
        textarea.focus({ preventScroll: true });
        if (Array.isArray(uiState.composerCaret)) {
          const [start, end] = uiState.composerCaret;
          try {
            textarea.setSelectionRange(start ?? textarea.value.length, end ?? textarea.value.length);
          } catch {}
        }
      }
    } else if (document.activeElement !== textarea && textarea.value !== uiState.composerDraft) {
      textarea.value = uiState.composerDraft || "";
      autoSizeTextarea(textarea);
    }
  }

  function collectExperiments(live) {
    let list = Array.isArray(live?.experiments) ? [...live.experiments] : [];
    if (!list.length && Array.isArray(live?.timeline)) {
      list = live.timeline
        .filter((item) => item.kind === "experiment")
        .map((item) => ({
          id: item.data?.id || String(item.id || "").replace(/^exp:/, ""),
          ...(item.data || {}),
        }));
    }
    return list
      .map((exp, idx) => ({
        exp,
        idx,
        ms: parseTimestampMs(exp.started_at || exp.created_at || exp.finished_at) ?? 0,
      }))
      .sort((a, b) => (b.ms !== a.ms ? b.ms - a.ms : b.idx - a.idx))
      .map((x) => x.exp);
  }

  function renderRunDetail(exp, ctx, uiState, fmtBytes) {
    const campaign = ctx.study.campaign;
    const expId = String(exp.id || "");
    const expStatus = String(exp.status || "queued");
    const detail = el("div", undefined, "study-run-detail");

    const head = el("div", undefined, "study-run-detail-head");
    head.append(el("h4", String(exp.purpose || exp.key || expId), "study-run-detail-title"));
    const badge = el("span", statusLabel(expStatus), "study-live-badge");
    badge.dataset.status = expStatus;
    head.append(badge);
    detail.append(head);

    const chips = el("div", undefined, "study-live-chips");
    const returncode = exp.returncode ?? exp.execution?.returncode;
    const elapsed = exp.elapsed_seconds ?? exp.execution?.wall_seconds;
    if (exp.stage) chips.append(el("span", statusLabel(exp.stage), "study-live-chip"));
    if (returncode != null) {
      chips.append(
        el("span", SimjectureI18n.message("workspace.studyLive.exitCode", { code: returncode }), "study-live-chip"),
      );
    }
    if (elapsed != null) {
      chips.append(el("span", formatDuration(elapsed), "study-live-chip"));
    }
    if (exp.machine) chips.append(el("span", String(exp.machine), "study-live-chip"));
    if (chips.childElementCount) detail.append(chips);

    if (expStatus === "running" || expStatus === "queued") {
      const actions = el("div", undefined, "study-run-detail-actions");
      const refreshBtn = el(
        "button",
        SimjectureI18n.message("workspace.studyLive.refreshConsole"),
        "quiet study-live-console-refresh",
      );
      refreshBtn.type = "button";
      refreshBtn.onclick = () => fetchExperimentConsole(campaign, expId, ctx, true);
      actions.append(refreshBtn);
      detail.append(actions);
    }

    if (exp.command) {
      const cmd = el("code", String(exp.command), "study-live-cmd");
      cmd.title = String(exp.command);
      detail.append(cmd);
    }
    if (exp.error) {
      detail.append(el("p", String(exp.error), "study-live-event-error"));
    }
    if (exp.outputs && typeof exp.outputs === "object" && !Array.isArray(exp.outputs)) {
      const entries = Object.entries(exp.outputs).slice(0, 8);
      if (entries.length) {
        const outBox = el("div", undefined, "study-live-outputs");
        for (const [k, v] of entries) {
          const val = v != null && typeof v === "object" ? JSON.stringify(v) : String(v ?? "");
          outBox.append(el("span", `${k}=${val}`, "study-live-output-chip"));
        }
        detail.append(outBox);
      }
    }

    const cached = uiState.consoleCache.get(expId);
    const artifacts = exp.artifacts?.length ? exp.artifacts : cached?.data?.artifacts || [];
    const artEl = renderArtifactLinks(campaign, artifacts, fmtBytes);
    if (artEl) detail.append(artEl);

    const box = el("div", undefined, "study-live-console-box");
    if (!cached || cached.loading) {
      box.append(el("p", SimjectureI18n.message("ui.loading-the-bounded-console-record"), "field-help"));
    } else if (cached.error) {
      box.append(
        el(
          "p",
          SimjectureI18n.message("ui.execution-console-unavailable", { p0: cached.error }),
          "study-live-event-error",
        ),
      );
    } else {
      const text =
        cached.data?.console_excerpt ||
        [cached.data?.stdout, cached.data?.stderr].filter(Boolean).join("\n");
      if (cached.data?.truncated) {
        box.append(
          el(
            "p",
            SimjectureI18n.message("workspace.studyLive.consoleTruncated", {
              stdout: fmtBytes(cached.data.stdout_bytes || 0),
              stderr: fmtBytes(cached.data.stderr_bytes || 0),
            }),
            "field-help study-live-console-meta",
          ),
        );
      }
      if (text) {
        const pre = el("pre", undefined, "study-live-console-pre");
        pre.textContent = text;
        box.append(pre);
      } else {
        box.append(
          el("p", SimjectureI18n.message("ui.no-console-excerpt-was-retained-for-this-execution"), "field-help"),
        );
      }
    }
    detail.append(box);
    return detail;
  }

  function renderInspectorRuns(ctx, uiState, experiments, fmtBytes) {
    const campaign = ctx.study.campaign;
    const section = el("section", undefined, "study-inspector-runs");
    if (!experiments.length) {
      section.append(
        el("p", SimjectureI18n.message("workspace.studyLive.runsEmpty"), "field-help study-live-empty"),
      );
      return section;
    }

    const selectedExp =
      experiments.find((e) => String(e.id || "") === uiState.selectedExperimentId) || null;
    const list = el("div", undefined, selectedExp ? "study-runs-list has-selection" : "study-runs-list");

    for (const exp of experiments) {
      const expId = String(exp.id || "");
      const expStatus = String(exp.status || "queued");
      const isSelected = Boolean(selectedExp && expId === uiState.selectedExperimentId);
      const row = el("button", undefined, isSelected ? "study-run-row is-selected" : "study-run-row");
      row.type = "button";
      row.dataset.experimentId = expId;
      row.dataset.status = expStatus;
      row.setAttribute("aria-pressed", String(isSelected));

      const top = el("div", undefined, "study-run-row-top");
      const dot = el("span", undefined, "study-run-dot");
      dot.dataset.status = expStatus;
      dot.setAttribute("aria-hidden", "true");
      const badge = el("span", statusLabel(expStatus), "study-live-badge");
      badge.dataset.status = expStatus;
      top.append(dot, el("span", String(exp.purpose || exp.key || expId), "study-run-row-title"), badge);
      row.append(top);

      const meta = el("div", undefined, "study-run-row-meta");
      const returncode = exp.returncode ?? exp.execution?.returncode;
      const elapsed = exp.elapsed_seconds ?? exp.execution?.wall_seconds;
      if (exp.stage) meta.append(el("span", statusLabel(exp.stage)));
      if (returncode != null) {
        meta.append(el("span", SimjectureI18n.message("workspace.studyLive.exitCode", { code: returncode })));
      }
      if (elapsed != null) meta.append(el("span", formatDuration(elapsed)));
      const stamp = formatShortTime(exp.started_at || exp.created_at);
      if (stamp) meta.append(el("time", stamp));
      if (meta.childElementCount) row.append(meta);

      row.onclick = () => {
        uiState.selectedExperimentId = expId;
        rerenderCampaign(campaign);
        fetchExperimentConsole(campaign, expId, ctx, false);
      };
      list.append(row);
    }
    section.append(list);

    if (selectedExp) {
      section.append(renderRunDetail(selectedExp, ctx, uiState, fmtBytes));
    } else {
      const emptyDetail = el("div", undefined, "study-run-detail study-run-detail-empty");
      emptyDetail.append(
        el("p", SimjectureI18n.message("workspace.studyLive.runsSelectPrompt"), "field-help study-runs-prompt"),
      );
      section.append(emptyDetail);
    }
    return section;
  }

  function renderPreservedSwarmCard(ctx, uiState) {
    const { study, data, hosted } = ctx;
    const liveSwarm = data?.live?.swarm;
    if (hosted || !(liveSwarm?.counts?.total > 0)) return null;

    const box = el("div", undefined, "study-card-swarm");
    const head = el("div", undefined, "study-card-swarm-head");
    head.append(
      el("strong", SimjectureI18n.message("workspace.swarm.tab")),
      el(
        "span",
        SimjectureI18n.message("monitor.swarmSummary", {
          active: liveSwarm.counts.active || 0,
          total: liveSwarm.counts.total || 0,
        }),
        "swarm-pill",
      ),
      el("span", capBadgeMessage(liveSwarm, data?.live?.swarm_policy), "swarm-pill"),
    );
    box.append(head);

    const workers = (liveSwarm.swarms || []).flatMap((s) => s.members || []);
    const listed = workers.length
      ? workers
      : [...(liveSwarm.active_workers || []), ...(liveSwarm.recent_completed || [])];
    if (listed.length) {
      const listDetails = bindDisclosureState(
        el("details", undefined, "study-card-swarm-list"),
        `swarm-${study.campaign}`,
        uiState,
      );
      listDetails.append(
        el("summary", SimjectureI18n.message("workspace.studySwarmWorkers", { count: listed.length })),
      );
      const rows = el("div", undefined, "study-card-swarm-workers");
      for (const w of listed) {
        const row = el("div", undefined, "study-card-swarm-worker");
        const wMeta = el("div", undefined, "study-card-swarm-worker-meta");
        wMeta.append(el("strong", w.name || w.id || ""), el("span", roleLabel(w.role), "swarm-role-badge"));
        const st = w.status || "queued";
        row.append(wMeta, el("span", statusLabel(st), `run-state ${st}`));
        rows.append(row);
      }
      listDetails.append(rows);
      box.append(listDetails);
    }
    return box;
  }

  function renderSwarmWorkerRow(member, swarm, ctx) {
    const { study, readonly, hosted } = ctx;
    const campaign = study.campaign;
    const st = String(member.status || "queued");
    const row = el("article", undefined, "study-live-worker-row");
    row.dataset.workerId = String(member.id || member.name || "");
    row.dataset.status = st;

    const head = el("div", undefined, "study-live-worker-head");
    const title = el("div", undefined, "study-live-worker-title");
    title.append(el("strong", String(member.name || member.id || "")));
    if (member.role) {
      title.append(el("span", roleLabel(member.role), "study-live-role-badge"));
    }
    if (member.elapsed_seconds != null) {
      title.append(el("span", formatDuration(member.elapsed_seconds), "study-live-chip"));
    }
    const badge = el("span", statusLabel(st), "study-live-badge");
    badge.dataset.status = st;
    head.append(title, badge);
    row.append(head);

    if (member.depends_on?.length) {
      row.append(
        el(
          "p",
          SimjectureI18n.message("workspace.swarm.dependsOn", { deps: member.depends_on.join(", ") }),
          "study-live-worker-deps",
        ),
      );
    }
    const summaryText = member.summary || member.handoff?.summary || member.task || "";
    if (summaryText) row.append(el("p", String(summaryText), "study-live-worker-summary"));
    if (member.error) row.append(el("p", String(member.error), "study-live-event-error"));

    if (member.deliverables?.length) {
      const box = el("div", undefined, "study-live-worker-deliverables");
      box.append(
        el("span", SimjectureI18n.message("workspace.studyLive.deliverablesLabel"), "study-live-deliverables-label"),
      );
      for (const d of member.deliverables) {
        if (!d || typeof d !== "object") continue;
        const path = typeof d.path === "string" ? d.path : typeof d.name === "string" ? d.name : "";
        if (!path) continue;
        const link = el("a", String(d.name || path), "study-live-artifact-link");
        link.href = artifactHref(campaign, path);
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        box.append(link);
      }
      if (box.childElementCount > 1) row.append(box);
    }

    if (!readonly && !hosted && isWorkerActive(member)) {
      const actions = el("div", undefined, "study-live-worker-actions");
      const stopBtn = el(
        "button",
        SimjectureI18n.message("monitor.swarmStopWorker"),
        "quiet danger-text study-live-stop-worker",
      );
      stopBtn.type = "button";
      stopBtn.onclick = () =>
        ctx.action(stopBtn, async () => {
          await ctx.api("study-swarm-control", {
            campaign,
            action: "stop_worker",
            swarm_id: swarm.id,
            worker_id: member.id || member.name,
          });
          ctx.toast?.(
            SimjectureI18n.message("workspace.studyLive.workerStoppedNotice", {
              worker: member.name || member.id || "",
            }),
          );
          await ctx.onRefresh?.();
        });
      actions.append(stopBtn);
      row.append(actions);
    }
    return row;
  }

  function renderSwarmAgents(swarm, ctx, uiState) {
    const wrap = el("div", undefined, "study-live-swarm-agents");
    const members = swarm.members || [];
    const counts = { all: members.length, active: 0, done: 0, failed: 0 };
    for (const m of members) counts[swarmBucket(m)] += 1;

    const filterBar = el("div", undefined, "study-live-swarm-filters");
    filterBar.setAttribute("role", "group");
    SimjectureI18n.attribute(filterBar, "aria-label", () =>
      SimjectureI18n.t("workspace.swarm.filterGroup"),
    );
    for (const [id, key] of [
      ["all", "workspace.swarm.filterAll"],
      ["active", "workspace.swarm.filterActive"],
      ["done", "workspace.swarm.filterDone"],
      ["failed", "workspace.swarm.filterFailed"],
    ]) {
      const btn = el(
        "button",
        SimjectureI18n.message(key, { count: counts[id] }),
        "study-live-swarm-filter",
      );
      btn.type = "button";
      btn.dataset.studySwarmFilter = id;
      btn.setAttribute("aria-pressed", String(uiState.swarmFilter === id));
      btn.onclick = () => {
        uiState.swarmFilter = id;
        rerenderCampaign(ctx.study.campaign);
      };
      filterBar.append(btn);
    }
    wrap.append(filterBar);

    const visible =
      uiState.swarmFilter === "all"
        ? members
        : members.filter((m) => swarmBucket(m) === uiState.swarmFilter);
    const stages = new Map();
    for (const m of visible) {
      const stage = Number(m.stage || 0);
      if (!stages.has(stage)) stages.set(stage, []);
      stages.get(stage).push(m);
    }
    const sorted = [...stages.entries()].sort((a, b) => a[0] - b[0]);
    const scrollBox = el("div", undefined, "study-live-swarm-scroll");
    for (const [stageIndex, stageMembers] of sorted) {
      const stageKey = `${swarm.id}:${stageIndex}`;
      const group = el("details", undefined, "study-live-swarm-stage");
      group.dataset.stage = String(stageIndex);
      const hasActiveOrFailed = stageMembers.some((m) => swarmBucket(m) !== "done");
      const defaultOpen = hasActiveOrFailed || members.length <= 12;
      group.open = uiState.stageOpenOverrides.has(stageKey)
        ? uiState.stageOpenOverrides.get(stageKey)
        : defaultOpen;
      const count = stageMembers.length;
      group.append(
        el(
          "summary",
          SimjectureI18n.message(
            count === 1 ? "workspace.swarm.stageSummaryOne" : "workspace.swarm.stageSummary",
            { stage: stageIndex + 1, count },
          ),
          "study-live-swarm-stage-summary",
        ),
      );
      group.addEventListener("toggle", () => {
        uiState.stageOpenOverrides.set(stageKey, group.open);
      });
      const cards = el("div", undefined, "study-live-swarm-stage-cards");
      for (const m of stageMembers) cards.append(renderSwarmWorkerRow(m, swarm, ctx));
      group.append(cards);
      scrollBox.append(group);
    }
    wrap.append(scrollBox);
    return wrap;
  }

  function renderSwarmBoard(swarm) {
    const feed = el("div", undefined, "study-live-board-feed");
    const entries = swarm.board || [];
    if (!entries.length) {
      feed.append(el("p", SimjectureI18n.message("workspace.swarm.boardEmpty"), "field-help study-live-empty"));
      return feed;
    }
    for (const msg of entries) {
      const row = el("div", undefined, "study-live-board-msg");
      const meta = el("div", undefined, "study-live-board-meta");
      meta.append(el("strong", String(msg.sender || "")));
      if (msg.recipient) {
        meta.append(
          el(
            "span",
            msg.recipient === "all"
              ? SimjectureI18n.live(() => `→ ${SimjectureI18n.t("workspace.swarm.targetAll")}`)
              : `→ @${msg.recipient}`,
          ),
        );
      }
      if (msg.kind) meta.append(el("span", statusLabel(msg.kind), "study-live-chip"));
      const stamp = formatShortTime(msg.timestamp || msg.created_at);
      if (stamp) meta.append(el("time", stamp, "study-live-time-stamp"));
      row.append(meta, el("p", String(msg.content ?? msg.text ?? msg.message ?? ""), "study-live-board-body"));
      feed.append(row);
    }
    return feed;
  }

  function renderSwarmHead(selected, swarms, ctx, uiState) {
    const { study, readonly, hosted } = ctx;
    const campaign = study.campaign;
    const head = el("div", undefined, "study-live-swarm-head");
    const info = el("div", undefined, "study-live-swarm-head-info");
    const swStatus = String(selected.status || "running");
    const badge = el("span", statusLabel(swStatus), "study-live-badge");
    badge.dataset.status = swStatus;
    const done = selected.counts?.succeeded || 0;
    const total = selected.counts?.total || (selected.members || []).length;
    info.append(
      el("strong", String(selected.title || selected.id || "")),
      badge,
      el("span", SimjectureI18n.message("workspace.swarm.progressPill", { done, total }), "study-live-chip"),
    );
    head.append(info);

    const actions = el("div", undefined, "study-live-swarm-head-actions");
    if (swarms.length > 1) {
      const select = el("select", undefined, "study-live-swarm-select");
      SimjectureI18n.attribute(select, "aria-label", () =>
        SimjectureI18n.t("workspace.swarm.selectSwarm"),
      );
      for (const s of swarms) {
        select.add(
          new Option(`${s.title || s.id} (${s.counts?.succeeded || 0}/${s.counts?.total || 0})`, s.id),
        );
      }
      select.value = selected.id;
      select.onchange = () => {
        uiState.selectedSwarmId = select.value || null;
        uiState.swarmFilter = "all";
        rerenderCampaign(campaign);
      };
      actions.append(select);
    }

    const activeSwarm = swStatus === "running" || (selected.counts?.active || 0) > 0;
    if (!readonly && !hosted && activeSwarm) {
      const stopBtn = el(
        "button",
        SimjectureI18n.message("workspace.swarm.stopSwarm"),
        "quiet danger-text study-live-stop-swarm",
      );
      stopBtn.type = "button";
      stopBtn.onclick = () =>
        ctx.action(stopBtn, async () => {
          await ctx.api("study-swarm-control", {
            campaign,
            action: "stop_swarm",
            swarm_id: selected.id,
          });
          ctx.toast?.(SimjectureI18n.message("monitor.swarmStoppedNotice"));
          await ctx.onRefresh?.();
        });
      actions.append(stopBtn);
    }
    if (actions.childElementCount) head.append(actions);
    return head;
  }

  function renderInspectorSwarm(ctx, uiState) {
    const { study, data, hosted } = ctx;
    const campaign = study.campaign;
    const section = el("section", undefined, "study-live-swarm");
    if (hosted) {
      section.append(el("p", SimjectureI18n.message("monitor.swarmEmpty"), "field-help study-live-empty"));
      return section;
    }

    const liveSwarm = data?.live?.swarm || {};
    const swarms = liveSwarm.swarms || [];
    const preserved = renderPreservedSwarmCard(ctx, uiState);
    if (preserved) section.append(preserved);

    const selected =
      swarms.find((s) => s.id === uiState.selectedSwarmId) ||
      swarms.find((s) => s.status === "running" || (s.counts?.active || 0) > 0) ||
      swarms[0] ||
      null;
    uiState.selectedSwarmId = selected?.id || null;

    if (!selected) {
      section.append(el("p", SimjectureI18n.message("monitor.swarmEmpty"), "field-help study-live-empty"));
      return section;
    }

    section.append(renderSwarmHead(selected, swarms, ctx, uiState));

    const subnav = el("div", undefined, "study-live-swarm-subnav");
    subnav.setAttribute("role", "group");
    for (const [id, key, count] of [
      ["agents", "workspace.swarm.viewAgents", (selected.members || []).length],
      ["board", "workspace.swarm.viewBoard", (selected.board || []).length],
    ]) {
      const btn = el("button", undefined, "study-live-swarm-subnav-btn");
      btn.type = "button";
      btn.dataset.studySwarmTab = id;
      btn.setAttribute("aria-pressed", String(uiState.swarmTab === id));
      btn.append(
        el("span", SimjectureI18n.message(key)),
        el("span", String(count), "study-live-swarm-count"),
      );
      btn.onclick = () => {
        uiState.swarmTab = id;
        rerenderCampaign(campaign);
      };
      subnav.append(btn);
    }
    section.append(subnav);
    section.append(
      uiState.swarmTab === "board"
        ? renderSwarmBoard(selected)
        : renderSwarmAgents(selected, ctx, uiState),
    );
    return section;
  }

  function renderVerifiedImports(ctx, uiState, fmtBytes, rightSlots) {
    const { study, data, hosted } = ctx;
    if (hosted) return null;
    const imports = data?.live?.swarm_imports || [];
    if (!imports.length) return null;

    const details = bindDisclosureState(
      el("details", undefined, "study-inspector-section study-evidence-imports"),
      `imports-${study.campaign}`,
      uiState,
      true,
    );
    details.append(
      el(
        "summary",
        SimjectureI18n.message("workspace.studyLive.verifiedImportsHeading", { count: imports.length }),
        "study-inspector-section-summary",
      ),
    );
    const list = el("div", undefined, "study-inspector-section-body study-import-list");
    for (const imp of imports) {
      const item = el("div", undefined, "study-import-item");
      const fullPath = String(imp.destination || imp.artifact || "");
      const baseName = pathBasename(fullPath) || fullPath;
      const top = el("div", undefined, "study-import-row-top");
      let nameEl;
      if (fullPath) {
        nameEl = el("a", baseName, "study-import-name");
        nameEl.href = artifactHref(study.campaign, fullPath);
        nameEl.target = "_blank";
        nameEl.rel = "noopener noreferrer";
        bindInlineStudyFileLink(nameEl, study.campaign, fullPath, rightSlots, ctx);
      } else {
        nameEl = el("span", baseName, "study-import-name");
      }
      if (fullPath) nameEl.title = fullPath;
      top.append(nameEl);
      if (imp.bytes != null) top.append(el("span", fmtBytes(imp.bytes), "study-import-size"));
      item.append(top);

      const meta = el("div", undefined, "study-import-row-meta");
      const worker = String(imp.worker_name || imp.worker_id || "");
      if (worker) meta.append(el("span", worker));
      if (worker && imp.sha256) meta.append(el("span", "·", "study-import-sep"));
      if (imp.sha256) {
        const sha = el(
          "span",
          SimjectureI18n.message("workspace.studyLive.swarmImportSha", {
            digest: String(imp.sha256).slice(0, 12),
          }),
          "study-live-sha-badge",
        );
        sha.title = String(imp.sha256);
        meta.append(sha);
      }
      if (meta.childElementCount) item.append(meta);
      list.append(item);
    }
    details.append(list);
    return details;
  }

  function renderSafeMarkdownInto(container, markdown, renderMarkdown) {
    if (typeof renderMarkdown === "function") {
      if (renderMarkdown.length >= 2) {
        renderMarkdown(container, markdown);
        return;
      }
      const out = renderMarkdown(markdown);
      if (out instanceof Node) {
        container.append(out);
        return;
      }
      if (typeof out === "string") {
        if (typeof window.DOMPurify?.sanitize === "function") {
          container.append(window.DOMPurify.sanitize(out, MARKDOWN_SANITIZE_OPTIONS));
        } else {
          container.textContent = out;
        }
        return;
      }
    }
    container.textContent = String(markdown);
  }

  function renderGuidanceDisclosure(ctx, uiState) {
    const { study, data } = ctx;
    const steering = steeringMessages(data);
    if (!steering.length) return null;
    const notes = bindDisclosureState(
      el("details", undefined, "study-inspector-section"),
      `steering-${study.campaign}`,
      uiState,
    );
    notes.append(
      el(
        "summary",
        SimjectureI18n.live(() =>
          SimjectureI18n.t("ui.operator-guidance-queued", {
            p0: steering.filter((n) => !n.delivered_at).length,
          }),
        ),
        "study-inspector-section-summary",
      ),
    );

    const body = el("div", undefined, "study-inspector-section-body");
    for (const note of steering) {
      const ms = parseTimestampMs(note.created_at);
      const timeStr = ms != null ? new Date(ms).toLocaleString() : "";
      const row = el("div", undefined, "study-inspector-note-item");
      row.append(
        el(
          "p",
          SimjectureI18n.live(
            () =>
              `${
                note.delivered_at
                  ? SimjectureI18n.t("ui.included-at-agent-checkpoint")
                  : SimjectureI18n.t("ui.queued")
              }${timeStr ? ` · ${timeStr}` : ""}`,
          ),
          "field-help",
        ),
        el("p", String(note.message || ""), "study-inspector-note-msg"),
      );
      body.append(row);
    }
    notes.append(body);
    return notes;
  }

  function renderResultsDisclosure(ctx, uiState) {
    const { study, data } = ctx;
    if (!data?.results) return null;
    const resDetails = bindDisclosureState(
      el("details", undefined, "study-inspector-section"),
      `results-${study.campaign}`,
      uiState,
    );
    resDetails.append(
      el("summary", SimjectureI18n.message("ui.scientific-results"), "study-inspector-section-summary"),
    );
    const body = el("div", undefined, "study-inspector-section-body");
    const prose = el("div", undefined, "message-content");
    renderSafeMarkdownInto(prose, data.results, ctx.renderMarkdown);
    body.append(prose);
    resDetails.append(body);
    return resDetails;
  }

  function renderFilesDisclosure(ctx, uiState, rightSlots) {
    const { study, data, readonly, hosted } = ctx;
    const campaign = study.campaign;
    const snap = data?.snapshot || {};
    const report = data?.report || {};

    const files = bindDisclosureState(
      el("details", undefined, "study-inspector-section"),
      `files-${campaign}`,
      uiState,
    );
    files.append(
      el(
        "summary",
        SimjectureI18n.message("ui.results-reports-and-simulation-files"),
        "study-inspector-section-summary",
      ),
    );
    const body = el("div", undefined, "study-inspector-section-body");
    if (study.path) body.append(el("code", String(study.path), "study-live-path"));

    const linkFile = (name, label) => {
      const link = el("a", String(label));
      link.href = artifactHref(campaign, name);
      bindInlineStudyFileLink(link, campaign, name, rightSlots, ctx);
      const row = el("div", undefined, "file-row");
      row.append(link);
      return row;
    };

    const primaryPaths = [
      "RESULTS_INDEX.md",
      "STUDY_LEDGER.md",
      "research_report.json",
      data?.results_path || "research/RESULTS.md",
    ];
    for (const artifact of snap.artifacts || []) {
      if (primaryPaths.includes(artifact.path)) {
        body.append(linkFile(artifact.path, artifact.name || artifact.path));
      }
    }
    for (const [index, experiment] of (Array.isArray(report.experiments) ? report.experiments : []).entries()) {
      body.append(
        el(
          "p",
          SimjectureI18n.live(
            () =>
              `${index + 1}. ${
                experiment.key || experiment.binding?.source || SimjectureI18n.t("ui.simulation-2")
              } · ${SimjectureI18n.label(experiment.status)}`,
          ),
        ),
      );
      for (const output of Array.isArray(experiment.outputs) ? experiment.outputs : []) {
        body.append(linkFile(`experiments/${experiment.id}/workspace/${output}`, output));
      }
      if (experiment.machine) {
        body.append(
          el(
            "p",
            SimjectureI18n.live(() =>
              SimjectureI18n.t("ui.machine", {
                p0: experiment.machine,
                p1: SimjectureI18n.label(experiment.transport_status || "recorded"),
              }),
            ),
            "field-help",
          ),
        );
      }

      const retained = Object.keys(experiment.remote_artifacts || {}).filter(
        (name) => !experiment.artifacts?.[name],
      );
      if (retained.length && !hosted) {
        const remoteRow = el("div", undefined, "study-live-remote-row");
        const select = el("select");
        SimjectureI18n.attribute(select, "aria-label", () =>
          SimjectureI18n.t("ui.remote-artifact-to-retrieve"),
        );
        for (const name of retained) select.add(new Option(name, name));
        const fetchBtn = el("button", SimjectureI18n.message("ui.retrieve-from-worker"), "secondary");
        fetchBtn.type = "button";
        fetchBtn.disabled = Boolean(readonly);
        fetchBtn.onclick = () =>
          ctx.action(fetchBtn, async () => {
            await ctx.api("fetch-remote-artifact", {
              campaign,
              experiment: experiment.id,
              path: select.value,
            });
            ctx.toast?.(SimjectureI18n.message("ui.artifact-retrieved-and-sha256-verified"));
            await ctx.onRefresh?.();
          });
        remoteRow.append(select, fetchBtn);
        body.append(remoteRow);
      }
    }
    const allFiles = bindDisclosureState(
      el("details", undefined, "study-inspector-subdetails"),
      `all-files-${campaign}`,
      uiState,
    );
    allFiles.append(
      el("summary", SimjectureI18n.message("ui.all-recorded-files"), "study-inspector-subsummary"),
    );
    for (const artifact of snap.artifacts || []) {
      allFiles.append(linkFile(artifact.path, artifact.path));
    }
    body.append(allFiles);
    files.append(body);
    return files;
  }

  function buildKvRow(labelKey, valueNode) {
    const row = el("div", undefined, "study-kv-row");
    row.append(el("span", SimjectureI18n.message(labelKey), "study-kv-label"), valueNode);
    return row;
  }

  function renderKvTokens(live, uiState) {
    const u = live?.usage;
    if (!u || (u.input_tokens == null && u.output_tokens == null)) return null;
    const input = Number(u.input_tokens || 0);
    const output = Number(u.output_tokens || 0);
    const cached = u.cached_input_tokens ?? u.cached_tokens;
    const reasoning = u.reasoning_output_tokens ?? u.reasoning_tokens;
    const details = live?.usage_details;
    const hasExtra = cached != null || reasoning != null;

    const tokDetails = bindDisclosureState(
      el("details", undefined, "study-kv-tokens"),
      "kv-tokens",
      uiState,
    );
    const summary = el("summary", undefined, "study-kv-tokens-summary");
    summary.append(
      el("span", SimjectureI18n.message("workspace.studyLive.kvTokens"), "study-kv-tokens-label"),
      el("span", compactNumber(input + output), "study-kv-tokens-total"),
    );
    tokDetails.append(summary);

    const grid = el("div", undefined, "study-kv-tokens-grid");
    const cells = [
      ["workspace.studyLive.tokIn", compactNumber(input)],
      ["workspace.studyLive.tokOut", compactNumber(output)],
    ];
    if (hasExtra) {
      cells.push(
        [
          "workspace.studyLive.tokCached",
          details?.cache_usage_complete === false || cached == null ? "—" : compactNumber(cached),
        ],
        [
          "workspace.studyLive.tokReasoning",
          details?.reasoning_usage_complete === false || reasoning == null ? "—" : compactNumber(reasoning),
        ],
      );
    }
    for (const [key, val] of cells) {
      const cell = el("div", undefined, "study-kv-token-cell");
      cell.append(
        el("span", SimjectureI18n.message(key), "study-kv-token-k"),
        el("span", val, "study-kv-token-v"),
      );
      grid.append(cell);
    }
    tokDetails.append(grid);
    return tokDetails;
  }

  function renderStudyPanelInfo(ctx, uiState, status) {
    const { study, data } = ctx;
    const campaign = study.campaign;
    const snap = data?.snapshot || {};
    const live = data?.live || {};
    const terminal = isTerminal(status);
    const frag = document.createDocumentFragment();

    if (Array.isArray(ctx.studies) && ctx.studies.length > 1) {
      const wrap = el("div", undefined, "study-panel-selector-wrap");
      const select = el("select", undefined, "study-panel-select");
      SimjectureI18n.attribute(select, "aria-label", () =>
        SimjectureI18n.t("workspace.studyLive.studySelectorLabel"),
      );
      for (const s of [...ctx.studies].reverse()) {
        const label = `${s.campaign_id ? `${s.campaign_id} · ` : ""}${truncateText(s.question || s.campaign, 44)}`;
        select.add(new Option(label, s.campaign));
      }
      select.value = campaign;
      select.onchange = () => {
        if (select.value && select.value !== campaign) ctx.onSelectStudy?.(select.value);
      };
      wrap.append(select);
      frag.append(wrap);
    }

    const kv = el("div", undefined, "study-kv-list");
    const round = live.round ?? snap.snapshot?.round ?? null;
    const phaseVal = el("span", undefined, "study-kv-value");
    phaseVal.append(
      el(
        "span",
        SimjectureI18n.live(() => {
          const stText = sentenceCase(SimjectureI18n.label(status, status.replaceAll("_", " ")));
          if (round != null && Number(round) > 0) {
            return `${stText} · ${SimjectureI18n.t("workspace.studyLive.roundBadge", { round })}`;
          }
          return stText;
        }),
      ),
    );
    if (study.external_cli) {
      phaseVal.append(
        el("span", SimjectureI18n.message("workspace.studyLive.cliBadge"), "study-live-chip study-live-cli-chip"),
      );
    }
    kv.append(buildKvRow("workspace.studyLive.kvPhase", phaseVal));

    let timeText = null;
    if (!terminal) {
      if (live?.remaining === null) {
        timeText = SimjectureI18n.message("ui.unlimited-2");
      } else if (typeof live?.remaining === "number") {
        const remaining = formatDuration(live.remaining);
        const deadline =
          live.budget_control?.deadline ||
          snap?.snapshot?.deadline ||
          (live.remaining > 0 ? Date.now() / 1000 + live.remaining : null);
        timeText = deadline
          ? SimjectureI18n.live(() =>
              SimjectureI18n.t("workspace.studyLive.timeRemainingEnds", {
                remaining,
                ends: formatClock(deadline),
              }),
            )
          : SimjectureI18n.message("workspace.studyLive.timeRemaining", { remaining });
      }
    } else if (typeof live?.elapsed === "number" && live.elapsed > 0) {
      timeText = SimjectureI18n.message("workspace.studyLive.elapsedLabel", {
        elapsed: formatDuration(live.elapsed),
      });
    }
    if (timeText) {
      kv.append(buildKvRow("workspace.studyLive.kvTime", el("span", timeText, "study-kv-value is-tabular")));
    }

    const backendLabel = [live.backend || snap.engine?.name, live.model || snap.engine?.model]
      .filter(Boolean)
      .join(" · ");
    if (backendLabel) {
      const modelVal = el("span", String(backendLabel), "study-kv-value is-mono");
      modelVal.title = String(backendLabel);
      kv.append(buildKvRow("workspace.studyLive.kvModel", modelVal));
    }

    const tokRow = renderKvTokens(live, uiState);
    if (tokRow) kv.append(tokRow);
    frag.append(kv);
    return frag;
  }

  function renderStudyPanelControls(ctx, uiState, status) {
    const { study, data, readonly, hosted } = ctx;
    const campaign = study.campaign;
    const snap = data?.snapshot || {};
    const live = data?.live || {};
    const controls = snap.controls || {};
    const terminal = isTerminal(status);
    const isActiveStudy =
      !terminal &&
      (ACTIVE_STUDY_STATUSES.has(status) ||
        status === "paused" ||
        Boolean(controls.can_pause || controls.can_resume || controls.can_cancel));

    let budgetHost = null;
    const budgetButtons = [];
    if (typeof ctx.renderBudget === "function") {
      budgetHost = el("div", undefined, "study-live-budget");
      ctx.renderBudget(budgetHost, study, data);
      const history = budgetHost.querySelector("details[data-budget-history]");
      if (history) {
        const key = history.dataset.key || `budget-${campaign}`;
        bindDisclosureState(history, key, uiState);
      }
      const heading = budgetHost.querySelector(".study-budget-heading");
      if (heading) {
        for (const btn of [...heading.querySelectorAll(":scope > button")].reverse()) {
          btn.classList.add("study-panel-btn");
          budgetButtons.push(btn);
        }
        heading.remove();
      }
    }

    const section = el("div", undefined, "study-panel-section");
    const actionsGrid = el("div", undefined, "study-panel-actions-grid");
    if (!readonly) {
      for (const [verb, key, allowed, extraCls] of [
        ["pause", "ui.pause", !hosted && controls.can_pause, ""],
        ["resume", "ui.resume", !hosted && controls.can_resume, ""],
        ["cancel", "ui.stop", controls.can_cancel, " is-danger"],
      ]) {
        if (!allowed) continue;
        const btn = el("button", SimjectureI18n.message(key), `secondary study-panel-btn${extraCls}`);
        btn.type = "button";
        btn.onclick = () =>
          ctx.action(btn, async () => {
            const res = await ctx.api(`/api/campaigns/${encodeURIComponent(campaign)}/control/${verb}`, {});
            ctx.toast?.(
              SimjectureI18n.live(() =>
                verb === "pause"
                  ? SimjectureI18n.t("ui.study-paused-toast")
                  : verb === "cancel"
                    ? SimjectureI18n.t("ui.study-stopping-toast")
                    : SimjectureI18n.known("ui.campaign-resumed-response", res?.message),
              ),
            );
            await ctx.onRefresh?.();
          });
        actionsGrid.append(btn);
      }
    }
    if (!terminal && !readonly && !hosted) {
      for (const btn of budgetButtons) actionsGrid.append(btn);
    }
    if (actionsGrid.childElementCount) {
      if (actionsGrid.childElementCount === 1) actionsGrid.classList.add("is-single");
      section.append(actionsGrid);
    }

    const minimalOrDefault = live.mode === "minimal" || !live.mode;
    if (!isActiveStudy && !readonly && !hosted && minimalOrDefault) {
      const contBtn = el(
        "button",
        SimjectureI18n.message("ui.continue-investigation"),
        "study-panel-continue-btn",
      );
      contBtn.type = "button";
      contBtn.onclick = () =>
        ctx.action(contBtn, () => ctx.onOpenResearchAction?.("continuation", study, data));
      section.append(contBtn);
    }

    if (budgetHost && budgetHost.childElementCount) section.append(budgetHost);

    const hasControlsAbove = section.childElementCount > 0;
    const evRow = el(
      "div",
      undefined,
      hasControlsAbove ? "study-panel-evidence-row has-controls-above" : "study-panel-evidence-row",
    );
    const defaultEvidenceHref = `/monitor?campaign=${encodeURIComponent(campaign)}`;
    const evLink = el("a", SimjectureI18n.message("ui.evidence-review"), "study-live-evidence-link");
    evLink.href = safeHref(ctx.evidenceHref, defaultEvidenceHref);
    evRow.append(evLink);
    section.append(evRow);
    return section;
  }

  function renderInspectorStudy(ctx, uiState, fmtBytes, status, rightSlots) {
    const section = el("section", undefined, "study-panel");
    section.append(renderStudyPanelInfo(ctx, uiState, status));
    section.append(renderStudyPanelControls(ctx, uiState, status));

    const disclosures = el("div", undefined, "study-inspector-sections");
    const importsBox = renderVerifiedImports(ctx, uiState, fmtBytes, rightSlots);
    if (importsBox) disclosures.append(importsBox);
    const guidance = renderGuidanceDisclosure(ctx, uiState);
    if (guidance) disclosures.append(guidance);
    const results = renderResultsDisclosure(ctx, uiState);
    if (results) disclosures.append(results);
    disclosures.append(renderFilesDisclosure(ctx, uiState, rightSlots));
    section.append(disclosures);
    return section;
  }

  function mountRightSlot(host, slotName, campaign, contentNode, scrollSelectors) {
    if (!host) return;
    let root = host.querySelector(":scope > .study-slot-root");
    const sameCampaign = Boolean(root && root.dataset.campaign === campaign);
    const saved = {};
    if (sameCampaign) {
      saved._host = host.scrollTop || 0;
      saved._root = root.scrollTop || 0;
      for (const sel of scrollSelectors || []) {
        saved[sel] = root.querySelector(sel)?.scrollTop || 0;
      }
    } else {
      root = el("div", undefined, "study-slot-root");
      root.dataset.campaign = campaign;
      root.dataset.slot = slotName;
      host.replaceChildren(root);
    }
    root.dataset.slot = slotName;
    root.replaceChildren(contentNode);
    if (sameCampaign) {
      if (saved._host) host.scrollTop = saved._host;
      if (saved._root) root.scrollTop = saved._root;
      for (const sel of scrollSelectors || []) {
        if (!saved[sel]) continue;
        const node = root.querySelector(sel);
        if (node) node.scrollTop = saved[sel];
      }
    }
  }

  function renderRightSlots(rightSlots, ctx, uiState, fmtBytes, status) {
    if (!rightSlots || typeof rightSlots !== "object") return;
    const campaign = ctx.study.campaign;
    const live = ctx.data?.live || {};
    if (rightSlots.study) {
      mountRightSlot(
        rightSlots.study,
        "study",
        campaign,
        renderInspectorStudy(ctx, uiState, fmtBytes, status, rightSlots),
        [],
      );
    }
    if (rightSlots.swarm) {
      mountRightSlot(
        rightSlots.swarm,
        "swarm",
        campaign,
        renderInspectorSwarm(ctx, uiState),
        [".study-live-swarm-scroll", ".study-live-board-feed", ".study-card-swarm-workers"],
      );
    }
    if (rightSlots.simulations) {
      const experiments = collectExperiments(live);
      mountRightSlot(
        rightSlots.simulations,
        "simulations",
        campaign,
        renderInspectorRuns(ctx, uiState, experiments, fmtBytes),
        [".study-runs-list", ".study-run-detail", ".study-live-console-pre"],
      );
    }
  }

  function clearRightSlots(rightSlots, campaign) {
    if (!rightSlots || typeof rightSlots !== "object") return;
    for (const host of [rightSlots.study, rightSlots.swarm, rightSlots.simulations]) {
      const root = host?.querySelector?.(":scope > .study-slot-root");
      if (root && (!campaign || root.dataset.campaign === campaign)) {
        root.remove();
      }
    }
  }

  function render(centerHost, rightSlots, ctx) {
    ensureGlobalListeners();
    if (
      ctx === undefined &&
      rightSlots &&
      typeof rightSlots === "object" &&
      !(rightSlots instanceof Element) &&
      rightSlots.study &&
      !(rightSlots.study instanceof Element)
    ) {
      ctx = rightSlots;
      rightSlots = null;
    }
    if (!centerHost || !ctx?.study?.campaign) return;
    const { study, data = {} } = ctx;
    const campaign = study.campaign;
    const uiState = getCampaignState(campaign);
    const slots = rightSlots && typeof rightSlots === "object" ? rightSlots : null;
    mountedContainers.set(centerHost, { campaign, centerHost, rightSlots: slots, ctx });

    const snap = data.snapshot || {};
    const report = data.report || {};
    const raw = snap.snapshot || {};
    const live = data.live || {};
    const status = String(live.status || raw.phase || report.status || "starting");
    const fmtBytes = typeof ctx.formatBytes === "function" ? ctx.formatBytes : defaultFormatBytes;

    let root = centerHost.querySelector(":scope > .study-live-center");
    let rootNewlyCreated = false;
    if (!root || root.dataset.campaign !== campaign) {
      if (root) root.remove();
      centerHost.querySelector(":scope > .study-live-console")?.remove();
      root = el("div", undefined, "study-live-center");
      root.dataset.campaign = campaign;
      root.append(
        el("div", undefined, "study-live-slot-header"),
        el("div", undefined, "study-live-slot-stream"),
        el("div", undefined, "study-live-slot-composer"),
      );
      centerHost.append(root);
      rootNewlyCreated = true;
    }

    const [slotHeader, slotStream, slotComposer] = root.children;
    const items = collectTimelineItems(data, uiState, Boolean(ctx.hosted));

    const isFirstMount = rootNewlyCreated || !uiState.streamMounted;
    const prevScrollTop = slotStream.scrollTop;
    const distFromBottom = slotStream.scrollHeight - (slotStream.scrollTop + slotStream.clientHeight);
    const shouldStickBottom =
      isFirstMount || uiState.forceScrollBottom || distFromBottom <= AUTO_SCROLL_THRESHOLD_PX;

    slotHeader.replaceChildren(renderSlimBar(ctx, status));
    slotStream.replaceChildren(renderCenterStream(ctx, uiState, status, items, slots));

    uiState.streamMounted = true;
    uiState.forceScrollBottom = false;
    if (shouldStickBottom) {
      slotStream.scrollTop = slotStream.scrollHeight;
      if (isFirstMount && typeof requestAnimationFrame === "function") {
        requestAnimationFrame(() => {
          if (slotStream.isConnected) slotStream.scrollTop = slotStream.scrollHeight;
        });
      }
    } else {
      slotStream.scrollTop = prevScrollTop;
    }

    syncComposerSlot(slotComposer, ctx, uiState, status);
    if (slots) {
      renderRightSlots(slots, ctx, uiState, fmtBytes, status);
    }
  }

  function destroy(centerHost) {
    const cleanupEntry = (target, rec) => {
      const uiState = rec ? stateByCampaign.get(rec.campaign) : null;
      if (uiState) {
        uiState.consoleGen += 1;
        uiState.streamMounted = false;
        if (uiState.inlineFeedback?.timer) {
          clearTimeout(uiState.inlineFeedback.timer);
          uiState.inlineFeedback = null;
        }
      }
      target?.querySelector?.(":scope > .study-live-center")?.remove();
      target?.querySelector?.(":scope > .study-live-console")?.remove();
      clearRightSlots(rec?.rightSlots, rec?.campaign);
      mountedContainers.delete(target);
    };
    if (centerHost) {
      cleanupEntry(centerHost, mountedContainers.get(centerHost));
      return;
    }
    for (const [target, rec] of [...mountedContainers.entries()]) {
      cleanupEntry(target, rec);
    }
    if (typeof document !== "undefined") {
      for (const id of ["study-tab-slot", "study-swarm-slot", "study-simulations-slot"]) {
        document.getElementById(id)?.querySelector(":scope > .study-slot-root")?.remove();
      }
    }
  }

  function syncState(campaign, patch) {
    if (!campaign || !patch || typeof patch !== "object") return;
    const uiState = getCampaignState(campaign);
    if (patch.selectedExperimentId !== undefined) uiState.selectedExperimentId = patch.selectedExperimentId;
    if (patch.swarmTab !== undefined) uiState.swarmTab = patch.swarmTab;
    if (patch.swarmFilter !== undefined) uiState.swarmFilter = patch.swarmFilter;
    if (patch.selectedSwarmId !== undefined) uiState.selectedSwarmId = patch.selectedSwarmId;
    if (patch.composerDraft !== undefined) uiState.composerDraft = patch.composerDraft;
    if (patch.composerTarget !== undefined) uiState.composerTarget = patch.composerTarget;
    const requestedTab = patch.rightTab || (patch.activeView === "swarm" ? "swarm" : null);
    if (requestedTab) {
      const tabMap = {
        runs: "simulations",
        evidence: "study",
        study: "study",
        swarm: "swarm",
        files: "files",
        simulations: "simulations",
      };
      const mapped = tabMap[requestedTab] || requestedTab;
      for (const [centerHost, rec] of mountedContainers.entries()) {
        if (rec.campaign === campaign && centerHost.isConnected) {
          openRightTab(rec.rightSlots, mapped, rec.ctx);
        }
      }
    }
    rerenderCampaign(campaign);
  }

  return { render, destroy, syncState };
})();
