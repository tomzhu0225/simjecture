import { $, closeActiveContextMenu, el, openContextMenu } from "../shared/dom.ts";
import { icon } from "../shared/icons.ts";
import {
  MAX_REFS,
  SIM_ROOT_PREFIX,
  btwLinkLabel,
  refIcon,
  refKey,
  refLabel,
  stripMarkdown,
} from "./types.ts";
import type {
  BacklinkItem,
  BtwHighlightTarget,
  PromoteRefOptions,
  PromoteRefResponse,
  RefItem,
  RefsContext,
  RefsProjectRecord,
} from "./types.ts";

export interface ChipsController {
  renderComposerChips(projectId?: string | null): void;
  addReference(item: RefItem): void;
  references(projectId: string | null | undefined): RefItem[];
  clear(projectId: string | null | undefined, sent?: RefItem[]): void;
  renderMessageRefs(
    article: HTMLElement | null | undefined,
    refs: RefItem[] | null | undefined,
    project?: RefsProjectRecord | null,
  ): void;
  renderHeader(project: RefsProjectRecord | null | undefined): void;
  buildPromoteButton(opts: PromoteRefOptions): HTMLButtonElement;
  dismissBacklinkMenu(): void;
}

export interface ChipsDeps {
  getCtx: () => RefsContext | null;
  onInvalidateCandidates: () => void;
  onOpenSideChat: (sideChatId: string, target?: BtwHighlightTarget | null) => Promise<void>;
}

export function createChipsController(deps: ChipsDeps): ChipsController {
  const selectedByProject = new Map<string, RefItem[]>();
  let lastLineageSig = "";
  let closeBacklinks: (() => void) | null = null;
  let lastClosedBacklinksAt = 0;

  const t = (key: string, params?: Record<string, string | number>) => SimjectureI18n.t(key, params);
  const msg = (key: string, params?: Record<string, string | number>) =>
    SimjectureI18n.message(key, params);

  function listFor(projectId: string | null | undefined): RefItem[] {
    if (!projectId) return [];
    let list = selectedByProject.get(projectId);
    if (!list) {
      list = [];
      selectedByProject.set(projectId, list);
    }
    return list;
  }

  function renderComposerChips(projectId?: string | null): void {
    const ctx = deps.getCtx();
    const pid = projectId !== undefined ? projectId : ctx?.project()?.id;
    const bar = $("conversation-refs-bar");
    const host = $("conversation-refs-chips");
    if (!bar || !host) return;
    const list = pid ? listFor(pid) : [];
    bar.hidden = list.length === 0;
    const chatInput = $<HTMLTextAreaElement>("chat-input");
    if (chatInput) chatInput.required = !list.some((r) => r.kind === "btw");
    host.replaceChildren();
    for (const item of list) {
      const chip = el("span", undefined, "ref-chip");
      chip.dataset.refKind = item.kind;
      chip.dataset.refKey = refKey(item);
      if (item.kind === "btw") {
        const link = el("button", undefined, "ref-btw-link");
        link.type = "button";
        const labelText = btwLinkLabel(item);
        link.append(refIcon("btw", "ref-svg-icon", 12), el("span", labelText, "ref-chip-text"));
        link.title = item.excerpt || labelText;
        link.onclick = () => {
          deps
            .onOpenSideChat(item.source_project_id, {
              messageIndex: item.message_index,
              turn: item.turn,
            })
            .catch((e: unknown) => ctx?.notify(e instanceof Error ? e.message : String(e), true));
        };
        chip.append(link);
      } else {
        chip.append(refIcon(item.kind, "ref-svg-icon", 12), el("span", `@${refLabel(item)}`, "ref-chip-text"));
        if (item.excerpt) chip.title = item.excerpt;
      }
      const rm = el("button", undefined, "ref-chip-remove");
      rm.type = "button";
      rm.append(icon("close", { size: 12 }));
      SimjectureI18n.attribute(rm, "aria-label", () => t("workspace.refs.removeRef"));
      rm.onclick = () => {
        if (!pid) return;
        const next = listFor(pid).filter((r) => refKey(r) !== refKey(item));
        selectedByProject.set(pid, next);
        renderComposerChips(pid);
      };
      chip.append(rm);
      host.append(chip);
    }
  }

  function addReference(item: RefItem): void {
    const ctx = deps.getCtx();
    const pid = ctx?.project()?.id;
    if (!pid) return;
    const list = listFor(pid);
    const key = refKey(item);
    if (list.some((r) => refKey(r) === key)) return;
    if (list.length >= MAX_REFS) {
      ctx.notify(msg("workspace.refs.maxReached"), true);
      return;
    }
    const entry: RefItem = {
      kind: item.kind,
      source_project_id: item.source_project_id,
      label: refLabel(item),
    };
    if (item.path) entry.path = item.path;
    if (item.root) entry.root = item.root;
    if (item.snapshot_name) entry.snapshot_name = item.snapshot_name;
    if (item.turn !== undefined && item.turn !== null) entry.turn = item.turn;
    if (item.message_index !== undefined && item.message_index !== null) {
      entry.message_index = item.message_index;
    }
    if (item.excerpt) entry.excerpt = item.excerpt;
    list.push(entry);
    renderComposerChips(pid);
    if (item.kind === "btw") {
      const node = $("conversation-refs-chips")?.querySelector(
        `[data-ref-key="${CSS.escape(key)}"]`,
      );
      if (node) {
        node.classList.add("is-flash");
        setTimeout(() => node.classList.remove("is-flash"), 900);
      }
    }
  }

  function references(projectId: string | null | undefined): RefItem[] {
    return listFor(projectId).map((r) => ({ ...r }));
  }

  function clear(projectId: string | null | undefined, sent?: RefItem[]): void {
    if (!projectId) return;
    if (!sent || !sent.length) {
      selectedByProject.set(projectId, []);
    } else {
      const keys = new Set(sent.map(refKey));
      selectedByProject.set(
        projectId,
        listFor(projectId).filter((r) => !keys.has(refKey(r))),
      );
    }
    deps.onInvalidateCandidates();
    if (projectId === deps.getCtx()?.project()?.id) {
      renderComposerChips(projectId);
    }
  }

  async function jumpToRef(ref: RefItem, currentProjectId?: string): Promise<void> {
    const ctx = deps.getCtx();
    if (!ref?.source_project_id || !ctx) return;
    if (ref.kind === "btw") {
      await deps.onOpenSideChat(ref.source_project_id, {
        messageIndex: ref.message_index,
        turn: ref.turn,
      });
      return;
    }
    if (ref.kind === "artifact" && ref.path) {
      if (ref.source_project_id !== currentProjectId) {
        await ctx.openProject(ref.source_project_id);
      }
      const rawRoot = ref.root || "conversation";
      if (rawRoot.startsWith(SIM_ROOT_PREFIX)) {
        await window.WorkspaceFiles?.open?.(ref.path, {
          source: "simulation",
          simulation: rawRoot.slice(SIM_ROOT_PREFIX.length),
        });
      } else {
        await window.WorkspaceFiles?.open?.(ref.path, {
          source: "files",
          root: rawRoot,
        });
      }
      return;
    }
    if (ref.source_project_id !== currentProjectId) {
      await ctx.openProject(ref.source_project_id);
    }
  }

  async function promoteArtifact(
    opts: PromoteRefOptions,
    button: HTMLButtonElement | null = null,
  ): Promise<boolean> {
    const ctx = deps.getCtx();
    const pid = opts.project_id || ctx?.project()?.id;
    if (!ctx || !pid || !opts.source_project_id || !opts.source_path || ctx.readonly?.() || ctx.hosted) {
      return false;
    }
    if (button) button.disabled = true;
    const sendPromote = async (extra: { overwrite?: boolean; skipExpectedSha?: boolean } = {}) => {
      const payload: Record<string, unknown> = {
        project_id: pid,
        source_project_id: opts.source_project_id,
        source_path: opts.source_path,
        source_root: opts.source_root || "conversation",
      };
      if (extra.overwrite) payload.overwrite = true;
      if (opts.expected_sha256 && !extra.skipExpectedSha) {
        payload.expected_sha256 = opts.expected_sha256;
      }
      return ctx.api<PromoteRefResponse>("refs/promote", payload);
    };
    try {
      const res = await sendPromote();
      deps.onInvalidateCandidates();
      ctx.notify(msg("workspace.refs.promoted", { path: res.target_path }));
      if (button) {
        button.replaceChildren(refIcon("check", "ref-svg-icon", 12), el("span", msg("workspace.refs.copiedBadge")));
      }
      await ctx.refreshProject?.(pid);
      return true;
    } catch (err) {
      const apiErr = err as { status?: number; message?: string };
      if (apiErr?.status === 409) {
        const confirmFn = (
          window as unknown as {
            WorkspaceProjects?: { confirmAction?: (o: Record<string, unknown>) => Promise<boolean> };
          }
        ).WorkspaceProjects?.confirmAction;
        if (!confirmFn) {
          ctx.notify(apiErr.message || String(err), true);
        } else {
          const ok = await confirmFn({
            title: msg("workspace.refs.promoteConflictTitle"),
            message: apiErr.message || String(err),
            confirmLabel: msg("workspace.refs.promoteConflictOverwrite"),
            opener: button,
          });
          if (ok) {
            try {
              const res = await sendPromote({ overwrite: true, skipExpectedSha: true });
              deps.onInvalidateCandidates();
              ctx.notify(msg("workspace.refs.promoted", { path: res.target_path }));
              if (button) {
                button.replaceChildren(
                  refIcon("check", "ref-svg-icon", 12),
                  el("span", msg("workspace.refs.copiedBadge")),
                );
              }
              await ctx.refreshProject?.(pid);
              return true;
            } catch (err2) {
              ctx.notify(err2 instanceof Error ? err2.message : String(err2), true);
            }
          }
        }
      } else {
        ctx.notify(apiErr?.message || String(err), true);
      }
      if (button) button.disabled = false;
      return false;
    }
  }

  function buildPromoteButton(opts: PromoteRefOptions): HTMLButtonElement {
    const ctx = deps.getCtx();
    const btn = el("button", undefined, "ref-promote-btn");
    btn.type = "button";
    btn.disabled = Boolean(ctx?.readonly?.() || ctx?.hosted);
    btn.append(refIcon("copy", "ref-svg-icon", 12), el("span", msg("workspace.refs.copyToFolder")));
    btn.onclick = (e) => {
      e.stopPropagation();
      void promoteArtifact(opts, btn);
    };
    return btn;
  }

  function renderMessageRefs(
    article: HTMLElement | null | undefined,
    refs: RefItem[] | null | undefined,
    project?: RefsProjectRecord | null,
  ): void {
    const ctx = deps.getCtx();
    if (!article || !Array.isArray(refs) || !refs.length) return;
    const row = el("div", undefined, "msg-refs-row");
    for (const ref of refs) {
      const chip = el("div", undefined, "msg-ref-chip");
      chip.dataset.refKind = ref.kind || "conversation";
      const jump = el("button", undefined, "msg-ref-jump");
      jump.type = "button";
      const lbl = refLabel(ref);
      const chipText = ref.kind === "btw" ? lbl : `@${lbl}`;
      jump.append(refIcon(ref.kind || "conversation", "ref-svg-icon", 12), el("span", chipText));
      SimjectureI18n.attribute(jump, "title", () => {
        const parts: string[] = [];
        if (ref.kind === "btw") {
          const excerpt = stripMarkdown(ref.reply_excerpt || ref.excerpt || "");
          if (excerpt) parts.push(excerpt.slice(0, 200));
          else if (ref.source_title) parts.push(ref.source_title);
        } else {
          parts.push(ref.source_title || ref.source_project_id);
          if (ref.path) parts.push(ref.path);
        }
        const h = ref.kind === "artifact" ? ref.sha256 : ref.sha256 || ref.snapshot_sha256;
        if (h) parts.push(t("workspace.refs.verifiedHash", { hash: String(h).slice(0, 7) }));
        return parts.join(" \u00b7 ");
      });
      jump.onclick = () => {
        jumpToRef(ref, project?.id).catch((e: unknown) =>
          ctx?.notify(e instanceof Error ? e.message : String(e), true),
        );
      };
      chip.append(jump);
      if (ref.kind === "artifact" && ref.path && !ctx?.readonly?.() && !ctx?.hosted) {
        chip.append(
          buildPromoteButton({
            project_id: project?.id,
            source_project_id: ref.source_project_id,
            source_path: ref.path,
            source_root: ref.root || "conversation",
            expected_sha256: ref.sha256 || null,
          }),
        );
      }
      row.append(chip);
    }
    article.append(row);
  }

  function dismissBacklinkMenu(): void {
    if (closeBacklinks) {
      const fn = closeBacklinks;
      closeBacklinks = null;
      fn();
    }
  }

  function openBacklinksMenu(anchor: HTMLButtonElement, referrers: BacklinkItem[]): void {
    const ctx = deps.getCtx();
    if (!ctx) return;
    if (Date.now() - lastClosedBacklinksAt < 250 && !document.querySelector(".conversation-context-menu[data-backlinks]")) {
      return;
    }
    const existing = document.querySelector(".conversation-context-menu[data-backlinks]");
    if (existing) {
      closeActiveContextMenu();
      dismissBacklinkMenu();
      return;
    }
    const rect = anchor.getBoundingClientRect();
    anchor.setAttribute("aria-expanded", "true");
    closeBacklinks = openContextMenu({
      x: rect.left,
      y: rect.bottom + 4,
      anchor,
      className: "conversation-context-menu",
      onClose: () => {
        closeBacklinks = null;
        lastClosedBacklinksAt = Date.now();
        anchor.setAttribute("aria-expanded", "false");
      },
      items: referrers.map((item) => ({
        label: item.title || item.project_id,
        onSelect: () => {
          ctx
            .openProject(item.project_id)
            .catch((e: unknown) => ctx.notify(e instanceof Error ? e.message : String(e), true));
        },
      })),
    });
    const menu = document.querySelector<HTMLElement>(".conversation-context-menu");
    if (menu) {
      menu.dataset.backlinks = "1";
      SimjectureI18n.attribute(menu, "aria-label", () => t("workspace.refs.referencedByTitle"));
    }
  }

  function renderHeader(project: RefsProjectRecord | null | undefined): void {
    const ctx = deps.getCtx();
    const host = $("conversation-lineage");
    if (!host || !project) return;
    const seen = new Set<string>();
    const refs: BacklinkItem[] = [];
    for (const r of project.referenced_by || []) {
      if (!r?.project_id || seen.has(r.project_id)) continue;
      seen.add(r.project_id);
      refs.push(r);
    }
    const sig = JSON.stringify([project.id, refs]);
    if (sig === lastLineageSig) return;
    lastLineageSig = sig;
    dismissBacklinkMenu();
    host.replaceChildren();
    host.hidden = !refs.length;
    if (host.hidden) return;

    if (refs.length === 1) {
      const only = refs[0];
      const pill = el("button", undefined, "lineage-pill");
      pill.type = "button";
      pill.append(
        refIcon("link", "ref-svg-icon", 12),
        el("span", msg("workspace.refs.referencedByOne", { title: only.title || only.project_id })),
      );
      pill.onclick = () => {
        ctx
          ?.openProject(only.project_id)
          .catch((e: unknown) => ctx.notify(e instanceof Error ? e.message : String(e), true));
      };
      host.append(pill);
    } else if (refs.length > 1) {
      const pill = el("button", undefined, "lineage-pill");
      pill.type = "button";
      pill.setAttribute("aria-haspopup", "menu");
      pill.setAttribute("aria-expanded", "false");
      pill.append(
        refIcon("link", "ref-svg-icon", 12),
        el("span", msg("workspace.refs.referencedByMany", { count: refs.length })),
      );
      pill.onclick = () => openBacklinksMenu(pill, refs);
      host.append(pill);
    }
  }

  return {
    renderComposerChips,
    addReference,
    references,
    clear,
    renderMessageRefs,
    renderHeader,
    buildPromoteButton,
    dismissBacklinkMenu,
  };
}
