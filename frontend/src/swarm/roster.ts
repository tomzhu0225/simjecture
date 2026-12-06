import { el } from "../shared/dom.ts";
import { icon } from "../shared/icons.ts";
import { ALL_SWARM_ROLES, swarmFilterBucket } from "../shared/swarm-model.ts";
import { SWARM_RETRYABLE_STATUSES } from "./presets.ts";
import type {
  SwarmContext,
  SwarmMemberRecord,
  SwarmProjectRecord,
  SwarmRecord,
} from "./presets.ts";

export interface RosterDeps {
  getCtx: () => SwarmContext | null;
  getWorkerFilter: () => string;
  setWorkerFilter: (next: string) => void;
  collapsedStages: Set<number>;
  getInspectedJob: () => string | null;
  getInspectedLog: () => string;
  onToggleConsole: (projectId: string, member: SwarmMemberRecord) => Promise<void>;
  onFocusSteer: (memberName: string) => void;
  onAfterControl: (updated: SwarmRecord | null, projectId: string) => Promise<void>;
}

function renderWorkerCard(
  deps: RosterDeps,
  member: SwarmMemberRecord,
  swarm: SwarmRecord,
  project: SwarmProjectRecord,
  compact: boolean,
): HTMLElement {
  const ctx = deps.getCtx();
  const status = String(member.status || "queued");
  const card = el(
    "article",
    undefined,
    `swarm-worker-card${member.live ? " is-running" : ""}${compact ? " is-compact" : ""}`,
  );
  card.dataset.worker = member.name;
  card.dataset.status = status;

  const head = el("div", undefined, "swarm-worker-head");
  const title = el("div", undefined, "swarm-worker-title");
  const dot = el("span", undefined, `run-dot ${status}`);
  const knownRole = (ALL_SWARM_ROLES as readonly string[]).includes(member.role);
  const roleClass = knownRole ? `role-${member.role}` : "";
  const roleLabel = knownRole
    ? SimjectureI18n.message(`workspace.swarm.role.${member.role}`)
    : member.role || "";
  title.append(dot, el("strong", member.name), el("span", roleLabel, `swarm-role-badge ${roleClass}`));
  const stateLabel = el(
    "span",
    SimjectureI18n.live(() => SimjectureI18n.label(status, status.replaceAll("_", " "))),
    `run-state ${status}`,
  );
  head.append(title, stateLabel);
  card.append(head);

  if (member.depends_on?.length) {
    card.append(
      el(
        "p",
        SimjectureI18n.message("workspace.swarm.dependsOn", { deps: member.depends_on.join(", ") }),
        "swarm-worker-deps",
      ),
    );
  }
  if (member.handoff?.summary) {
    const sum = el("p", member.handoff.summary, "swarm-worker-summary");
    sum.title = member.handoff.summary;
    card.append(sum);
  } else if (member.error) {
    const errP = el("p", member.error, "swarm-worker-summary error-text");
    errP.title = member.error;
    card.append(errP);
  }

  if (member.deliverables?.length && member.job_id) {
    const box = el("div", undefined, "swarm-deliverables");
    const jobId = member.job_id;
    for (const art of member.deliverables) {
      const chip = el("span", undefined, "swarm-artifact-chip");
      const viewBtn = el("button", art.name, "swarm-artifact-open");
      viewBtn.type = "button";
      SimjectureI18n.attribute(viewBtn, "title", () => SimjectureI18n.t("workspace.files.viewInline"));
      viewBtn.onclick = () => {
        Promise.resolve(
          window.WorkspaceFiles?.open?.(art.name, { source: "simulation", simulation: jobId }),
        ).catch((e: unknown) =>
          ctx?.notify(e instanceof Error ? e.message : String(e), true),
        );
      };
      chip.append(viewBtn);
      if (ctx && !ctx.readonly() && !ctx.hosted) {
        const impBtn = el("button", SimjectureI18n.message("workspace.swarm.importArtifact"));
        impBtn.type = "button";
        impBtn.onclick = () => {
          void ctx.action(impBtn, async () => {
            const res = await ctx.api<{ swarm?: SwarmRecord }>("swarm-import", {
              project: project.id,
              swarm: swarm.id,
              worker: member.job_id || member.name,
              files: [art.name],
              overwrite: true,
            });
            await ctx.refreshProject(project.id);
            if (res?.swarm) await deps.onAfterControl(res.swarm, project.id);
            ctx.notify(SimjectureI18n.message("workspace.swarm.importedNotice", { file: art.name }));
            await window.WorkspaceFiles?.open?.(art.name, { source: "files" });
          });
        };
        chip.append(impBtn);
      }
      box.append(chip);
    }
    card.append(box);
  }

  const actions = el("div", undefined, "swarm-worker-actions");
  if (member.job_id) {
    const showing = deps.getInspectedJob() === member.job_id;
    const inspectBtn = el(
      "button",
      SimjectureI18n.message(showing ? "workspace.swarm.hideConsole" : "workspace.swarm.inspectWorker"),
    );
    inspectBtn.type = "button";
    inspectBtn.onclick = () => {
      void deps.onToggleConsole(project.id, member);
    };
    actions.append(inspectBtn);
  }
  if (!swarm.legacy && ctx && !ctx.readonly() && !ctx.hosted) {
    if (member.live) {
      const steerBtn = el("button", SimjectureI18n.message("workspace.swarm.steerWorker"));
      steerBtn.type = "button";
      steerBtn.onclick = () => deps.onFocusSteer(member.name);
      const stopBtn = el("button", SimjectureI18n.message("ui.stop"));
      stopBtn.type = "button";
      stopBtn.onclick = () => {
        void ctx.action(stopBtn, async () => {
          const updated = await ctx.api<SwarmRecord>("swarm-control", {
            project: project.id,
            swarm: swarm.id,
            action: "stop_worker",
            worker_id: member.job_id || member.name,
          });
          await deps.onAfterControl(updated, project.id);
        });
      };
      actions.append(steerBtn, stopBtn);
    } else if (SWARM_RETRYABLE_STATUSES.has(status)) {
      const retryBtn = el("button", SimjectureI18n.message("workspace.swarm.retryWorker"));
      retryBtn.type = "button";
      retryBtn.onclick = () => {
        void ctx.action(retryBtn, async () => {
          const updated = await ctx.api<SwarmRecord>("swarm-control", {
            project: project.id,
            swarm: swarm.id,
            action: "retry_worker",
            worker_id: member.name,
          });
          await deps.onAfterControl(updated, project.id);
        });
      };
      actions.append(retryBtn);
    }
  }
  if (actions.children.length) card.append(actions);

  if (member.job_id && deps.getInspectedJob() === member.job_id) {
    const consoleBox = el("pre", undefined, "swarm-worker-console");
    const liveLog =
      typeof member.output === "string" && member.output.trim()
        ? member.output.trim()
        : deps.getInspectedLog();
    if (liveLog) {
      consoleBox.textContent = liveLog;
    } else {
      SimjectureI18n.text(consoleBox, "workspace.swarm.noConsoleYet");
    }
    card.append(consoleBox);
  }
  return card;
}

export function renderSwarmRoster(
  deps: RosterDeps,
  container: HTMLElement,
  swarm: SwarmRecord,
  project: SwarmProjectRecord,
): void {
  const prevScroller = container.querySelector<HTMLElement>(".swarm-roster-scroll");
  const prevScrollTop = prevScroller?.scrollTop || 0;
  container.replaceChildren();

  const members = swarm.members || [];
  const dense = members.length > 8;
  let visibleMembers = members;
  if (dense) {
    const bucketCounts: Record<string, number> = {
      all: members.length,
      active: 0,
      done: 0,
      failed: 0,
    };
    for (const m of members) {
      bucketCounts[swarmFilterBucket(m as unknown as { status?: string; live?: boolean })] += 1;
    }
    const filterBar = el("div", undefined, "swarm-filter-bar");
    filterBar.setAttribute("role", "group");
    SimjectureI18n.attribute(filterBar, "aria-label", () =>
      SimjectureI18n.t("workspace.swarm.filterGroup"),
    );
    for (const [id, key] of [
      ["all", "workspace.swarm.filterAll"],
      ["active", "workspace.swarm.filterActive"],
      ["done", "workspace.swarm.filterDone"],
      ["failed", "workspace.swarm.filterFailed"],
    ] as const) {
      const pill = el(
        "button",
        SimjectureI18n.message(key, { count: bucketCounts[id] }),
        "swarm-filter-pill",
      );
      pill.type = "button";
      pill.dataset.swarmFilter = id;
      pill.setAttribute("aria-pressed", String(deps.getWorkerFilter() === id));
      pill.onclick = () => deps.setWorkerFilter(id);
      filterBar.append(pill);
    }
    container.append(filterBar);
    if (deps.getWorkerFilter() !== "all") {
      visibleMembers = members.filter(
        (m) =>
          swarmFilterBucket(m as unknown as { status?: string; live?: boolean }) ===
          deps.getWorkerFilter(),
      );
    }
  }

  const stages = new Map<number, SwarmMemberRecord[]>();
  for (const member of visibleMembers) {
    const stage = Number(member.stage || 0);
    let bucket = stages.get(stage);
    if (!bucket) {
      bucket = [];
      stages.set(stage, bucket);
    }
    bucket.push(member);
  }
  const sortedStages = [...stages.entries()].sort((a, b) => a[0] - b[0]);

  if (!dense) {
    for (const [stageIndex, stageMembers] of sortedStages) {
      const group = el("div", undefined, "swarm-stage-group");
      if (stages.size > 1) {
        group.append(
          el(
            "p",
            SimjectureI18n.message("workspace.swarm.stageLabel", { stage: stageIndex + 1 }),
            "swarm-stage-label",
          ),
        );
      }
      for (const member of stageMembers) {
        group.append(renderWorkerCard(deps, member, swarm, project, false));
      }
      container.append(group);
    }
    return;
  }

  const scroller = el("div", undefined, "swarm-roster-scroll is-dense");
  for (const [stageIndex, stageMembers] of sortedStages) {
    const group = el("details", undefined, "swarm-stage-group swarm-stage-collapsible");
    group.dataset.stage = String(stageIndex);
    group.open = !deps.collapsedStages.has(stageIndex);
    const count = stageMembers.length;
    const summary = el("summary", undefined, "swarm-stage-summary");
    summary.append(
      icon("chevron-right", { size: 12 }),
      el(
        "span",
        SimjectureI18n.message(
          count === 1 ? "workspace.swarm.stageSummaryOne" : "workspace.swarm.stageSummary",
          { stage: stageIndex + 1, count },
        ),
      ),
    );
    group.append(summary);
    group.addEventListener("toggle", () => {
      if (group.open) deps.collapsedStages.delete(stageIndex);
      else deps.collapsedStages.add(stageIndex);
    });
    const cards = el("div", undefined, "swarm-stage-cards");
    for (const member of stageMembers) {
      cards.append(renderWorkerCard(deps, member, swarm, project, true));
    }
    group.append(cards);
    scroller.append(group);
  }
  if (!sortedStages.length) {
    scroller.append(
      el("p", SimjectureI18n.message("workspace.swarm.progressPill", { done: 0, total: 0 }), "field-help"),
    );
  }
  container.append(scroller);
  if (prevScrollTop) scroller.scrollTop = prevScrollTop;
}
