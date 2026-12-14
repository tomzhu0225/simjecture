import { $, el } from "../shared/dom.ts";
import { downloadJson } from "../shared/download.ts";
import { icon } from "../shared/icons.ts";
import { scrollIntoViewSafe } from "../shared/motion.ts";
import { safeExternalHttpUrl } from "../shared/url-safety.ts";
import { createRequestKey } from "../shared/uuid.ts";

export interface BenchmarkTariff {
  input: number | null;
  cached?: number | null;
  output: number | null;
  source: string;
  basis?: string;
  reference?: boolean;
}

export interface BenchmarkReceipt {
  wall_seconds: number | null;
  usage: {
    input_tokens?: number | null;
    cached_input_tokens?: number | null;
    output_tokens?: number | null;
  };
  coverage?: string;
  cost_usd: number | null;
  uncached_cost_usd: number | null;
  passed?: boolean;
  provider_interruption?: string;
  numeric_passed?: boolean;
  findings_present?: boolean;
  deadline_missed?: boolean;
}

export interface OfficialRow {
  id: string;
  agent: string;
  agent_version?: string;
  model: string;
  family: string;
  family_label: string;
  effort?: string;
  trials: number;
  passes: number;
  numeric_passes: number;
  pass_rate: number;
  median_verified_seconds: number | null;
  cost_per_attempt: number | null;
  uncached_cost_per_attempt: number | null;
  cost_coverage?: string;
  tariff?: BenchmarkTariff | null;
  unavailable_attempts?: number;
  ranks: Record<string, number | null | undefined>;
  receipts: BenchmarkReceipt[];
}

export interface OfficialTask {
  id: string;
  title: string;
  description: string;
  inputs: string;
  budget_seconds: number;
  repeats: number;
  rows: OfficialRow[];
}

export interface OfficialPublication {
  date: string;
  pack_version: string;
  tasks: OfficialTask[];
}

export interface LocalRow {
  agent: string;
  agent_version?: string;
  model: string;
  model_version?: string;
  settings: { reasoning_effort?: string };
  trials: number;
  passes: number;
  pass_rate: number;
  pass_rate_95_interval: number[];
  mean_trial_seconds: number | null;
  median_verified_seconds: number | null;
  seconds_per_success: number | null;
  api_tokens_usd_per_success: number | null;
  reported_usd_per_success: number | null;
  provisional?: boolean;
  pareto?: boolean | null;
  pareto_quality_time?: boolean;
  deadline_misses?: number;
  trials_without_price?: number;
  receipts: BenchmarkReceipt[];
}

export interface LocalCohort {
  id: string;
  scope: {
    protocol?: string;
    task: string;
    pack_version: string;
    hardware: string;
    budget_seconds: number;
    execution_backend?: string;
    harness_version: string;
    runner_version: string;
  };
  rows: LocalRow[];
}

export interface BenchmarkCampaign {
  name: string;
  finished: number;
  total: number;
  passed: number;
  active?: boolean;
  stopped_reason?: string;
  running: string[];
  blocked: string[];
  runner_errors?: number;
}

export interface BenchmarkPricing {
  checked_date?: string;
  per_million_tokens?: Record<string, BenchmarkTariff>;
}

export interface LocalLeaderboard {
  cohorts: LocalCohort[];
  cost_note?: string;
  pricing?: BenchmarkPricing;
}

export interface BenchmarkTaskDef {
  id: string;
  title: string;
  seconds: number;
}

export interface BenchmarkPack {
  version?: string;
  published_trials?: number;
  community_trials?: number;
  tasks?: BenchmarkTaskDef[];
  campaigns?: BenchmarkCampaign[];
  grade_reports?: Array<{ trial?: { trial_id?: string; comparison?: { protocol?: string } } }>;
  leaderboard: LocalLeaderboard;
  local_leaderboard?: LocalLeaderboard;
  official?: OfficialPublication | null;
}

export interface BenchmarkActions {
  api: <T = Record<string, unknown>>(path: string, payload?: unknown) => Promise<T>;
  refresh: () => Promise<unknown>;
  toast: (message: unknown, error?: boolean) => void;
  readonly: boolean;
  hosted: boolean;
}

export interface WorkspaceBenchmarksApi {
  render(pack: BenchmarkPack, actions: BenchmarkActions): void;
}

// i18n-technical-start: benchmark model name normalization, palette, and search normalization
const EFFORT_ORDER = ["low", "medium", "high", "xhigh", "max", "ultra"];
const UNFINISHED_COLOUR = "#dc524c";
const SVG_NS = "http://www.w3.org/2000/svg";

const MODEL_COLOURS: Record<string, string> = {
  "deepseek-flash": "#4da6ff",
  "deepseek-v4-pro": "#aabfff",
  "gpt-6-luna": "#00d9a6",
  "gpt-6.1-sol": "#b091ff",
  "gpt-6-astra": "#f280b5",
  "gemini-3.8-flash": "#ff7722",
  "gemini-3.7-flash": "#f29f66",
  "gemini-3.6-flash": "#ffc857",
  "gemini-3.1-pro": "#e4d975",
  "gpt-5.5": "#e6e1d4",
  "gpt-5.6-luna": "#46b8b4",
  "gpt-5.6-sol": "#d4c5a9",
  "gpt-5.6-terra": "#a7cb54",
  "gpt-6-sol": "#54c95a",
  "gpt-oss-120b-medium": "#a6cbd0",
  "gpt-reserve": "#c5bbc9",
  "grok-4.5": "#ec6c63",
  "grok-4.6": "#db869e",
  "grok-4.7": "#dc524c",
  "grok-4.7-build-fast": "#cc9661",
  "mimo-v2.6-flash": "#c1d971",
  "mimo-v2.6-pro": "#94c474",
  "claude-opus-4-6-thinking": "#ecafca",
  "claude-sonnet-4-6": "#d6b8ff",
  "glm-5.3": "#7996b5",
};

export function normalizeBenchmarkSearch(raw: string): string {
  return String(raw || "")
    .toLowerCase()
    .replaceAll(/[^\p{L}\p{N}]/gu, "");
}

function effortRank(effort: string | undefined): number {
  const idx = EFFORT_ORDER.indexOf(effort || "");
  return idx === -1 ? EFFORT_ORDER.length : idx;
}

function titleWords(text: string): string {
  return text.replace(
    /\b(sol|astra|luna|terra|flash|pro|opus|sonnet|build|fast|thinking)\b/g,
    (w) => w[0].toUpperCase() + w.slice(1),
  );
}

function modelName(name: string): unknown {
  if (name === "deepseek-flash") return "DeepSeek Flash";
  if (name === "deepseek-v4-pro") return "DeepSeek V4 Pro";
  if (name === "gpt-reserve") {
    return SimjectureI18n.live(() => SimjectureI18n.t("ui.gpt-reserve-dynamic-router"));
  }
  if (name === "gpt-oss-120b-medium") return "GPT-OSS 120B";
  if (name.startsWith("gpt-")) {
    return titleWords(name.replace("gpt-", "GPT-").replaceAll("-", " ").replace("GPT ", "GPT-"));
  }
  if (name.startsWith("gemini-")) {
    return titleWords(name.replace("gemini-", "Gemini ").replaceAll("-", " "));
  }
  if (name.startsWith("mimo-")) {
    return titleWords(name.replace("mimo-", "MiMo ").replaceAll("-", " "));
  }
  if (name.startsWith("grok-")) {
    return titleWords(name.replace("grok-", "Grok ").replaceAll("-", " "));
  }
  if (name.startsWith("claude-")) {
    return titleWords(name.replace("claude-", "Claude ").replace("4-6", "4.6").replaceAll("-", " "));
  }
  return name;
}

function agentName(name: string): unknown {
  const table: Record<string, unknown> = {
    codex: "Codex",
    agy: "Antigravity",
    grok: "Grok CLI",
    builtin: SimjectureI18n.live(() => SimjectureI18n.t("ui.api-coding-agent")),
    "codex-glm": "Codex / GLM",
  };
  return table[name] || name;
}

function familyColour(family: string): string {
  const model = family.includes("/") ? family.split("/").slice(1).join("/") : family;
  if (MODEL_COLOURS[model]) return MODEL_COLOURS[model];
  let hash = 0;
  for (const c of model) hash = (hash * 31 + c.charCodeAt(0)) >>> 0;
  return `hsl(${(hash % 36000) / 100} 66% ${52 + ((hash >>> 16) % 16)}%)`;
}

function svgNode(
  tag: string,
  attrs?: Record<string, unknown>,
  text?: unknown,
): SVGElement {
  const n = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "aria-label" || k === "title") {
      SimjectureI18n.attribute(n, k, () => v);
    } else {
      n.setAttribute(k, String(v));
    }
  }
  if (text !== undefined) SimjectureI18n.content(n, text);
  return n;
}
// i18n-technical-end

export function createWorkspaceBenchmarks(): WorkspaceBenchmarksApi {
  let selected = "";
  let resultsSource = "";
  let officialTask = "rz-diagnostics";
  let rankMode = "time";
  let costBasis = "cached";
  let lastCampaignsSig = "";

  const money = (n: number | null | undefined): string =>
    n === null || n === undefined
      ? SimjectureI18n.t("ui.unknown")
      : `$${n.toLocaleString(undefined, { maximumFractionDigits: 5 })}`;
  const seconds = (n: number | null | undefined): string =>
    n === null || n === undefined
      ? SimjectureI18n.t("ui.unknown")
      : n < 60
        ? `${n.toFixed(1)} s`
        : `${(n / 60).toFixed(2)} min`;
  const percent = (n: number): string => `${Math.round(n * 100)}%`;
  const rowTitle = (row: LocalRow): string =>
    `${row.agent} / ${row.model}${
      row.settings?.reasoning_effort
        ? ` \u00b7 ${SimjectureI18n.label(row.settings.reasoning_effort, row.settings.reasoning_effort)}`
        : SimjectureI18n.t("ui.default-effort")
    }`;
  const officialCost = (row: OfficialRow): number | null =>
    costBasis === "cached" ? row.cost_per_attempt : row.uncached_cost_per_attempt;
  const costLabel = (row: OfficialRow): string => {
    const value = officialCost(row);
    if (value === null) {
      return !row.trials
        ? SimjectureI18n.t("ui.no-inference")
        : !row.tariff
          ? SimjectureI18n.t("ui.variable-tariff")
          : SimjectureI18n.t("ui.usage-missing");
    }
    const prefix =
      row.cost_coverage === "partial"
        ? "\u2265 "
        : row.cost_coverage === "estimated"
          ? "\u2248 "
          : "";
    return prefix + money(value);
  };
  const rankKey = (): string =>
    rankMode === "time"
      ? "median_verified_seconds"
      : rankMode === "cost"
        ? costBasis === "cached"
          ? "ranked_cost_per_attempt"
          : "ranked_uncached_cost_per_attempt"
        : "pass_rate";

  function highlightConfigRow(id: string): void {
    document
      .querySelectorAll("#benchmark-leaderboard .benchmark-highlight")
      .forEach((n) => n.classList.remove("benchmark-highlight"));
    const entry = document.querySelector<HTMLElement>(
      `#benchmark-leaderboard tr[data-config="${CSS.escape(id)}"]`,
    );
    if (entry) {
      entry.classList.add("benchmark-highlight");
      entry.tabIndex = -1;
      entry.focus();
      scrollIntoViewSafe(entry, { block: "nearest", behavior: "smooth" });
    }
  }

  function makeTable(headers: unknown[], entries: unknown[][]): HTMLTableElement {
    const t = el("table", undefined, "benchmark-table");
    const h = el("thead");
    const r = el("tr");
    const body = el("tbody");
    for (const text of headers) r.append(el("th", text));
    h.append(r);
    t.append(h, body);
    for (const cells of entries) {
      const row = el("tr");
      for (const value of cells) {
        const cell = el("td");
        cell.append(value instanceof Node ? value : el("span", value));
        row.append(cell);
      }
      body.append(row);
    }
    return t;
  }

  function makeEmpty(titleText: unknown, detail: unknown): HTMLDivElement {
    const n = el("div", undefined, "benchmark-empty");
    n.append(
      icon("external", { size: 16, className: "benchmark-empty-icon" }),
      el("h3", titleText),
      el("p", detail),
    );
    return n;
  }

  function rankBars(rows: OfficialRow[], kind: "time" | "cost"): void {
    const target = $(kind === "time" ? "benchmark-time-bars" : "benchmark-cost-bars");
    if (!target) return;
    target.replaceChildren();
    const metric = (r: OfficialRow): number | null =>
      kind === "cost" ? officialCost(r) : r.passes ? r.median_verified_seconds : 0;
    const ranked = (r: OfficialRow): boolean =>
      r.passes > 0 && metric(r) !== null && (kind === "time" || r.cost_coverage !== "partial");
    const category = (r: OfficialRow): number => (ranked(r) ? 0 : r.passes ? 1 : 2);
    const ordered = [...rows].sort(
      (a, b) =>
        category(a) - category(b) ||
        (category(a) === 0 ? (metric(a) ?? 0) - (metric(b) ?? 0) : 0) ||
        a.model.localeCompare(b.model) ||
        effortRank(a.effort) - effortRank(b.effort),
    );
    const numericVals = ordered
      .map(metric)
      .filter((n): n is number => n !== null && Number.isFinite(n));
    const maximum = Math.max(...numericVals, 1e-9);
    const axis = el("div", undefined, "benchmark-bar-axis");
    axis.append(
      el("span", "0"),
      el(
        "span",
        SimjectureI18n.live(() => (kind === "time" ? seconds(maximum) : money(maximum))),
      ),
    );
    target.append(axis);

    const list = el("ol", undefined, "benchmark-bar-list");
    SimjectureI18n.attribute(list, "aria-label", () =>
      kind === "time"
        ? SimjectureI18n.t("ui.finish-time-ranked-from-fastest-unfinished-runs-are-red")
        : SimjectureI18n.t("ui.task-cost-ranked-from-cheapest-unfinished-runs-show-recorded-spendin"),
    );

    let previous: number | null = null;
    let place = 0;
    let position = 0;
    for (const row of ordered) {
      const value = metric(row);
      const eligible = ranked(row);
      if (eligible) {
        position += 1;
        if (value !== previous) place = position;
        previous = value;
      }
      const item = el(
        "li",
        undefined,
        "benchmark-bar-row" + (!row.passes ? " unfinished" : ""),
      );
      item.dataset.config = row.id;
      item.dataset.value = value === null ? "" : String(value);
      item.dataset.finished = String(row.passes > 0);
      item.dataset.rank = eligible ? String(place) : "";
      item.append(el("span", eligible ? String(place) : "\u2014", "benchmark-bar-rank"));

      const label = el("div", undefined, "benchmark-bar-label");
      label.append(
        el("strong", SimjectureI18n.live(() => modelName(row.family_label))),
        el(
          "small",
          SimjectureI18n.live(
            () => `${SimjectureI18n.label(row.effort || "default")} \u00b7 ${agentName(row.agent)}`,
          ),
        ),
      );
      item.append(label);

      const track = el("div", undefined, "benchmark-bar-track");
      const bar = el("span", undefined, "benchmark-bar-fill");
      bar.style.width = value === null ? "0%" : `${(value / maximum) * 100}%`;
      bar.style.backgroundColor = row.passes ? familyColour(row.family) : UNFINISHED_COLOUR;
      if (!row.passes && kind === "time") bar.style.height = "0";
      if (row.cost_coverage === "partial" && kind === "cost") bar.classList.add("partial");
      track.append(bar);
      item.append(track);

      const text = SimjectureI18n.live(() =>
        !row.passes
          ? kind === "cost"
            ? costLabel(row) + SimjectureI18n.t("ui.unfinished")
            : SimjectureI18n.t("ui.unfinished-2")
          : value === null
            ? SimjectureI18n.t("ui.no-fixed-tariff")
            : kind === "time"
              ? seconds(value)
              : costLabel(row),
      );
      item.append(el("span", text, "benchmark-bar-value"));
      item.tabIndex = 0;
      item.setAttribute("role", "button");
      SimjectureI18n.attribute(
        item,
        "aria-label",
        () =>
          `${modelName(row.family_label)} ${SimjectureI18n.label(row.effort || "default")}, ${text}`,
      );
      SimjectureI18n.attribute(
        item,
        "title",
        () =>
          `${row.passes}/${row.trials}${SimjectureI18n.t("ui.verified-completions")}${
            row.cost_coverage === "partial" && kind === "cost"
              ? SimjectureI18n.t("ui.recorded-cost-lower-bound-unranked")
              : ""
          }`,
      );
      const choose = () => highlightConfigRow(row.id);
      item.onclick = choose;
      item.onkeydown = (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          choose();
        }
      };
      list.append(item);
    }
    target.append(list);
  }

  function officialPlot(rows: OfficialRow[], task: OfficialTask): void {
    const target = $("benchmark-tradeoff");
    const legend = $("benchmark-series-legend");
    if (!target || !legend) return;
    target.replaceChildren();
    legend.replaceChildren();
    const points = rows.filter((r) => {
      const c = officialCost(r);
      return (
        r.passes > 0 &&
        r.median_verified_seconds !== null &&
        c !== null &&
        c > 0 &&
        r.cost_coverage !== "partial"
      );
    });
    if (!points.length) {
      target.append(
        makeEmpty(
          SimjectureI18n.message("ui.no-measurements-match-this-filter"),
          SimjectureI18n.message("ui.clear-the-model-or-effort-filter-to-see-the-published-results"),
        ),
      );
      return;
    }

    const svg = svgNode("svg", {
      viewBox: "0 0 1000 440",
      role: "img",
      "aria-label": SimjectureI18n.message(
        "ui.cost-time-pareto-plot-lower-cost-is-left-faster-completion-is-top-up",
      ),
    });
    const x0 = 90;
    const x1 = 958;
    const y0 = 365;
    const y1 = 45;
    const xmax = Math.max(task.budget_seconds || 0, 1);
    const costs = points.map((r) => officialCost(r) as number).filter((n) => n > 0);
    const minCost = Math.min(...costs);
    const maxCost = Math.max(...costs);
    const logmin = Math.log10(minCost * 0.75);
    const rawLogmax = Math.log10(maxCost * 1.4);
    const logmax = rawLogmax > logmin ? rawLogmax : logmin + 1;
    const x = (r: OfficialRow) =>
      x0 + ((x1 - x0) * (Math.log10(officialCost(r) as number) - logmin)) / (logmax - logmin);
    const y = (r: OfficialRow) => y1 + ((y0 - y1) * (r.median_verified_seconds as number)) / xmax;

    for (let i = 0; i <= 5; i += 1) {
      const py = y1 + ((y0 - y1) * i) / 5;
      svg.append(svgNode("line", { x1: x0, x2: x1, y1: py, y2: py, class: "benchmark-gridline" }));
      svg.append(
        svgNode(
          "text",
          { x: x0 - 15, y: py + 4, "text-anchor": "end" },
          ((xmax * i) / 5 / 60).toLocaleString(undefined, { maximumFractionDigits: 1 }),
        ),
      );
    }

    const ticks: number[] = [];
    for (let power = Math.floor(logmin); power <= Math.ceil(logmax); power += 1) {
      for (const multiple of [1, 2, 5]) {
        const v = multiple * 10 ** power;
        const lv = Math.log10(v);
        if (lv >= logmin && lv <= logmax) ticks.push(v);
      }
    }
    for (const v of ticks) {
      const px = x0 + ((x1 - x0) * (Math.log10(v) - logmin)) / (logmax - logmin);
      svg.append(svgNode("line", { x1: px, x2: px, y1, y2: y0, class: "benchmark-gridline" }));
      svg.append(
        svgNode("text", { x: px, y: y0 + 28, "text-anchor": "middle" }, SimjectureI18n.live(() => money(v))),
      );
    }
    svg.append(
      svgNode(
        "text",
        { x: x0, y: 22, class: "benchmark-axis-title" },
        SimjectureI18n.message("ui.verified-finish-time-minutes-faster-at-top"),
      ),
    );
    svg.append(
      svgNode(
        "text",
        { x: (x0 + x1) / 2, y: 427, "text-anchor": "middle", class: "benchmark-axis-title" },
        SimjectureI18n.message("ui.api-equivalent-cost-per-attempt-usd-log-scale-cheaper-to-the-left"),
      ),
    );
    const frontier = points.filter(
      (r) =>
        !points.some(
          (o) =>
            o !== r &&
            (officialCost(o) as number) <= (officialCost(r) as number) &&
            (o.median_verified_seconds as number) <= (r.median_verified_seconds as number) &&
            ((officialCost(o) as number) < (officialCost(r) as number) ||
              (o.median_verified_seconds as number) < (r.median_verified_seconds as number)),
        ),
    );
    svg.append(
      svgNode(
        "text",
        { x: x0 + 8, y: y1 + 20, class: "benchmark-better-corner" },
        SimjectureI18n.message("ui.better-less-cost-less-time"),
      ),
    );

    const families = new Map<string, OfficialRow[]>();
    for (const r of points) {
      let bucket = families.get(r.family);
      if (!bucket) {
        bucket = [];
        families.set(r.family, bucket);
      }
      bucket.push(r);
    }
    const currentSearch = $<HTMLInputElement>("benchmark-search")?.value || "";
    for (const [family, variants] of families) {
      variants.sort((a, b) => effortRank(a.effort) - effortRank(b.effort));
      if (variants.length > 1) {
        const path = svgNode("polyline", {
          points: variants.map((r) => `${x(r)},${y(r)}`).join(" "),
          fill: "none",
          stroke: familyColour(family),
          "stroke-width": 2,
          "stroke-dasharray": "7 5",
          opacity: 0.65,
          class: "benchmark-effort-line",
          "data-family": family,
        });
        path.append(
          svgNode(
            "title",
            {},
            SimjectureI18n.live(
              () =>
                `${variants[0].family_label} \u00b7 ${variants.map((r) => SimjectureI18n.label(r.effort)).join(" \u2192 ")}`,
            ),
          ),
        );
        svg.append(path);
      }
      const button = el("button", undefined, "benchmark-series-button");
      button.type = "button";
      button.setAttribute("aria-pressed", String(currentSearch === variants[0].family_label));
      const swatch = el(
        "span",
        undefined,
        "benchmark-series-swatch" + (variants.length > 1 ? " effort" : ""),
      );
      swatch.style.backgroundColor = familyColour(family);
      button.append(swatch, el("span", SimjectureI18n.live(() => modelName(variants[0].family_label))));
      button.onclick = () => {
        const search = $<HTMLInputElement>("benchmark-search");
        if (!search) return;
        search.value = search.value === variants[0].family_label ? "" : variants[0].family_label;
        search.dispatchEvent(new Event("input"));
      };
      legend.append(button);
    }

    const tooltip = el("div", undefined, "benchmark-plot-tooltip");
    tooltip.hidden = true;
    const placedLabels: Array<{ left: number; top: number; right: number; bottom: number }> = [];
    for (const row of points) {
      const colour = familyColour(row.family);
      const isFrontier = frontier.includes(row);
      const dot = svgNode("circle", {
        cx: x(row),
        cy: y(row),
        r: isFrontier ? 9 : 7,
        fill: colour,
        stroke: isFrontier ? "var(--ink)" : colour,
        "stroke-width": isFrontier ? 3 : 2.5,
        tabindex: 0,
        role: "button",
        class: "benchmark-official-dot" + (isFrontier ? " pareto" : ""),
        "data-model": row.model,
        "data-effort": row.effort || "default",
        "data-cost": officialCost(row),
        "data-time": row.median_verified_seconds,
        "aria-label": SimjectureI18n.live(
          () =>
            `${row.model} ${SimjectureI18n.label(row.effort || "default")}, ${costLabel(row)}, ${seconds(row.median_verified_seconds)}`,
        ),
      });
      const label = SimjectureI18n.live(() =>
        SimjectureI18n.t("ui.effort-3", {
          p0: row.model,
          p1: SimjectureI18n.label(row.effort || "default"),
        }),
      );
      dot.append(
        svgNode(
          "title",
          {},
          SimjectureI18n.live(
            () =>
              `${label} \u00b7 ${row.passes}/${row.trials}${SimjectureI18n.t("ui.completed")}${costLabel(row)}${SimjectureI18n.t("ui.per-attempt")}${seconds(row.median_verified_seconds)}${isFrontier ? SimjectureI18n.t("ui.observed-pareto-frontier") : ""}`,
          ),
        ),
      );
      const showTip = () => {
        tooltip.replaceChildren(
          el("strong", label),
          el(
            "span",
            SimjectureI18n.live(
              () =>
                `${costLabel(row)}${SimjectureI18n.t("ui.per-attempt")}${seconds(row.median_verified_seconds)}`,
            ),
          ),
          el(
            "small",
            SimjectureI18n.live(
              () =>
                `${row.passes}/${row.trials}${SimjectureI18n.t("ui.completed-2")}${row.cost_coverage === "estimated" ? SimjectureI18n.t("ui.agy-counter-estimate") : ""}${isFrontier ? SimjectureI18n.t("ui.pareto-frontier") : ""}`,
            ),
          ),
        );
        tooltip.hidden = false;
      };
      dot.addEventListener("mouseenter", showTip);
      dot.addEventListener("focus", showTip);
      dot.addEventListener("mouseleave", () => {
        tooltip.hidden = true;
      });
      dot.addEventListener("blur", () => {
        tooltip.hidden = true;
      });
      const choose = () => highlightConfigRow(row.id);
      dot.addEventListener("click", choose);
      dot.addEventListener("keydown", (e) => {
        const ke = e as KeyboardEvent;
        if (ke.key === "Enter" || ke.key === " ") {
          ke.preventDefault();
          choose();
        }
      });
      svg.append(dot);
      if ((families.get(row.family)?.length || 0) > 1) {
        const width =
          SimjectureI18n.label(row.effort || "").length *
          (SimjectureI18n.getLanguage() === "zh-CN" ? 12 : 6.5);
        const candidates: Array<[number, number]> = [
          [9, -10],
          [9, 18],
          [-width - 9, -10],
          [-width - 9, 18],
          [0, -25],
          [0, 32],
        ];
        const offset = candidates.find(([dx, dy]) => {
          const box = {
            left: x(row) + dx,
            top: y(row) + dy - 10,
            right: x(row) + dx + width,
            bottom: y(row) + dy + 3,
          };
          if (box.left < x0 || box.right > x1 || box.top < y1 || box.bottom > y0) return false;
          if (
            placedLabels.some(
              (b) =>
                box.left < b.right + 4 &&
                box.right > b.left - 4 &&
                box.top < b.bottom + 3 &&
                box.bottom > b.top - 3,
            )
          ) {
            return false;
          }
          placedLabels.push(box);
          return true;
        });
        if (offset) {
          const effLabel = svgNode(
            "text",
            { x: x(row) + offset[0], y: y(row) + offset[1], class: "benchmark-effort-label" },
            SimjectureI18n.live(() => SimjectureI18n.label(row.effort)),
          );
          (effLabel as unknown as HTMLElement).style.fill = colour;
          svg.append(effLabel);
        }
      }
    }
    target.append(svg, tooltip);
    const plotTitle = $("benchmark-plot-title");
    if (plotTitle) {
      SimjectureI18n.bindText(plotTitle, () => SimjectureI18n.t("ui.cost-time-pareto-plot"));
    }
    const chartNote = $("benchmark-chart-note");
    if (chartNote) {
      SimjectureI18n.bindText(chartNote, () =>
        SimjectureI18n.t("ui.upper-left-is-better-cheaper-to-the-left-faster-at-the-top-outlined-"),
      );
    }
  }

  function officialBoard(publication: OfficialPublication): void {
    if (!publication.tasks?.length) {
      $("benchmark-task-tabs")?.replaceChildren();
      $("benchmark-task-brief")?.replaceChildren();
      $("benchmark-leaderboard")?.replaceChildren();
      $("benchmark-tradeoff")?.replaceChildren();
      return;
    }
    const task = publication.tasks.find((t) => t.id === officialTask) || publication.tasks[0];
    officialTask = task.id;
    const tabs = $("benchmark-task-tabs");
    if (tabs) {
      tabs.replaceChildren();
      for (const t of publication.tasks) {
        const b = el(
          "button",
          SimjectureI18n.live(() => SimjectureI18n.known(`ui.benchmark-official.${t.id}.title`, t.title)),
          "benchmark-task-tab",
        );
        b.type = "button";
        b.setAttribute("aria-pressed", String(t.id === task.id));
        b.onclick = () => {
          officialTask = t.id;
          officialBoard(publication);
        };
        tabs.append(b);
      }
    }
    const brief = $("benchmark-task-brief");
    if (brief) {
      brief.replaceChildren(
        el(
          "p",
          SimjectureI18n.live(() =>
            SimjectureI18n.known(`ui.benchmark-official.${task.id}.description`, task.description),
          ),
        ),
        el(
          "span",
          SimjectureI18n.live(() =>
            SimjectureI18n.known(`ui.benchmark-official.${task.id}.inputs`, task.inputs),
          ),
        ),
        el(
          "span",
          SimjectureI18n.live(() =>
            SimjectureI18n.t(
              task.repeats === 1 ? "benchmarks.scheduleSummary.one" : "benchmarks.scheduleSummary.other",
              { minutes: task.budget_seconds / 60, repeats: task.repeats },
            ),
          ),
        ),
      );
    }

    const redraw = () => {
      const searchInput = $<HTMLInputElement>("benchmark-search");
      const effortSelect = $<HTMLSelectElement>("benchmark-effort-filter");
      const search = normalizeBenchmarkSearch(searchInput?.value || "");
      const effort = effortSelect?.value || "all";
      const rows = task.rows.filter((r) => {
        if (!(r.trials > 0)) return false;
        const haystack = normalizeBenchmarkSearch(
          `${r.agent} ${String(agentName(r.agent))} ${r.model} ${String(modelName(r.family_label))}`,
        );
        return haystack.includes(search) && (effort === "all" || (r.effort || "default") === effort);
      });
      const key = rankKey();
      rows.sort(
        (a, b) =>
          (a.ranks[key] ?? Infinity) - (b.ranks[key] ?? Infinity) ||
          a.model.localeCompare(b.model) ||
          effortRank(a.effort) - effortRank(b.effort),
      );
      const entries = rows.map((row) => {
        const identity = el("div", undefined, "benchmark-model-identity");
        identity.append(
          el("strong", SimjectureI18n.live(() => modelName(row.family_label))),
          el("small", SimjectureI18n.live(() => agentName(row.agent))),
        );
        SimjectureI18n.attribute(
          identity,
          "title",
          () => `${row.model} \u00b7 ${row.agent_version || SimjectureI18n.t("ui.version-unavailable")}`,
        );
        const receipts = el("details");
        receipts.append(
          el(
            "summary",
            SimjectureI18n.live(() =>
              SimjectureI18n.t(
                row.trials === 1 ? "benchmarks.viewAttempts.one" : "benchmarks.viewAttempts.other",
                { count: row.trials },
              ),
            ),
          ),
        );
        const token = (n: number | null | undefined) =>
          n === null || n === undefined ? SimjectureI18n.t("ui.not-recorded") : n.toLocaleString();
        receipts.append(
          makeTable(
            [
              SimjectureI18n.message("ui.elapsed"),
              SimjectureI18n.message("ui.input-incl-cache"),
              SimjectureI18n.message("ui.cached-input"),
              SimjectureI18n.message("ui.output"),
              SimjectureI18n.message("ui.cost"),
              SimjectureI18n.message("ui.result"),
            ],
            row.receipts.map((receipt) => [
              SimjectureI18n.live(() => seconds(receipt.wall_seconds)),
              SimjectureI18n.live(() => token(receipt.usage.input_tokens)),
              SimjectureI18n.live(() => token(receipt.usage.cached_input_tokens)),
              SimjectureI18n.live(() => token(receipt.usage.output_tokens)),
              SimjectureI18n.live(() => {
                const prefix =
                  receipt.coverage === "partial"
                    ? "\u2265 "
                    : receipt.coverage === "agy-estimate"
                      ? "\u2248 "
                      : "";
                return (
                  prefix + money(costBasis === "cached" ? receipt.cost_usd : receipt.uncached_cost_usd)
                );
              }),
              SimjectureI18n.live(() => {
                if (receipt.passed) return SimjectureI18n.t("ui.complete");
                if (receipt.provider_interruption) {
                  return SimjectureI18n.t("ui.quota-interrupted-after-work");
                }
                if (receipt.numeric_passed && !receipt.findings_present) {
                  return SimjectureI18n.t("ui.numbers-pass-findings-missing");
                }
                return SimjectureI18n.t("ui.incomplete-contract");
              }),
            ]),
          ),
        );
        if (row.unavailable_attempts) {
          receipts.append(
            el(
              "p",
              SimjectureI18n.live(
                () =>
                  row.unavailable_attempts +
                  SimjectureI18n.t("ui.attempts-unavailable-before-inference-excluded-from-scores"),
              ),
              "field-help",
            ),
          );
        }
        identity.append(receipts);

        const score = el("div");
        score.append(
          el(
            "strong",
            SimjectureI18n.live(() =>
              row.trials ? percent(row.pass_rate) : SimjectureI18n.t("ui.unavailable-2"),
            ),
          ),
          el(
            "small",
            SimjectureI18n.live(() =>
              row.trials
                ? `${row.passes}/${row.trials}${SimjectureI18n.t("ui.complete-2")}`
                : SimjectureI18n.t("ui.no-successful-inference"),
            ),
          ),
        );
        const numerical = el("div");
        numerical.append(
          el("strong", row.trials ? percent(row.numeric_passes / row.trials) : "\u2014"),
          el(
            "small",
            SimjectureI18n.live(() =>
              row.trials
                ? `${row.numeric_passes}/${row.trials}${SimjectureI18n.t("ui.numerical-passes")}`
                : "",
            ),
          ),
        );
        const cost = el("div");
        cost.append(
          el("strong", SimjectureI18n.live(() => costLabel(row))),
          el(
            "small",
            SimjectureI18n.live(() =>
              row.cost_coverage === "estimated"
                ? SimjectureI18n.t("ui.agy-estimate")
                : row.cost_coverage === "partial"
                  ? SimjectureI18n.t("ui.partial-receipt-unranked-by-cost")
                  : row.tariff?.reference
                    ? SimjectureI18n.t("ui.groq-tariff-reference")
                    : row.trials
                      ? SimjectureI18n.t("ui.api-equivalent")
                      : "",
            ),
          ),
        );
        const rate = el("div");
        rate.append(
          el(
            "span",
            SimjectureI18n.live(() =>
              row.tariff
                ? `${money(row.tariff.input)} / ${money(row.tariff.output)}`
                : SimjectureI18n.t("ui.variable-routing"),
            ),
          ),
        );
        if (row.tariff) {
          const tariff = row.tariff;
          const label = SimjectureI18n.live(() =>
            tariff.reference
              ? SimjectureI18n.t("ui.reference-source")
              : SimjectureI18n.t("ui.vendor-tariff"),
          );
          const safeUrl = safeExternalHttpUrl(tariff.source);
          if (safeUrl) {
            const link = el("a", label);
            link.href = safeUrl;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            rate.append(link);
          } else {
            rate.append(el("span", label));
          }
          SimjectureI18n.attribute(
            rate,
            "title",
            () =>
              tariff.basis ||
              SimjectureI18n.t("ui.input-output-usd-per-million-tokens-this-is-separate-from-task-cost"),
          );
        }
        return [
          String(row.ranks[key] ?? "\u2014"),
          identity,
          SimjectureI18n.live(() => SimjectureI18n.label(row.effort || "default")),
          score,
          numerical,
          row.median_verified_seconds === null
            ? row.trials
              ? SimjectureI18n.live(() => SimjectureI18n.t("ui.not-completed"))
              : "\u2014"
            : seconds(row.median_verified_seconds),
          cost,
          rate,
        ];
      });

      const container = $("benchmark-leaderboard");
      if (container) {
        const wrap = el("div", undefined, "benchmark-table-scroll");
        container.replaceChildren();
        const t = makeTable(
          [
            SimjectureI18n.message("ui.rank"),
            SimjectureI18n.message("ui.model-coding-agent"),
            SimjectureI18n.message("ui.effort"),
            SimjectureI18n.message("ui.completion"),
            SimjectureI18n.message("ui.numerical-checks"),
            SimjectureI18n.message("ui.completion-time"),
            SimjectureI18n.message("ui.cost-attempt-usd"),
            SimjectureI18n.message("ui.token-tariff-in-out-per-1m"),
          ],
          entries,
        );
        wrap.append(t);
        container.append(wrap);
        Array.from(t.tBodies[0].rows).forEach((tr, i) => {
          tr.dataset.config = rows[i].id;
          tr.classList.toggle("benchmark-unfinished", !rows[i].passes);
        });
        const sortCols: Array<[number, string, string]> = [
          [3, "score", "ui.completion"],
          [5, "time", "ui.completion-time"],
          [6, "cost", "ui.cost-attempt-usd"],
        ];
        for (const [index, mode, labelKey] of sortCols) {
          const th = t.tHead?.rows[0]?.cells[index];
          if (!th) continue;
          const sortDir = rankMode === mode ? (mode === "score" ? "descending" : "ascending") : "none";
          const b = el("button", undefined, "benchmark-sort-heading");
          b.append(el("span", SimjectureI18n.message(labelKey)));
          if (rankMode === mode) {
            b.append(icon(mode === "score" ? "arrow-down" : "arrow-up", { size: 12 }));
          }
          b.type = "button";
          b.onclick = () => {
            const sortSelect = $<HTMLSelectElement>("benchmark-sort");
            if (sortSelect) sortSelect.value = mode;
            rankMode = mode;
            redraw();
          };
          th.replaceChildren(b);
          th.setAttribute("aria-sort", sortDir);
        }
      }
      rankBars(rows, "time");
      rankBars(rows, "cost");
      officialPlot(rows, task);
      const rankingNote = $("benchmark-ranking-note");
      if (rankingNote) {
        SimjectureI18n.bindText(
          rankingNote,
          () =>
            SimjectureI18n.t(
              "ui.time-rank-median-independently-verified-completion-cost-rank-mean-ap",
            ) +
            (task.repeats === 1
              ? SimjectureI18n.t(
                  "ui.rz-has-one-measured-attempt-per-configuration-ranks-describe-this-in",
                )
              : SimjectureI18n.t(
                  "ui.csv-schedules-five-fresh-attempts-quota-blocked-attempts-are-exclude",
                )) +
            SimjectureI18n.t(
              "ui.api-tariffs-are-published-prices-task-cost-depends-on-tokens-used",
            ),
        );
      }
    };

    const searchInput = $<HTMLInputElement>("benchmark-search");
    if (searchInput) searchInput.oninput = redraw;
    const effortSelect = $<HTMLSelectElement>("benchmark-effort-filter");
    if (effortSelect) effortSelect.onchange = redraw;
    const sortSelect = $<HTMLSelectElement>("benchmark-sort");
    if (sortSelect) {
      sortSelect.value = rankMode;
      sortSelect.onchange = () => {
        rankMode = sortSelect.value;
        redraw();
      };
    }
    const costSelect = $<HTMLSelectElement>("benchmark-cost-basis");
    if (costSelect) {
      costSelect.value = costBasis;
      costSelect.onchange = () => {
        costBasis = costSelect.value;
        redraw();
      };
    }
    redraw();
  }

  function scatter(rows: LocalRow[]): void {
    const points = rows.filter(
      (r) => r.api_tokens_usd_per_success !== null && r.seconds_per_success !== null,
    );
    const target = $("benchmark-tradeoff");
    if (!target) return;
    target.replaceChildren();
    if (!points.length) {
      target.append(
        makeEmpty(
          SimjectureI18n.message("ui.tradeoffs-need-measured-usage-and-timing"),
          SimjectureI18n.message(
            "ui.missing-cost-stays-unknown-complete-timed-trial-metadata-will-place-",
          ),
        ),
      );
      return;
    }
    const svg = svgNode("svg", {
      viewBox: "0 0 760 290",
      role: "img",
      "aria-label": SimjectureI18n.message(
        "ui.estimated-token-cost-and-elapsed-time-per-verified-success-includes-",
      ),
    });
    const xvalue = (r: LocalRow) => r.api_tokens_usd_per_success as number;
    const yvalue = (r: LocalRow) => r.seconds_per_success as number;
    const xmax = Math.max(...points.map(xvalue), 0.000001) * 1.15;
    const ymax = Math.max(...points.map(yvalue), 1) * 1.15;
    for (let i = 0; i <= 4; i += 1) {
      const gx = 85 + i * 150;
      const gy = 40 + i * 50;
      svg.append(svgNode("line", { x1: gx, x2: gx, y1: 40, y2: 240, class: "benchmark-gridline" }));
      svg.append(svgNode("line", { x1: 85, x2: 685, y1: gy, y2: gy, class: "benchmark-gridline" }));
      svg.append(
        svgNode("text", { x: gx, y: 263, "text-anchor": "middle" }, SimjectureI18n.live(() => money((i * xmax) / 4))),
      );
      svg.append(
        svgNode("text", { x: 73, y: gy + 4, "text-anchor": "end" }, SimjectureI18n.live(() => seconds((i * ymax) / 4))),
      );
    }
    svg.append(
      svgNode(
        "text",
        { x: 385, y: 285, "text-anchor": "middle" },
        SimjectureI18n.message("ui.token-estimate-verified-success"),
      ),
    );
    svg.append(
      svgNode("text", { x: 85, y: 20 }, SimjectureI18n.message("ui.elapsed-time-verified-success")),
    );
    points.forEach((row) => {
      const frontier = Boolean(row.pareto);
      const dot = svgNode("circle", {
        cx: 85 + (600 * xvalue(row)) / xmax,
        cy: 40 + (200 * yvalue(row)) / ymax,
        r: frontier ? 8 : 6,
        fill: familyColour(`${row.agent}/${row.model}`),
        class: frontier ? "benchmark-dot frontier" : "benchmark-dot",
        tabindex: 0,
        role: "button",
        "aria-label": SimjectureI18n.live(() =>
          SimjectureI18n.t("ui.pass-rate-per-success", {
            p0: rowTitle(row),
            p1: percent(row.pass_rate),
            p2: money(row.api_tokens_usd_per_success),
            p3: seconds(row.seconds_per_success),
            p4: row.provisional ? SimjectureI18n.t("ui.provisional") : "",
          }),
        ),
      });
      dot.append(
        svgNode(
          "title",
          {},
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.passed-per-trial-per-success", {
              p0: rowTitle(row),
              p1: row.passes,
              p2: row.trials,
              p3: seconds(row.mean_trial_seconds),
              p4: money(row.api_tokens_usd_per_success),
              p5: seconds(row.seconds_per_success),
              p6: row.provisional ? SimjectureI18n.t("ui.provisional-fewer-than-five-trials") : "",
            }),
          ),
        ),
      );
      const focusRow = () => {
        const entries = document.querySelectorAll<HTMLElement>(
          "#benchmark-leaderboard > .benchmark-table-scroll > table > tbody > tr",
        );
        entries.forEach((n) => n.classList.remove("benchmark-highlight"));
        const index = rows.indexOf(row);
        const entry = entries[index];
        if (entry) {
          entry.classList.add("benchmark-highlight");
          entry.tabIndex = -1;
          entry.focus();
          scrollIntoViewSafe(entry, { block: "nearest", behavior: "smooth" });
        }
      };
      dot.addEventListener("click", focusRow);
      dot.addEventListener("keydown", (e) => {
        const ke = e as KeyboardEvent;
        if (ke.key === "Enter" || ke.key === " ") {
          ke.preventDefault();
          focusRow();
        }
      });
      svg.append(dot);
    });
    target.append(svg);
  }

  function localBoard(cohort: LocalCohort | undefined): void {
    const container = $("benchmark-leaderboard");
    if (!container) return;
    container.replaceChildren();
    const cohortNote = $("benchmark-cohort-note");
    if (!cohort) {
      if (cohortNote) {
        SimjectureI18n.bindText(cohortNote, () =>
          SimjectureI18n.t(
            "ui.each-comparison-holds-the-task-prompt-hardware-deadline-harness-and-",
          ),
        );
      }
      container.append(
        makeEmpty(
          SimjectureI18n.message("ui.build-the-first-comparison"),
          SimjectureI18n.message(
            "ui.prepare-a-task-below-or-import-final-host-grades-from-fresh-timed-tr",
          ),
        ),
      );
      scatter([]);
      return;
    }
    const scope = cohort.scope;
    if (cohortNote) {
      SimjectureI18n.bindText(cohortNote, () =>
        SimjectureI18n.t("benchmarks.cohortSummary", {
          task: scope.task,
          version: scope.pack_version,
          hardware: scope.hardware,
          seconds: scope.budget_seconds,
          backend: scope.execution_backend || SimjectureI18n.t("ui.execution-unknown"),
          harness: scope.harness_version,
          runner: scope.runner_version,
        }),
      );
    }
    const entries = cohort.rows.map((row) => {
      const identity = el("div");
      const quality = el("div");
      identity.append(
        el("strong", row.model),
        el(
          "small",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("benchmarks.agentVersionEffort", {
              agent: row.agent,
              version: row.agent_version || "",
              effort: SimjectureI18n.label(row.settings?.reasoning_effort || "default"),
            }),
          ),
        ),
      );
      SimjectureI18n.attribute(identity, "title", () =>
        [
          row.model_version || row.model,
          row.settings?.reasoning_effort
            ? SimjectureI18n.label(row.settings.reasoning_effort, row.settings.reasoning_effort)
            : SimjectureI18n.t("ui.provider-default"),
        ]
          .filter(Boolean)
          .join(" \u00b7 "),
      );
      const receipts = el("details");
      receipts.append(el("summary", SimjectureI18n.message("ui.trial-measurements")));
      const tokens = (n: number | null | undefined) =>
        n === null || n === undefined ? SimjectureI18n.t("ui.unknown") : n.toLocaleString();
      receipts.append(
        makeTable(
          [
            SimjectureI18n.message("ui.elapsed"),
            SimjectureI18n.message("ui.input-tokens"),
            SimjectureI18n.message("ui.cached-input"),
            SimjectureI18n.message("ui.output-tokens"),
            SimjectureI18n.message("ui.delivery"),
          ],
          row.receipts.map((r) => [
            SimjectureI18n.live(() => seconds(r.wall_seconds)),
            SimjectureI18n.live(() => tokens(r.usage.input_tokens)),
            SimjectureI18n.live(() => tokens(r.usage.cached_input_tokens)),
            SimjectureI18n.live(() => tokens(r.usage.output_tokens)),
            SimjectureI18n.live(() =>
              r.passed
                ? SimjectureI18n.t("ui.verified-pass")
                : r.provider_interruption
                  ? SimjectureI18n.t("ui.interrupted", { p0: r.provider_interruption })
                  : r.numeric_passed && r.findings_present === false
                    ? SimjectureI18n.t("ui.numbers-pass-findings-missing-2")
                    : r.deadline_missed
                      ? SimjectureI18n.t("ui.verified-after-deadline")
                      : SimjectureI18n.t("ui.incomplete-contract"),
            ),
          ]),
        ),
      );
      identity.append(receipts);
      quality.append(
        el("strong", `${percent(row.pass_rate)} \u00b7 ${row.passes}/${row.trials}`),
        el(
          "small",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("benchmarks.confidenceInterval", {
              interval: row.pass_rate_95_interval.map(percent).join("\u2013"),
            }),
          ),
        ),
      );
      const status = el(
        "span",
        SimjectureI18n.live(() =>
          row.provisional
            ? SimjectureI18n.t("ui.provisional-2")
            : !row.passes
              ? SimjectureI18n.t("ui.no-verified-success")
              : row.pareto === true
                ? SimjectureI18n.t("ui.pareto-frontier-2")
                : row.pareto === false
                  ? SimjectureI18n.t("ui.tradeoff-dominated")
                  : row.pareto_quality_time
                    ? SimjectureI18n.t("ui.time-frontier-cost-unknown")
                    : SimjectureI18n.t("ui.cost-incomplete"),
        ),
        `benchmark-badge ${row.pareto ? "frontier" : ""}`,
      );
      SimjectureI18n.attribute(status, "title", () =>
        SimjectureI18n.t("benchmarks.measurementHint", {
          seconds: seconds(row.median_verified_seconds),
          late: row.deadline_misses || 0,
          unpriced: row.trials_without_price || 0,
        }),
      );
      return [
        identity,
        String(row.trials),
        quality,
        SimjectureI18n.live(() => seconds(row.mean_trial_seconds)),
        SimjectureI18n.live(() => seconds(row.seconds_per_success)),
        SimjectureI18n.live(() => money(row.api_tokens_usd_per_success)),
        SimjectureI18n.live(() => money(row.reported_usd_per_success)),
        status,
      ];
    });
    const wrap = el("div", undefined, "benchmark-table-scroll");
    wrap.append(
      makeTable(
        [
          SimjectureI18n.message("ui.agent-configuration"),
          SimjectureI18n.message("ui.trials"),
          SimjectureI18n.message("ui.pass-rate"),
          SimjectureI18n.message("ui.mean-trial-time"),
          SimjectureI18n.message("ui.time-success"),
          SimjectureI18n.message("ui.token-estimate-success"),
          SimjectureI18n.message("ui.reported-success"),
          SimjectureI18n.message("ui.sample-status"),
        ],
        entries,
      ),
    );
    container.append(wrap);
    scatter(cohort.rows);
  }

  function runDialog(pack: BenchmarkPack, actions: BenchmarkActions): void {
    const dialog = el("dialog", undefined, "research-action-dialog benchmark-run-dialog");
    const form = el("form");
    SimjectureI18n.attribute(dialog, "aria-label", () => SimjectureI18n.t("ui.benchmark-your-model"));
    form.append(
      el("h2", SimjectureI18n.message("ui.benchmark-your-model")),
      el(
        "p",
        SimjectureI18n.message("ui.run-fresh-timed-trials-with-your-installed-coding-agent-or-the-api-c"),
        "field-help",
      ),
    );
    const field = <T extends HTMLElement>(label: unknown, input: T): T => {
      const row = el("label", label);
      SimjectureI18n.attribute(input, "aria-label", () => label);
      row.append(input);
      form.append(row);
      return input;
    };
    const backend = field(SimjectureI18n.message("ui.coding-agent"), el("select"));
    for (const id of ["codex", "codex-glm", "grok", "agy", "builtin"]) {
      const option = el("option", agentName(id));
      option.value = id;
      backend.append(option);
    }
    const model = field(SimjectureI18n.message("ui.model-id-suggestions-or-your-own"), el("input"));
    model.required = true;
    model.maxLength = 160;
    model.autocomplete = "off";
    const suggestions = el("datalist");
    suggestions.id = `benchmark-model-${createRequestKey()}`;
    model.setAttribute("list", suggestions.id);
    form.append(suggestions);

    const effort = field(SimjectureI18n.message("ui.reasoning-effort"), el("select"));
    for (const value of ["", "low", "medium", "high", "xhigh", "max", "ultra"]) {
      const option = el(
        "option",
        SimjectureI18n.live(() => value || SimjectureI18n.t("ui.provider-default")),
      );
      if (value) SimjectureI18n.bindText(option, () => SimjectureI18n.label(value, value));
      option.value = value;
      effort.append(option);
    }
    const taskList = el("fieldset");
    taskList.append(el("legend", SimjectureI18n.message("ui.tasks")));
    const checks: Array<[HTMLInputElement, string]> = [];
    for (const task of pack.tasks || []) {
      const row = el("label");
      const check = el("input");
      check.type = "checkbox";
      check.checked = true;
      checks.push([check, task.id]);
      row.append(
        check,
        el(
          "span",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.p0-p1-min-per-trial", {
              p0: SimjectureI18n.known(`ui.benchmark-task.${task.id}.title`, task.title),
              p1: task.seconds / 60,
            }),
          ),
        ),
      );
      taskList.append(row);
    }
    form.append(taskList);

    const repeats = field(SimjectureI18n.message("ui.fresh-trials-per-task"), el("input"));
    repeats.type = "number";
    repeats.min = "1";
    repeats.max = "20";
    repeats.value = "5";
    repeats.required = true;

    const advanced = el("details");
    advanced.append(el("summary", SimjectureI18n.message("ui.advanced-settings")));
    const workerLabel = el("label", SimjectureI18n.message("ui.parallel-trials"));
    const workers = el("input");
    workers.type = "number";
    workers.min = "1";
    workers.max = "8";
    workers.value = "1";
    workerLabel.append(workers);
    advanced.append(
      workerLabel,
      el(
        "p",
        SimjectureI18n.message(
          "ui.task-definitions-and-deadlines-stay-fixed-hardware-and-runner-settin",
        ),
        "field-help",
      ),
    );
    form.append(advanced);
    form.append(
      el(
        "p",
        SimjectureI18n.message(
          "ui.uses-your-configured-subscription-or-api-credits-api-cost-estimates-",
        ),
        "field-help",
      ),
    );
    const error = el("p", "", "form-error");
    error.setAttribute("role", "alert");
    form.append(error);
    const controls = el("div", undefined, "study-controls");
    const cancel = el("button", SimjectureI18n.message("ui.cancel"), "secondary");
    const submit = el("button", SimjectureI18n.message("ui.start-timed-trials"));
    cancel.type = "button";
    cancel.onclick = () => dialog.close();
    submit.type = "submit";
    controls.append(cancel, submit);
    form.append(controls);

    let request = 0;
    let lastDefault = "";
    const refreshModels = async () => {
      const current = ++request;
      effort.disabled = backend.value === "agy";
      if (effort.disabled) effort.value = "";
      try {
        const catalogue = await actions.api<{ default?: string; models?: Array<{ id: string }> }>(
          "models",
          { backend: backend.value },
        );
        if (current !== request) return;
        suggestions.replaceChildren();
        for (const entry of catalogue.models || []) {
          const option = el("option");
          option.value = entry.id;
          suggestions.append(option);
        }
        const nextDefault = catalogue.default || "";
        if (!model.value || model.value === lastDefault) {
          model.value = nextDefault;
        }
        lastDefault = nextDefault;
      } catch (e) {
        if (current === request) {
          SimjectureI18n.content(error, e instanceof Error ? e.message : String(e));
        }
      }
    };
    backend.onchange = () => void refreshModels();
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (submit.disabled) return;
      submit.disabled = true;
      SimjectureI18n.content(error, "");
      try {
        const result = await actions.api<{ message?: string }>("start-benchmark-campaign", {
          backend: backend.value,
          model: model.value.trim(),
          reasoning_effort: effort.value,
          repeats: Number(repeats.value),
          workers: Number(workers.value),
          tasks: checks.filter(([check]) => check.checked).map(([, id]) => id),
        });
        dialog.close();
        await actions.refresh();
        actions.toast(
          SimjectureI18n.live(() =>
            SimjectureI18n.known("ui.timed-trials-started", result.message || ""),
          ),
        );
      } catch (e) {
        SimjectureI18n.content(error, e instanceof Error ? e.message : String(e));
        submit.disabled = false;
      }
    };
    dialog.append(form);
    document.body.append(dialog);
    dialog.addEventListener("close", () => dialog.remove());
    dialog.showModal();
    void refreshModels();
    model.focus();
  }

  function renderCampaigns(campaignsList: BenchmarkCampaign[]): void {
    const campaigns = $("benchmark-campaigns");
    if (!campaigns) return;
    const sig = JSON.stringify(campaignsList);
    if (sig === lastCampaignsSig) return;
    lastCampaignsSig = sig;
    campaigns.replaceChildren();
    for (const run of campaignsList) {
      const card = el("article", undefined, "benchmark-campaign");
      card.append(
        el("strong", run.name),
        el(
          "span",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.finished-passed", {
              p0: run.finished,
              p1: run.total,
              p2: run.passed,
              p3: run.active
                ? SimjectureI18n.t("ui.running")
                : run.stopped_reason || SimjectureI18n.t("ui.finished-3"),
            }),
          ),
        ),
      );
      const progress = el("progress");
      progress.max = run.total || 1;
      progress.value = run.finished;
      SimjectureI18n.attribute(progress, "aria-label", () =>
        SimjectureI18n.t("ui.progress", { p0: run.name }),
      );
      card.append(progress);
      if (run.running?.length) {
        card.append(
          el(
            "p",
            SimjectureI18n.live(() => SimjectureI18n.t("ui.working", { p0: run.running.join(", ") })),
            "field-help",
          ),
        );
      }
      if (run.blocked?.length) {
        card.append(
          el(
            "p",
            SimjectureI18n.live(() =>
              SimjectureI18n.t("ui.unavailable-or-quota-limited", {
                p0: [...new Set(run.blocked)].join(", "),
              }),
            ),
            "field-help",
          ),
        );
      }
      if (run.runner_errors) {
        card.append(
          el(
            "p",
            SimjectureI18n.live(() =>
              SimjectureI18n.t("ui.runner-errors-need-attention", { p0: run.runner_errors || 0 }),
            ),
            "form-error",
          ),
        );
      }
      campaigns.append(card);
    }
  }

  function renderPricing(data: LocalLeaderboard): void {
    const priceDate = $("benchmark-price-date");
    if (priceDate) {
      SimjectureI18n.content(
        priceDate,
        data.pricing?.checked_date ? `\u00b7 ${data.pricing.checked_date}` : "",
      );
    }
    const priceNote = $("benchmark-price-note");
    if (priceNote) {
      SimjectureI18n.bindText(priceNote, () =>
        SimjectureI18n.t("ui.usd-per-million-tokens", {
          p0: SimjectureI18n.known("ui.benchmark-pricing-note", data.cost_note || ""),
        }),
      );
    }
    const prices = Object.entries(data.pricing?.per_million_tokens || {}).map(([model, rate]) => {
      const label = SimjectureI18n.message("ui.official-source");
      const safeUrl = safeExternalHttpUrl(rate.source);
      let sourceEl: HTMLElement;
      if (safeUrl) {
        const link = el("a", label);
        link.href = safeUrl;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        sourceEl = link;
      } else {
        sourceEl = el("span", label);
      }
      if (rate.basis) SimjectureI18n.attribute(sourceEl, "title", () => rate.basis || "");
      return [model, money(rate.input), money(rate.cached), money(rate.output), sourceEl];
    });
    const priceTable = $("benchmark-price-table");
    if (priceTable) {
      priceTable.replaceChildren(
        makeTable(
          [
            SimjectureI18n.message("ui.model"),
            SimjectureI18n.message("ui.input"),
            SimjectureI18n.message("ui.cached-input"),
            SimjectureI18n.message("ui.output"),
            SimjectureI18n.message("ui.reference"),
          ],
          prices,
        ),
      );
    }
  }

  function render(pack: BenchmarkPack, actions: BenchmarkActions): void {
    const downloadGrades = $("benchmark-download-grades");
    if (downloadGrades) {
      downloadGrades.onclick = () => {
        downloadJson({ reports: pack.grade_reports || [] }, "simjecture-benchmark-grades.json");
      };
    }
    const runBtn = $<HTMLButtonElement>("benchmark-run");
    if (runBtn) {
      runBtn.disabled = actions.readonly;
      SimjectureI18n.attribute(runBtn, "title", () =>
        actions.hosted
          ? SimjectureI18n.t("ui.run-your-own-benchmarks-in-a-self-hosted-simjecture-workspace")
          : "",
      );
      runBtn.onclick = () => runDialog(pack, actions);
    }

    renderCampaigns(pack.campaigns || []);

    const data = pack.local_leaderboard || pack.leaderboard;
    renderPricing(data);

    const files = $<HTMLInputElement>("benchmark-import-files");
    const importBtn = $<HTMLButtonElement>("benchmark-import");
    if (importBtn) {
      importBtn.disabled = actions.readonly;
      SimjectureI18n.attribute(importBtn, "title", () =>
        actions.hosted
          ? SimjectureI18n.t("ui.import-custom-results-in-a-self-hosted-simjecture-workspace")
          : "",
      );
      importBtn.onclick = () => files?.click();
    }
    const workHelp = $("benchmark-your-work")?.querySelector<HTMLElement>(".field-help");
    if (workHelp) {
      SimjectureI18n.bindText(workHelp, () =>
        actions.hosted
          ? SimjectureI18n.t("ui.browse-and-download-the-official-results-here-testing-models-and-imp")
          : SimjectureI18n.t("workspace.benchmarkCommunityHelp"),
      );
    }
    if (files) {
      files.onchange = async () => {
        try {
          const selectedFiles = Array.from(files.files || []);
          if (!selectedFiles.length) return;
          if (selectedFiles.length > 100 || selectedFiles.some((f) => f.size > 4000000)) {
            throw new Error(SimjectureI18n.t("ui.choose-at-most-100-grade-files-up-to-4-mb-each"));
          }
          if (importBtn) importBtn.disabled = true;
          const parsed = await Promise.all(selectedFiles.map(async (f) => JSON.parse(await f.text())));
          const reports = parsed.flatMap((value: unknown) => {
            if (Array.isArray(value)) return value;
            if (value && typeof value === "object" && Array.isArray((value as { reports?: unknown }).reports)) {
              return (value as { reports: unknown[] }).reports;
            }
            return value ? [value] : [];
          });
          if (reports.length > 1000) {
            throw new Error(SimjectureI18n.t("ui.import-at-most-1000-grades-at-a-time"));
          }
          const knownLocal = new Set(
            (pack.grade_reports || [])
              .filter((r) => r.trial?.comparison?.protocol === "controlled")
              .map((r) => r.trial?.trial_id),
          );
          for (const report of reports as Array<{
            trial?: { trial_id?: string; comparison?: { protocol?: string } };
          }>) {
            if (
              report?.trial?.comparison?.protocol === "controlled" &&
              !knownLocal.has(report.trial.trial_id)
            ) {
              report.trial.comparison.protocol = "community-controlled";
            }
          }
          const result = await actions.api<{ imported?: number }>("import-benchmark-reports", {
            reports,
          });
          await actions.refresh();
          actions.toast(
            SimjectureI18n.live(() =>
              SimjectureI18n.t("ui.grades-imported-repeated-imports-do-not-add-trials", {
                p0: result.imported || 0,
              }),
            ),
          );
        } catch (error) {
          actions.toast(error instanceof Error ? error.message : String(error), true);
        } finally {
          files.value = "";
          if (importBtn) importBtn.disabled = actions.readonly;
        }
      };
    }

    if (!resultsSource) resultsSource = pack.official ? "official" : "local";
    if (!pack.official) resultsSource = "local";
    const source = $<HTMLSelectElement>("benchmark-source");
    if (source) {
      source.value = resultsSource;
      const optOfficial = source.querySelector<HTMLOptionElement>('option[value="official"]');
      const optLocal = source.querySelector<HTMLOptionElement>('option[value="local"]');
      if (optOfficial) optOfficial.disabled = !pack.official;
      if (optLocal) optLocal.disabled = Boolean(actions.hosted && pack.official);
      source.onchange = () => {
        resultsSource = source.value;
        render(pack, actions);
      };
    }

    const official = resultsSource === "official" && Boolean(pack.official);
    const setHidden = (id: string, hidden: boolean) => {
      const node = $(id);
      if (node) node.hidden = hidden;
    };
    setHidden("benchmark-task-tabs", !official);
    setHidden("benchmark-official-controls", !official);
    setHidden("benchmark-ranked-charts", !official);
    setHidden("benchmark-bar-note", !official);
    setHidden("benchmark-local-group", official);
    setHidden("benchmark-cohort-note", official);

    const publishedNote = $("benchmark-published-note");
    const overview = $("benchmark-overview");
    const exportBtn = $("benchmark-export");

    if (official && pack.official) {
      const publication = pack.official;
      if (publishedNote) {
        SimjectureI18n.bindText(
          publishedNote,
          () =>
            SimjectureI18n.t("ui.official-simjecture-measurements") +
            publication.date +
            SimjectureI18n.t("ui.maintained-result-edition-pack") +
            publication.pack_version,
        );
      }
      if (overview) {
        overview.replaceChildren();
        const stats: Array<[number, unknown]> = [
          [
            new Set(
              publication.tasks.flatMap((t) => t.rows.filter((r) => r.trials > 0).map((r) => r.id)),
            ).size,
            SimjectureI18n.live(() => SimjectureI18n.t("ui.configurations-tested")),
          ],
          [
            publication.tasks.reduce((n, t) => n + t.rows.reduce((m, r) => m + r.trials, 0), 0),
            SimjectureI18n.live(() => SimjectureI18n.t("ui.graded-attempts")),
          ],
          [
            publication.tasks.length,
            SimjectureI18n.live(() => SimjectureI18n.t("ui.scientific-coding-tasks")),
          ],
          [
            publication.tasks.reduce((n, t) => n + t.rows.reduce((m, r) => m + r.passes, 0), 0),
            SimjectureI18n.live(() => SimjectureI18n.t("ui.completed-attempts")),
          ],
        ];
        for (const [count, label] of stats) {
          const card = el("div", undefined, "benchmark-stat");
          card.append(el("strong", String(count)), el("span", label));
          overview.append(card);
        }
      }
      if (exportBtn) {
        exportBtn.onclick = () => {
          downloadJson(publication, `simjecture-official-results-${publication.date}.json`);
        };
      }
      officialBoard(publication);
      return;
    }

    if (publishedNote) {
      SimjectureI18n.bindText(publishedNote, () =>
        SimjectureI18n.t("ui.simjecture-owned-grades-shipped-community-grades-local-runs-appear-a", {
          p0: pack.published_trials || 0,
          p1: pack.community_trials || 0,
        }),
      );
    }
    const allRows = (data.cohorts || []).flatMap((c) => c.rows);
    if (overview) {
      overview.replaceChildren();
      const values: Array<[number, unknown]> = [
        [allRows.reduce((n, r) => n + r.trials, 0), SimjectureI18n.live(() => SimjectureI18n.t("ui.graded-trials"))],
        [(data.cohorts || []).length, SimjectureI18n.live(() => SimjectureI18n.t("ui.comparison-groups"))],
        [allRows.filter((r) => !r.provisional).length, SimjectureI18n.live(() => SimjectureI18n.t("ui.repeated-configurations"))],
        [allRows.reduce((n, r) => n + r.passes, 0), SimjectureI18n.live(() => SimjectureI18n.t("ui.completed-trials"))],
      ];
      for (const [count, label] of values) {
        const card = el("div", undefined, "benchmark-stat");
        card.append(el("strong", String(count)), el("span", label));
        overview.append(card);
      }
    }
    const picker = $<HTMLSelectElement>("benchmark-cohort");
    if (picker) {
      picker.replaceChildren();
      const ordered = [...(data.cohorts || [])].sort(
        (a, b) =>
          b.scope.pack_version.localeCompare(a.scope.pack_version, undefined, { numeric: true }) ||
          b.rows.reduce((n, r) => n + r.trials, 0) - a.rows.reduce((n, r) => n + r.trials, 0),
      );
      ordered.forEach((c, i) => {
        const option = el(
          "option",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.pack-s", {
              p0:
                c.scope.protocol === "community-controlled"
                  ? SimjectureI18n.t("ui.community")
                  : SimjectureI18n.t("ui.local"),
              p1: c.scope.task,
              p2: c.scope.pack_version,
              p3: c.scope.budget_seconds,
              p4: c.id.slice(0, 6),
            }),
          ),
        );
        option.value = c.id;
        picker.append(option);
        if (!selected && i === 0) selected = c.id;
      });
      if (!data.cohorts?.length) {
        picker.append(el("option", SimjectureI18n.message("ui.no-controlled-trials-yet")));
      }
      if (!(data.cohorts || []).some((c) => c.id === selected)) {
        selected = data.cohorts?.[0]?.id || "";
      }
      picker.value = selected;
      picker.disabled = !data.cohorts?.length;
      picker.onchange = () => {
        selected = picker.value;
        localBoard((data.cohorts || []).find((c) => c.id === selected));
      };
    }
    localBoard((data.cohorts || []).find((c) => c.id === selected));
    if (exportBtn) {
      exportBtn.onclick = () => downloadJson(data, "simjecture-leaderboard.json");
    }
    $("benchmark-series-legend")?.replaceChildren();
    const taskBrief = $("benchmark-task-brief");
    if (taskBrief) {
      taskBrief.replaceChildren(
        el(
          "p",
          SimjectureI18n.message(
            "ui.current-pack-community-and-locally-declared-trials-each-comparison-p",
          ),
        ),
      );
    }
    const rankingNote = $("benchmark-ranking-note");
    if (rankingNote) {
      SimjectureI18n.bindText(rankingNote, () =>
        SimjectureI18n.t("ui.these-submissions-are-separate-from-the-official-publication-importe"),
      );
    }
    const chartNote = $("benchmark-chart-note");
    if (chartNote) {
      SimjectureI18n.bindText(chartNote, () =>
        SimjectureI18n.t("ui.community-and-local-measurements-use-their-declared-comparison-proto"),
      );
    }
  }

  return { render };
}
