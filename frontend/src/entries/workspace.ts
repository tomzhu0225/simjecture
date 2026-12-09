import { renderAccount, renderHosting } from "../workspace/account.ts";
import {
  getAgentWrite,
  localizeModelNote,
  renderAgent,
  saveConversationAgent,
} from "../workspace/agent-picker.ts";
import { refreshBenchmarks } from "../workspace/benchmarks-host.ts";
import { startWorkspace } from "../workspace/boot.ts";
import {
  fillMachine,
  refreshMachines,
  renderMachineSelection,
} from "../workspace/machines.ts";
import {
  clearHomePendingFiles,
  getHomePendingFiles,
  messageReferencesFigures,
  openProject,
  refreshProject,
  reloadProjects,
  renderProject,
  renderProjects,
  send,
  stageHomeFiles,
  startNewConversation,
  submitQuickStart,
  uploadProjectFiles,
} from "../workspace/projects.ts";
import {
  followRoute,
  mode,
  projectHash,
  projectLink,
  syncInspectorMode,
  syncSelectedStudy,
  view,
} from "../workspace/router.ts";
import { renderSettings, submitSettingsForm } from "../workspace/settings.ts";
import {
  $,
  action,
  api,
  bytes,
  el,
  hosted,
  state,
  testOverrides,
  toast,
  workspaceHooks,
  type WorkspaceTestOverrides,
} from "../workspace/state.ts";
import {
  continueStudyFromChat,
  launchStudy,
  openResearchAction,
  renderStudies,
  resetReviewControls,
  saveBrief,
  showStudyExplainer,
} from "../workspace/study-controller.ts";
import {
  announceToolResult,
  closeToolDetails,
  openToolDetails,
  pollToolProgress,
  refreshTools,
  renderToolChange,
  renderToolDetails,
  renderToolsView,
} from "../workspace/tools-catalog.ts";
import { catalogTools, setupGuideText, toolSetupGuides } from "../workspace/tools-core.ts";

function bindDefaultHooks(): void {
  workspaceHooks.renderHosting = renderHosting;
  workspaceHooks.renderAccount = renderAccount;
  workspaceHooks.renderSettings = renderSettings;
  workspaceHooks.renderProjects = renderProjects;
  workspaceHooks.reloadProjects = reloadProjects;
  workspaceHooks.openProject = openProject;
  workspaceHooks.newConversation = startNewConversation;
  workspaceHooks.refreshProject = refreshProject;
  workspaceHooks.renderProject = renderProject;
  workspaceHooks.send = send;
  workspaceHooks.view = view;
  workspaceHooks.mode = mode;
  workspaceHooks.syncSelectedStudy = syncSelectedStudy;
  workspaceHooks.syncInspectorMode = syncInspectorMode;
  workspaceHooks.projectHash = projectHash;
  workspaceHooks.projectLink = projectLink;
  workspaceHooks.followRoute = followRoute;
  workspaceHooks.renderAgent = renderAgent;
  workspaceHooks.saveConversationAgent = saveConversationAgent;
  workspaceHooks.getAgentWrite = getAgentWrite;
  workspaceHooks.renderMachineSelection = renderMachineSelection;
  workspaceHooks.refreshMachines = refreshMachines;
  workspaceHooks.refreshBenchmarks = refreshBenchmarks;
  workspaceHooks.refreshTools = refreshTools;
  workspaceHooks.pollToolProgress = pollToolProgress;
  workspaceHooks.renderToolChange = renderToolChange;
  workspaceHooks.renderToolDetails = renderToolDetails;
  workspaceHooks.openToolDetails = openToolDetails;
  workspaceHooks.closeToolDetails = closeToolDetails;
  workspaceHooks.renderStudies = renderStudies;
  workspaceHooks.showStudyExplainer = showStudyExplainer;
  workspaceHooks.saveBrief = saveBrief;
  workspaceHooks.openResearchAction = openResearchAction;
  workspaceHooks.continueStudyFromChat = continueStudyFromChat;
  workspaceHooks.resetReviewControls = resetReviewControls;
}

bindDefaultHooks();

const testBridge = {
  configure(overrides: WorkspaceTestOverrides): void {
    Object.assign(testOverrides, overrides);
    if (overrides.hooks) {
      testOverrides.hooks = { ...overrides.hooks };
    }
  },
  reset(): void {
    clearHomePendingFiles();
    for (const key of Object.keys(testOverrides) as Array<keyof WorkspaceTestOverrides>) {
      delete testOverrides[key];
    }
    bindDefaultHooks();
  },
  state,
  api,
  toast,
  action,
  send,
  openProject,
  refreshProject,
  reloadProjects,
  renderProject,
  renderProjects,
  projectHash,
  syncSelectedStudy,
  syncInspectorMode,
  mode,
  view,
  followRoute,
  renderStudies,
  openResearchAction,
  launchStudy,
  submitSettingsForm,
  submitQuickStart,
  uploadProjectFiles,
  stageHomeFiles,
  getHomePendingFiles,
  clearHomePendingFiles,
  startNewConversation,
  renderAccount,
  messageReferencesFigures,
  setupGuideText,
  localizeModelNote,
  toolSetupGuides,
};

// Explicit typed compatibility bridge for Playwright page.evaluate(...) and sibling scripts.
Object.assign(globalThis, {
  $,
  el,
  bytes,
  hosted,
  state,
  api,
  toast,
  action,
  view,
  renderProject,
  renderProjects,
  reloadProjects,
  refreshProject,
  openProject,
  startNewConversation,
  send,
  mode,
  projectHash,
  syncSelectedStudy,
  syncInspectorMode,
  followRoute,
  renderStudies,
  openResearchAction,
  launchStudy,
  refreshTools,
  pollToolProgress,
  renderToolDetails,
  renderToolsView,
  catalogTools,
  announceToolResult,
  fillMachine,
  setupGuideText,
  localizeModelNote,
  __simjectureTest: testBridge,
});

const noBoot = Boolean(
  (globalThis as unknown as { __SIMJECTURE_TEST_NO_BOOT__?: boolean }).__SIMJECTURE_TEST_NO_BOOT__,
);
if (!noBoot && typeof document !== "undefined") {
  startWorkspace();
}
