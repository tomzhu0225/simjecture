import type { WaTabGroupElement } from "../../types/webawesome.d.ts";
import { icon } from "../shared/icons.ts";
import {
  $,
  action,
  api,
  el,
  h,
  toast,
  ws,
  type ProjectDetail,
  type ShowcaseItem,
  type ShowcaseQuickJump,
} from "./state.ts";

// i18n-technical-start: localized showcase metadata accessors and jump actions
function isChineseLocale(): boolean {
  try {
    return String(SimjectureI18n.getLanguage?.() || "en").toLowerCase().startsWith("zh");
  } catch {
    return false;
  }
}

function localizedText(enValue: string | undefined, zhValue: string | undefined): string {
  if (isChineseLocale() && zhValue) return zhValue;
  return enValue || zhValue || "";
}

function localizedTags(item: ShowcaseItem): string[] {
  if (isChineseLocale() && Array.isArray(item.tags_zh) && item.tags_zh.length) {
    return item.tags_zh;
  }
  return Array.isArray(item.tags) ? item.tags : [];
}

function openInspectorTab(tabName: string): void {
  window.WorkspacePanels?.set?.("right", false);
  const tabs = $<WaTabGroupElement>("inspector-tabs");
  if (!tabs) return;
  tabs.active = tabName;
  tabs.setAttribute("active", tabName);
}

export async function executeShowcaseJump(jump: ShowcaseQuickJump): Promise<void> {
  if (jump.mode === "autonomous") {
    h.mode("autonomous");
    await h.renderStudies().catch(() => {});
  } else if (jump.mode === "interactive") {
    h.mode("interactive");
  }
  if (jump.tab) {
    openInspectorTab(jump.tab);
  }
  if (jump.file) {
    openInspectorTab("files");
    const filesApi = window.WorkspaceFiles as
      | { open?: (path: string, opts?: Record<string, unknown>) => Promise<void> }
      | undefined;
    if (filesApi?.open) {
      await filesApi.open(jump.file, {
        source: "files",
        preferredView: jump.file_view || (jump.file.endsWith(".tex") ? "split" : undefined),
      });
    }
  }
}

export async function cloneShowcaseProject(
  showcaseId: string,
  triggerButton?: HTMLButtonElement | null,
): Promise<void> {
  const run = async () => {
    const cloned = await api<{ id: string; name?: string; copied_files?: number }>(
      "showcase-clone",
      { id: showcaseId },
    );
    await h.reloadProjects();
    if (cloned?.id) {
      await h.openProject(cloned.id);
      h.mode("interactive");
    }
    toast(
      SimjectureI18n.live(() =>
        SimjectureI18n.t("workspace.showcase.clonedToast", {
          count: cloned?.copied_files ?? 0,
        }),
      ),
    );
  };
  if (triggerButton) {
    await action(triggerButton, run, () => Boolean(ws().readonly));
  } else {
    await run();
  }
}

export function renderHomeShowcases(): void {
  const section = $("showcase-section");
  const list = $("showcase-cards");
  if (!section || !list) return;
  const items = ws().showcases || [];
  section.hidden = items.length === 0;
  list.replaceChildren();
  if (!items.length) return;

  for (const item of items) {
    const card = el("article", undefined, "showcase-card");
    const head = el("div", undefined, "showcase-card-head");
    const badge = el("span", SimjectureI18n.message("workspace.showcase.cardBadge"), "showcase-pill");
    const originText = localizedText(item.origin, item.origin_zh);
    head.append(badge);
    if (originText) {
      head.append(el("span", originText, "showcase-origin"));
    }

    const title = el("h2", localizedText(item.name, item.name_zh), "showcase-card-title");
    const subtitle = el("p", localizedText(item.subtitle, item.subtitle_zh), "showcase-card-subtitle");

    const tags = localizedTags(item);
    const tagRow = el("div", undefined, "showcase-tags");
    for (const tag of tags) {
      tagRow.append(el("span", tag, "showcase-tag"));
    }

    const statsRow = el("div", undefined, "showcase-stats");
    for (const st of item.stats || []) {
      const statBox = el("div", undefined, "showcase-stat");
      statBox.append(
        el("strong", st.value),
        el("span", localizedText(st.label, st.label_zh)),
      );
      statsRow.append(statBox);
    }

    const actions = el("div", undefined, "showcase-card-actions");
    const openBtn = el(
      "button",
      SimjectureI18n.message("workspace.showcase.openButton"),
      "primary showcase-open-btn",
    );
    openBtn.type = "button";
    openBtn.onclick = () => {
      void h.openProject(item.id).catch((err) => {
        toast(err instanceof Error ? err.message : String(err), true);
      });
    };
    actions.append(openBtn);

    const previewJumps = (item.quick_jumps || []).slice(0, 3);
    for (const jump of previewJumps) {
      const jumpBtn = el(
        "button",
        localizedText(jump.label, jump.label_zh),
        "secondary showcase-jump-btn",
      );
      jumpBtn.type = "button";
      jumpBtn.onclick = () => {
        void h
          .openProject(item.id)
          .then((ok) => {
            if (ok) return executeShowcaseJump(jump);
            return undefined;
          })
          .catch((err) => {
            toast(err instanceof Error ? err.message : String(err), true);
          });
      };
      actions.append(jumpBtn);
    }

    card.append(head, title, subtitle);
    if (tags.length) card.append(tagRow);
    if ((item.stats || []).length) card.append(statsRow);
    card.append(actions);
    list.append(card);
  }
}

export function renderSidebarShowcases(): void {
  const section = $("showcase-sidebar");
  const list = $("showcase-sidebar-list");
  if (!section || !list) return;
  const items = ws().showcases || [];
  section.hidden = items.length === 0;
  list.replaceChildren();
  if (!items.length) return;
  const activeId = ws().project?.id || null;

  for (const item of items) {
    const btn = el("button", undefined, "project-link showcase-sidebar-link");
    btn.type = "button";
    const title = localizedText(item.name, item.name_zh);
    btn.title = title;
    const active = activeId === item.id;
    btn.classList.toggle("selected", active);
    if (active) btn.setAttribute("aria-current", "page");
    btn.append(
      icon("library", { size: 14, className: "showcase-sidebar-icon" }),
      el("span", title, "showcase-sidebar-title"),
    );
    btn.onclick = () => {
      void h.openProject(item.id).catch((err) => {
        toast(err instanceof Error ? err.message : String(err), true);
      });
    };
    list.append(btn);
  }
}

export function renderShowcaseBanner(project: ProjectDetail | null): void {
  const banner = $("showcase-banner");
  const chatForm = $("chat-form");
  const footer = $("showcase-chat-footer");
  const showcase = project?.showcase || null;
  if (!banner) return;

  if (!showcase) {
    banner.hidden = true;
    banner.replaceChildren();
    if (chatForm) chatForm.hidden = false;
    if (footer) {
      footer.hidden = true;
      footer.replaceChildren();
    }
    return;
  }

  banner.hidden = false;
  banner.replaceChildren();

  const top = el("div", undefined, "showcase-banner-top");
  const info = el("div", undefined, "showcase-banner-info");
  const badge = el("span", SimjectureI18n.message("workspace.showcase.readonlyBadge"), "showcase-pill");
  const desc = el(
    "span",
    localizedText(showcase.origin, showcase.origin_zh) ||
      SimjectureI18n.t("workspace.showcase.bannerHelp"),
    "showcase-banner-desc",
  );
  info.append(badge, desc);

  const cloneBtn = el(
    "button",
    SimjectureI18n.message("workspace.showcase.cloneButton"),
    "primary showcase-clone-btn",
  );
  cloneBtn.type = "button";
  cloneBtn.disabled = Boolean(ws().readonly);
  cloneBtn.onclick = () => {
    void cloneShowcaseProject(showcase.id, cloneBtn);
  };

  top.append(info, cloneBtn);
  banner.append(top);

  const jumps = showcase.quick_jumps || [];
  if (jumps.length) {
    const jumpBar = el("div", undefined, "showcase-jumps");
    jumpBar.setAttribute("role", "group");
    jumpBar.setAttribute("aria-label", SimjectureI18n.t("workspace.showcase.quickJumpsLabel"));
    jumpBar.append(
      el("span", SimjectureI18n.message("workspace.showcase.quickJumpsLabel"), "showcase-jumps-label"),
    );
    for (const jump of jumps) {
      const btn = el(
        "button",
        localizedText(jump.label, jump.label_zh),
        "secondary showcase-jump-chip",
      );
      btn.type = "button";
      btn.onclick = () => {
        void executeShowcaseJump(jump).catch((err) => {
          toast(err instanceof Error ? err.message : String(err), true);
        });
      };
      jumpBar.append(btn);
    }
    banner.append(jumpBar);
  }

  if (chatForm) chatForm.hidden = true;
  if (footer) {
    footer.hidden = false;
    footer.replaceChildren();
    const note = el("span", SimjectureI18n.message("workspace.showcase.chatFooterHelp"));
    const footerClone = el(
      "button",
      SimjectureI18n.message("workspace.showcase.cloneButton"),
      "secondary showcase-clone-btn",
    );
    footerClone.type = "button";
    footerClone.disabled = Boolean(ws().readonly);
    footerClone.onclick = () => {
      void cloneShowcaseProject(showcase.id, footerClone);
    };
    footer.append(note, footerClone);
  }
}

export function initShowcaseUi(): void {
  if (typeof window !== "undefined") {
    const rerender = () => {
      renderHomeShowcases();
      renderSidebarShowcases();
      if (ws().project?.showcase) renderShowcaseBanner(ws().project);
    };
    window.addEventListener("simjecture-language", rerender);
    window.addEventListener("simjecture-languages-updated", rerender);
  }
}
// i18n-technical-end
