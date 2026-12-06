import { createWorkspaceKnowledge } from "../widgets/knowledge.ts";
import type { WorkspaceKnowledgeApi } from "../widgets/knowledge.ts";

declare global {
  interface Window {
    WorkspaceKnowledge?: WorkspaceKnowledgeApi;
  }
}

window.WorkspaceKnowledge = createWorkspaceKnowledge();
