import { graphData, renderGraph, truncateText, wrapText } from "../monitor/claim-graph.ts";
import { renderExecutions } from "../monitor/executions.ts";
import { evidenceCard, renderCommissioningInspector, renderInspector } from "../monitor/inspector.ts";
import { resetLaunchForm, syncBackendOptions } from "../monitor/launch-dialog.ts";
import {
  activateCampaign,
  bootMonitor,
  pollTick,
  refreshCampaigns,
  refreshSnapshot,
  renderCampaignPicker,
  renderControls,
  renderLoopProgress,
  renderMetrics,
  renderResearchTrace,
  renderStudyNavigation,
  selectCampaign,
  wireMonitorCallbacks,
  writeCampaignRoute,
} from "../monitor/main.ts";
import {
  computeTraceSignature,
  engineEventSummary,
  stripVolatileTraceFields,
} from "../monitor/research-trace.ts";
import {
  setBadge,
  showToast,
  state,
  testOverrides,
  ui,
  type MonitorTestOverrides,
} from "../monitor/state.ts";

wireMonitorCallbacks();

function configureMonitorTest(overrides: MonitorTestOverrides = {}): void {
  for (const key of Object.keys(testOverrides) as Array<keyof MonitorTestOverrides>) {
    delete testOverrides[key];
  }
  Object.assign(testOverrides, overrides);
}

function resetMonitorTest(): void {
  for (const key of Object.keys(testOverrides) as Array<keyof MonitorTestOverrides>) {
    delete testOverrides[key];
  }
}

Object.assign(globalThis, {
  state,
  showToast,
  renderExecutions,
  setBadge,
  renderCampaignPicker,
  renderGraph,
  renderLoopProgress,
  renderResearchTrace,
  renderMetrics,
  evidenceCard,
  renderInspector,
  graphData,
  renderCommissioningInspector,
  engineEventSummary,
  refreshSnapshot,
  writeCampaignRoute,
  selectCampaign,
  renderStudyNavigation,
  renderControls,
  __simjectureMonitorTest: {
    state,
    ui,
    configure: configureMonitorTest,
    reset: resetMonitorTest,
    refreshSnapshot,
    writeCampaignRoute,
    selectCampaign,
    activateCampaign,
    renderStudyNavigation,
    renderControls,
    renderCampaignPicker,
    refreshCampaigns,
    pollTick,
    computeTraceSignature,
    stripVolatileTraceFields,
    wrapText,
    truncateText,
    resetLaunchForm,
    syncBackendOptions,
  },
});

const noBoot = Boolean(
  (globalThis as { __SIMJECTURE_TEST_NO_BOOT__?: boolean }).__SIMJECTURE_TEST_NO_BOOT__,
);
if (!noBoot && typeof document !== "undefined" && typeof document.addEventListener === "function") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bootMonitor);
  } else {
    bootMonitor();
  }
}
