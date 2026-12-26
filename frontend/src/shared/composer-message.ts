import type { WorkspaceRefsApi } from "../refs/types.ts";
import type { WorkspaceKnowledgeApi } from "../widgets/knowledge.ts";

/** Keep exactly the references submitted, even if the user edits or switches chats. */
export function captureMessage(project: string, draft: string) {
  const { WorkspaceRefs: refs, WorkspaceKnowledge: knowledge } = globalThis as typeof globalThis & {
    WorkspaceRefs?: Partial<WorkspaceRefsApi>;
    WorkspaceKnowledge?: Partial<WorkspaceKnowledgeApi>;
  };
  const conversations = [...(refs?.references?.(project) || [])];
  const passages = [...(knowledge?.references?.(project) || [])];
  const hasBtw = conversations.some((ref) => ref.kind === "btw");
  return {
    payload: {
      project,
      message: draft.trim() || (hasBtw ? SimjectureI18n.t("workspace.btw.emptySendFallback") : ""),
      ...(conversations.length ? { conversation_refs: conversations } : {}),
      ...(passages.length ? { knowledge_refs: passages } : {}),
    },
    clear() {
      if (conversations.length) refs?.clear?.(project, conversations);
      if (passages.length) knowledge?.clear?.(project, passages);
    },
  };
}
