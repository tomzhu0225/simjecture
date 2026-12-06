import type { WorkspaceFilesBridge } from "../../types/window-bridge.d.ts";
import { createWorkspaceFiles } from "../files/index.ts";

window.WorkspaceFiles = createWorkspaceFiles() as unknown as WorkspaceFilesBridge;
