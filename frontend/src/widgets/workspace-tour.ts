import type { HostingPermissions, KnowledgeCapabilities } from "../../types/api-workspace.d.ts";
import type { TourInitData, WorkspaceTourApi } from "../../types/window-bridge.d.ts";
import { rafCoalesce, scrollIntoViewSafe } from "../shared/motion.ts";

// First-visit guided tour. It highlights one part of the workspace at a time
// and never blocks the page; replay it from the workspace menu.
interface TourStep {
  prepare?: () => void;
  available?: () => boolean;
  target: () => HTMLElement | null;
  title: () => unknown;
  body: () => unknown;
}

export function createWorkspaceTour(): WorkspaceTourApi {
  const seenKey = "simjecture-tour-seen";
  let permissions: HostingPermissions = {};
  let knowledgeCapabilities: KnowledgeCapabilities = {};
  let getViewFn: (() => string) | null = null;
  let setViewFn: ((name: string) => void) | null = null;

  function init(data?: TourInitData | null): void {
    const safe = data || {};
    permissions = safe.hosting?.permissions || {};
    knowledgeCapabilities = safe.knowledge_capabilities || {};
    if (typeof safe.getView === "function") getViewFn = safe.getView;
    if (typeof safe.setView === "function") setViewFn = safe.setView;
  }

  function currentView(): string | undefined {
    if (getViewFn) return getViewFn();
    return typeof window.state?.view === "string" ? window.state.view : undefined;
  }

  function navigateHome(): void {
    if (setViewFn) {
      if (currentView() !== "home") setViewFn("home");
      return;
    }
    if (typeof window.view === "function" && currentView() !== "home") {
      window.view("home");
    }
  }

  const visible = (node: Element | null): node is HTMLElement =>
    Boolean(
      node &&
        node instanceof HTMLElement &&
        node.getClientRects().length > 0 &&
        !node.closest("[hidden]") &&
        !(node.parentElement?.closest("details:not([open])") && node.tagName !== "SUMMARY"),
    );

  const pick = (...selectors: string[]): HTMLElement | null => {
    for (const selector of selectors) {
      const found = document.querySelector(selector);
      if (visible(found)) return found;
    }
    return null;
  };

  let index = 0;
  let active: TourStep[] = [];
  let ring: HTMLDivElement | null = null;
  let card: HTMLElement | null = null;
  let returnFocus: Element | null = null;
  let reopen: HTMLDetailsElement | null = null;
  let scrollFreezeTimer: ReturnType<typeof setTimeout> | null = null;

  function buildSteps(): TourStep[] {
    return [
      {
        target: () => pick("#quick-start"),
        title: () => SimjectureI18n.message("ui.ask-your-agent-anything"),
        body: () => {
          const lead = SimjectureI18n.t(
            "ui.describe-a-question-a-puzzling-result-or-a-simulation-you-want-to-ru",
          );
          const tail =
            permissions.change_model === false
              ? SimjectureI18n.t("ui.the-hosted-agent-and-model-are-provided-for-this-workspace")
              : SimjectureI18n.t(
                  "ui.choose-which-agent-and-model-answers-from-the-menu-on-the-right",
                );
          const isCjk = /^(?:zh|ja|ko)/i.test(SimjectureI18n.getLanguage());
          const sep = !isCjk && !/\s$/.test(lead) && tail ? " " : "";
          return `${lead}${sep}${tail}`;
        },
      },
      {
        target: () => pick("#home-knowledge"),
        title: () =>
          knowledgeCapabilities.connect_folders === false
            ? SimjectureI18n.t("ui.reuse-earlier-conversations")
            : SimjectureI18n.t("ui.bring-your-own-references"),
        body: () =>
          knowledgeCapabilities.connect_folders === false
            ? SimjectureI18n.t(
                "ui.search-completed-replies-from-your-conversations-under-knowledge-you",
              )
            : SimjectureI18n.t(
                "ui.connect-folders-of-papers-and-notes-under-knowledge-your-agent-can-s",
              ),
      },
      {
        target: () => pick(".mode-cards"),
        title: () => SimjectureI18n.message("ui.two-ways-to-work"),
        body: () =>
          SimjectureI18n.message(
            "ui.interactive-is-a-conversation-you-steer-each-step-autonomous-study-r",
          ),
      },
      {
        target: () => pick("#project-list"),
        title: () => SimjectureI18n.message("ui.your-conversations"),
        body: () =>
          SimjectureI18n.message(
            "ui.each-conversation-keeps-its-own-files-simulations-and-studies-its-li",
          ),
      },
      {
        prepare: () => {
          const group = document.querySelector<HTMLDetailsElement>(".workspace-resources");
          if (group && !group.open) {
            reopen = group;
            group.open = true;
          }
        },
        available: () => visible(document.querySelector(".workspace-resources summary")),
        target: () => pick('.nav-item[data-view="tools"]'),
        title: () =>
          permissions.install_tools === false
            ? SimjectureI18n.t("ui.explore-the-available-research-tools")
            : SimjectureI18n.t("ui.add-research-tools-when-you-need-them"),
        body: () =>
          permissions.install_tools === false
            ? SimjectureI18n.t(
                "ui.open-research-tools-to-see-the-verified-solvers-available-here-your-",
              )
            : SimjectureI18n.t(
                "ui.python-is-ready-now-install-solvers-such-as-warpx-from-research-tool",
              ),
      },
    ];
  }

  function markSeen(): void {
    try {
      localStorage.setItem(seenKey, "true");
    } catch {
      // Storage may be unavailable.
    }
  }

  function seen(): boolean {
    try {
      return localStorage.getItem(seenKey) === "true";
    } catch {
      return true;
    }
  }

  function escapeHandler(event: KeyboardEvent): void {
    if (
      event.key === "Escape" &&
      !event.defaultPrevented &&
      !document.querySelector("dialog[open], :popover-open, wa-drawer[open]")
    ) {
      event.preventDefault();
      stop();
    }
  }

  function place(): void {
    if (!card || !ring) return;
    const target = active[index]?.target();
    if (!target) {
      stop();
      return;
    }
    const box = target.getBoundingClientRect();
    const pad = 6;
    const x = `${Math.round(box.left - pad)}px`;
    const y = `${Math.round(box.top - pad)}px`;
    ring.style.top = "0px";
    ring.style.left = "0px";
    ring.style.setProperty("--x", x);
    ring.style.setProperty("--y", y);
    ring.style.transform = `translate3d(${x}, ${y}, 0)`;
    ring.style.width = `${Math.round(box.width + pad * 2)}px`;
    ring.style.height = `${Math.round(box.height + pad * 2)}px`;

    const width = Math.min(340, window.innerWidth - 24);
    card.style.width = `${width}px`;
    const height = card.offsetHeight;
    let top = box.bottom + 14;
    let left = box.left;
    if (top + height > window.innerHeight - 12) top = box.top - height - 14;
    if (top < 12) {
      top = Math.min(Math.max(12, box.top), window.innerHeight - height - 12);
      left =
        box.right + 14 + width <= window.innerWidth - 12
          ? box.right + 14
          : box.left - width - 14;
    }
    left = Math.min(Math.max(12, left), window.innerWidth - width - 12);
    card.style.top = `${Math.max(12, top)}px`;
    card.style.left = `${left}px`;
  }

  const placeScheduler = rafCoalesce(place);

  function onScrollOrResize(): void {
    if (ring) {
      ring.classList.add("is-scrolling");
      if (scrollFreezeTimer !== null) clearTimeout(scrollFreezeTimer);
      scrollFreezeTimer = setTimeout(() => {
        scrollFreezeTimer = null;
        ring?.classList.remove("is-scrolling");
      }, 120);
    }
    placeScheduler.schedule();
  }

  function build(): void {
    ring = document.createElement("div");
    ring.className = "tour-ring";
    ring.setAttribute("aria-hidden", "true");
    card = document.createElement("section");
    card.className = "tour-card";
    card.setAttribute("role", "dialog");
    card.setAttribute("aria-modal", "false");
    card.setAttribute("aria-labelledby", "tour-title");
    card.setAttribute("aria-describedby", "tour-body");
    card.tabIndex = -1;
    card.innerHTML = `
      <p class="tour-step" id="tour-step"></p>
      <h2 id="tour-title"></h2>
      <p id="tour-body"></p>
      <div class="tour-actions">
        <button type="button" class="quiet tour-skip" data-i18n="ui.skip-tour">Skip tour</button>
        <span class="tour-nav">
          <button type="button" class="secondary tour-back" data-i18n="ui.back">Back</button>
          <button type="button" class="primary tour-next" data-i18n="ui.next">Next</button>
        </span>
      </div>`;
    SimjectureI18n.apply(card);
    card.querySelector<HTMLButtonElement>(".tour-skip")!.onclick = () => stop();
    card.querySelector<HTMLButtonElement>(".tour-back")!.onclick = () => go(index - 1);
    card.querySelector<HTMLButtonElement>(".tour-next")!.onclick = () =>
      index >= active.length - 1 ? stop() : go(index + 1);
    card.addEventListener("keydown", (event: KeyboardEvent) => {
      if (event.key === "ArrowRight") {
        event.preventDefault();
        card?.querySelector<HTMLButtonElement>(".tour-next")?.click();
      } else if (event.key === "ArrowLeft" && index > 0) {
        event.preventDefault();
        go(index - 1);
      }
    });
    document.body.append(ring, card);
    document.addEventListener("keydown", escapeHandler);
    window.addEventListener("resize", onScrollOrResize);
    window.addEventListener("scroll", onScrollOrResize, true);
  }

  function go(next: number): void {
    if (!card) return;
    index = Math.max(0, Math.min(next, active.length - 1));
    const step = active[index];
    if (reopen && !step.prepare) {
      reopen.open = false;
      reopen = null;
    }
    step.prepare?.();
    const target = step.target();
    if (!target) {
      active.splice(index, 1);
      if (!active.length) {
        stop();
        return;
      }
      go(index);
      return;
    }
    scrollIntoViewSafe(target, { block: "nearest", inline: "nearest", behavior: "auto" });
    SimjectureI18n.bindText(card.querySelector("#tour-step")!, () =>
      SimjectureI18n.t("ui.of", { p0: index + 1, p1: active.length }),
    );
    SimjectureI18n.bindText(card.querySelector("#tour-title")!, () => step.title());
    SimjectureI18n.bindText(card.querySelector("#tour-body")!, () => step.body());
    card.querySelector<HTMLButtonElement>(".tour-back")!.hidden = index === 0;
    SimjectureI18n.bindText(card.querySelector(".tour-next")!, () =>
      index === active.length - 1 ? SimjectureI18n.t("ui.done") : SimjectureI18n.t("ui.next"),
    );
    place();
    placeScheduler.schedule();
    card.focus({ preventScroll: true });
  }

  function start(): void {
    stop(false);
    navigateHome();
    active = buildSteps().filter((step) => Boolean((step.available || step.target)()));
    if (!active.length) return;
    returnFocus = document.activeElement;
    build();
    go(0);
  }

  function stop(remember = true): void {
    const restoreFocus = Boolean(card?.contains(document.activeElement));
    if (remember) markSeen();
    placeScheduler.cancel();
    if (scrollFreezeTimer !== null) {
      clearTimeout(scrollFreezeTimer);
      scrollFreezeTimer = null;
    }
    document.removeEventListener("keydown", escapeHandler);
    window.removeEventListener("resize", onScrollOrResize);
    window.removeEventListener("scroll", onScrollOrResize, true);
    if (reopen) {
      reopen.open = false;
      reopen = null;
    }
    ring?.remove();
    card?.remove();
    ring = null;
    card = null;
    if (remember && restoreFocus && visible(returnFocus)) {
      returnFocus.focus({ preventScroll: true });
    }
    returnFocus = null;
  }

  // Automated browsers (tests, screenshots) get the tour only when asked for.
  function maybeStart(): void {
    const forced = new URLSearchParams(location.search).has("tour");
    if (!forced && (seen() || navigator.webdriver)) return;
    if (document.querySelector("dialog[open]")) return;
    const activeView = currentView();
    if (activeView !== undefined && activeView !== "home") return;
    start();
  }

  window.addEventListener("simjecture-language", () => {
    if (card) placeScheduler.schedule();
  });

  return {
    init,
    start,
    stop,
    maybeStart,
    get open() {
      return Boolean(card);
    },
  };
}
