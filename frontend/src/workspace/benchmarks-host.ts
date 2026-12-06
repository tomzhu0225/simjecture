import {
  $,
  action,
  api,
  el,
  h,
  isHosted,
  toast,
  workspaceHooks,
  ws,
} from "./state.ts";

interface BenchmarkTask {
  id: string;
  title: string;
  seconds: number;
  fields?: boolean;
}

interface BenchmarkProject {
  id: string;
  name: string;
  grade?: { passed?: boolean } | null;
}

interface BenchmarkPack {
  version: string;
  tasks: BenchmarkTask[];
  projects: BenchmarkProject[];
  [key: string]: unknown;
}

let benchmarkRevision = "";

export async function refreshBenchmarks(signal?: AbortSignal): Promise<void> {
  const pack = await api<BenchmarkPack>("benchmarks", undefined, { signal });
  const currentState = ws();
  const hostedMode = isHosted();
  const revision = JSON.stringify([pack, currentState.readonly, hostedMode]);
  if (revision === benchmarkRevision) return;
  benchmarkRevision = revision;

  const benchApi = (window as unknown as {
    WorkspaceBenchmarks?: {
      render: (pack: BenchmarkPack, opts: Record<string, unknown>) => void;
    };
  }).WorkspaceBenchmarks;
  benchApi?.render(pack, {
    api,
    refresh: () => refreshBenchmarks(),
    toast,
    readonly: currentState.readonly || hostedMode,
    hosted: hostedMode,
  });

  const versionEl = $("benchmark-version");
  if (versionEl) {
    SimjectureI18n.bindText(versionEl, () =>
      SimjectureI18n.t("ui.task-pack-finite-diagnostic-coding-contracts", { p0: pack.version }),
    );
  }

  const tasksContainer = $("benchmark-tasks");
  if (tasksContainer) {
    tasksContainer.replaceChildren();
    for (const task of pack.tasks) {
      const card = el("article", undefined, "tool-card");
      const button = el("button", SimjectureI18n.message("ui.prepare-conversation"));
      button.type = "button";
      const minutes = Number((task.seconds / 60).toFixed(1));
      card.append(
        el(
          "h2",
          SimjectureI18n.live(() =>
            SimjectureI18n.known(`ui.benchmark-task.${task.id}.title`, task.title),
          ),
        ),
        el(
          "p",
          SimjectureI18n.live(() =>
            SimjectureI18n.t("ui.minute-suggested-budget", {
              p0: minutes,
              p1: task.fields
                ? SimjectureI18n.t("ui.hdf5-fields-and-csv-diagnostics")
                : SimjectureI18n.t("ui.csv-diagnostics-note"),
            }),
          ),
        ),
      );
      button.disabled = currentState.readonly || hostedMode;
      if (hostedMode) {
        SimjectureI18n.attribute(button, "title", () =>
          SimjectureI18n.t("ui.run-your-own-benchmarks-in-a-self-hosted-simjecture-workspace"),
        );
      }
      button.onclick = () =>
        action(button, async () => {
          const project = await api<{ id: string }>("prepare-benchmark", { task: task.id });
          await h.reloadProjects();
          if (!(await h.openProject(project.id))) return;
          h.mode("interactive");
          const chatInput = $<HTMLTextAreaElement>("chat-input");
          if (chatInput) {
            // i18n-technical-start: benchmark agent task prompt
            chatInput.value =
              "Complete the benchmark in ./benchmark. Read benchmark/TASK.md, keep the input files unchanged, and deliver the requested outputs in benchmark/. Do not inspect external grading or verifier implementations.";
            // i18n-technical-end
            globalThis.WorkspaceComposer?.update("chat-input");
            chatInput.focus();
          }
          toast(SimjectureI18n.message("ui.task-prepared-choose-your-agent-and-send-the-request"));
        });
      card.append(button);
      tasksContainer.append(card);
    }
  }

  const projectsContainer = $("benchmark-projects");
  if (projectsContainer) {
    if (!pack.projects.length) {
      projectsContainer.replaceChildren(el("p", SimjectureI18n.message("ui.prepare-a-task-to-begin")));
      return;
    }
    const existingCards = new Map<string, HTMLElement>();
    for (const child of Array.from(projectsContainer.children) as HTMLElement[]) {
      if (child.dataset.benchmarkProject) {
        existingCards.set(child.dataset.benchmarkProject, child);
      }
    }
    const desiredCards: HTMLElement[] = [];
    for (const project of pack.projects) {
      const grading = currentState.gradingProjects.has(project.id);
      const cardSig = JSON.stringify([
        project.id,
        project.name,
        project.grade?.passed ?? null,
        currentState.readonly,
        hostedMode,
      ]);
      const existing = existingCards.get(project.id);
      if (existing && (grading || existing.dataset.cardSig === cardSig)) {
        desiredCards.push(existing);
        continue;
      }
      const card = el("article", undefined, "tool-card");
      card.dataset.benchmarkProject = project.id;
      card.dataset.cardSig = cardSig;
      const link = el("a", project.name);
      link.href = h.projectLink(project.id);
      card.append(
        link,
        el(
          "p",
          SimjectureI18n.live(() =>
            project.grade?.passed === true
              ? SimjectureI18n.t("ui.passed-the-finite-numerical-contract")
              : project.grade?.passed === false
                ? SimjectureI18n.t("ui.incomplete-or-failed-numerical-contract")
                : SimjectureI18n.t("ui.not-graded"),
          ),
        ),
      );
      const button = el("button", SimjectureI18n.message("ui.grade-delivered-results"));
      button.type = "button";
      button.disabled = currentState.readonly || hostedMode || grading;
      button.onclick = () =>
        action(
          button,
          async () => {
            currentState.gradingProjects.add(project.id);
            SimjectureI18n.bindText(button, () => SimjectureI18n.t("ui.grading"));
            try {
              const report = await api("grade-benchmark", { project: project.id });
              const reportEl = $("benchmark-report");
              if (reportEl) {
                SimjectureI18n.content(reportEl, JSON.stringify(report, null, 2));
                reportEl.hidden = false;
                const details = reportEl.closest<HTMLDetailsElement>("details");
                if (details) details.open = true;
              }
              benchmarkRevision = "";
              await refreshBenchmarks();
            } finally {
              currentState.gradingProjects.delete(project.id);
              SimjectureI18n.bindText(button, () =>
                SimjectureI18n.t("ui.grade-delivered-results"),
              );
            }
          },
          () => ws().readonly || isHosted(),
        );
      card.append(button);
      desiredCards.push(card);
    }
    let cursor = projectsContainer.firstChild;
    for (const node of desiredCards) {
      if (node !== cursor) projectsContainer.insertBefore(node, cursor);
      cursor = node.nextSibling;
    }
    while (cursor) {
      const next = cursor.nextSibling;
      cursor.remove();
      cursor = next;
    }
  }
}

export function initBenchmarksHostUi(): void {
  workspaceHooks.refreshBenchmarks = refreshBenchmarks;
}
