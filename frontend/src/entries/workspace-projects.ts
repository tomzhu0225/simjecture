import {
  createWorkspaceFolders,
  createWorkspaceProjects,
  createWorkspaceResources,
  workspaceURL,
} from "../projects/index.ts";
import type {
  WorkspaceFoldersApi,
  WorkspaceProjectsApi,
  WorkspaceResourcesApi,
} from "../projects/index.ts";

declare global {
  interface Window {
    WorkspaceResources?: WorkspaceResourcesApi;
    WorkspaceProjects?: WorkspaceProjectsApi;
    WorkspaceFolders?: WorkspaceFoldersApi;
  }
}

window.workspaceURL = workspaceURL;
window.WorkspaceResources = createWorkspaceResources();
const folders = createWorkspaceFolders();
window.WorkspaceFolders = folders;
window.WorkspaceProjects = createWorkspaceProjects(folders);
