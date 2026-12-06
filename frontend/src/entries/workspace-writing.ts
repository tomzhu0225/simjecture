import { createWorkspaceWriting } from "../writing/index.ts";

(window as unknown as Record<string, unknown>).WorkspaceWriting = createWorkspaceWriting();
