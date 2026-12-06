import { createStudyLiveApi } from "../study-live/mount.ts";

const studyLiveApi = createStudyLiveApi();
window.SimjectureStudyLive = studyLiveApi;
window.WorkspaceStudyLive = studyLiveApi;
