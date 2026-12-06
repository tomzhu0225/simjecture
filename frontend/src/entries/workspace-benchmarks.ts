import { createWorkspaceBenchmarks } from "../widgets/benchmarks.ts";
import type { WorkspaceBenchmarksApi } from "../widgets/benchmarks.ts";

declare global {
  interface Window {
    WorkspaceBenchmarks?: WorkspaceBenchmarksApi;
  }
}

window.WorkspaceBenchmarks = createWorkspaceBenchmarks();
