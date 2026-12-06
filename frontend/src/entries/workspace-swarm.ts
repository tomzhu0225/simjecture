import { createWorkspaceSwarm } from "../swarm/index.ts";
import type { WorkspaceSwarmApi } from "../swarm/index.ts";

declare global {
  interface Window {
    WorkspaceSwarm?: WorkspaceSwarmApi;
  }
}

window.WorkspaceSwarm = createWorkspaceSwarm();
