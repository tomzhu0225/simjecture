import { createWorkspaceMonitorFactory } from "../widgets/monitor-panel.ts";
import type { WorkspaceMonitorFactory } from "../widgets/monitor-panel.ts";

declare global {
  interface Window {
    WorkspaceMonitor?: WorkspaceMonitorFactory;
  }
}

window.WorkspaceMonitor = createWorkspaceMonitorFactory();
