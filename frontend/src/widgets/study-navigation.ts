import type { WorkspaceProject } from "../../types/api-workspace.d.ts";
import type {
  StudyNavigationApi,
  StudyNavigationRenderOptions,
  StudyNavigationWorkspaceOptions,
} from "../../types/window-bridge.d.ts";

// URL-backed context shared by the conversation and detailed study views.
// A campaign's owning conversation comes from the server, never a return URL.
export function createStudyNavigation(): StudyNavigationApi {
  function workspace(
    project: string,
    campaign?: string | null,
    view = "autonomous",
    options: StudyNavigationWorkspaceOptions = {},
  ): string {
    const { space, ...rest } = options;
    const selectedSpace =
      space !== undefined
        ? space
        : new URLSearchParams(globalThis.location?.search || "").get("workspace");
    const query =
      selectedSpace && selectedSpace !== "personal"
        ? `?${new URLSearchParams({ workspace: selectedSpace })}`
        : "";
    const params = new URLSearchParams();
    params.set("project", project);
    params.set("view", view);
    if (campaign) params.set("study", campaign);
    for (const [key, value] of Object.entries(rest)) {
      if (value !== undefined && value !== null) {
        params.set(key, String(value));
      }
    }
    return `/workspace${query}#${params}`;
  }

  function evidence(campaign: string): string {
    return `/monitor?${new URLSearchParams({ campaign })}`;
  }

  function selected(
    project: WorkspaceProject | null | undefined,
    requested?: string | null,
  ): string | null {
    const studies = project?.studies || [];
    if (requested && studies.some((study) => study.campaign === requested)) return requested;
    if (requested && project?.continuation_draft?.campaign === requested) return requested;
    return studies.at(-1)?.campaign || project?.continuation_draft?.campaign || null;
  }

  function render(container: HTMLElement, options: StudyNavigationRenderOptions): void {
    const { project, campaign, page, title = "", space } = options;
    container.replaceChildren();
    const list = document.createElement("ul");
    const items: Array<[unknown, string | null, string]> = [
      [
        SimjectureI18n.live(() =>
          project ? SimjectureI18n.t("ui.conversation") : SimjectureI18n.t("ui.workspace"),
        ),
        project ? workspace(project, campaign, "interactive", { space }) : "/workspace",
        "conversation",
      ],
      [
        SimjectureI18n.live(() =>
          project ? SimjectureI18n.t("ui.study") : SimjectureI18n.t("ui.standalone-study"),
        ),
        project ? workspace(project, campaign, "autonomous", { space }) : null,
        "study",
      ],
      [
        SimjectureI18n.message("ui.evidence-review-2"),
        campaign ? evidence(campaign) : null,
        "evidence",
      ],
    ];
    for (const [label, href, step] of items) {
      const item = document.createElement("li");
      const isLink = Boolean(href && step !== page);
      const link = document.createElement(isLink ? "a" : "span");
      SimjectureI18n.content(link, label);
      if (isLink && href) (link as HTMLAnchorElement).href = href;
      if (step === page) link.setAttribute("aria-current", "page");
      else if (!href) link.setAttribute("aria-disabled", "true");
      if (step === "study" && title) SimjectureI18n.attribute(link, "title", () => title);
      if (step === "evidence" && !campaign) {
        SimjectureI18n.attribute(link, "title", () =>
          SimjectureI18n.t("ui.available-after-a-study-is-started"),
        );
      }
      item.append(link);
      list.append(item);
    }
    container.append(list);
  }

  return { workspace, evidence, selected, render };
}
