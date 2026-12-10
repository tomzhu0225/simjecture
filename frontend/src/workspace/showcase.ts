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
} from "./state.ts";

// i18n-technical-start: localized showcase sidebar and minimal read-only banner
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
  const collectionLabel = $("conversation-collection-label");
  const convKnowledge = $("conversation-knowledge");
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
  if (collectionLabel) collectionLabel.hidden = true;
  if (convKnowledge) convKnowledge.hidden = true;

  banner.hidden = false;
  banner.replaceChildren();

  const row = el("div", undefined, "showcase-banner-top");
  const info = el("div", undefined, "showcase-banner-info");
  const badge = el("span", SimjectureI18n.message("workspace.showcase.readonlyBadge"), "showcase-pill");
  const desc = el("span", SimjectureI18n.message("workspace.showcase.bannerHelp"), "showcase-banner-desc");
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

  row.append(info, cloneBtn);
  banner.append(row);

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
      renderSidebarShowcases();
      if (ws().project?.showcase) renderShowcaseBanner(ws().project);
    };
    window.addEventListener("simjecture-language", rerender);
    window.addEventListener("simjecture-languages-updated", rerender);
  }
}
// i18n-technical-end
