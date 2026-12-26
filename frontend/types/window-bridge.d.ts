import type { I18nKey, I18nParamValue } from "./i18n-keys.d.ts";
import type {
  HostingState,
  KnowledgeCapabilities,
  SteerEvent,
  StudyBudgetControl,
  StudyBudgetRequest,
  StudyOperatingLimits,
  WorkspaceProject,
  WorkspaceSettings,
} from "./api-workspace.d.ts";

export type I18nParams = Record<string, I18nParamValue>;

export interface I18nLiveMessage {
  toString(): string;
  toJSON(): unknown;
}

export interface SimjectureI18nApi {
  t(key: I18nKey, params?: I18nParams): string;
  t(key: string, params?: I18nParams): string;
  message(key: I18nKey, params?: I18nParams): I18nLiveMessage;
  message(key: string, params?: I18nParams): I18nLiveMessage;
  plural(count: number, oneKey: I18nKey, otherKey: I18nKey, params?: I18nParams): string;
  plural(count: number, oneKey: string, otherKey: string, params?: I18nParams): string;
  live(render: () => unknown): I18nLiveMessage;
  known(key: I18nKey, value: string): string;
  known(key: string, value: string): string;
  knownPrefix(key: I18nKey, value: string): string;
  knownPrefix(key: string, value: string): string;
  label(value: unknown, fallback?: string, locale?: string): string;
  text(node: Element, key: I18nKey, params?: I18nParams): Element;
  text(node: Element, key: string, params?: I18nParams): Element;
  content<T extends Element | null | undefined>(node: T, value: unknown): T;
  render(node: Element, value: unknown, renderer: (copy: string) => void): Element;
  bindText<T extends Element>(node: T, render: () => unknown): T;
  attribute<T extends Element>(node: T, name: string, render: () => unknown): T;
  apply(root?: Document | Element): void;
  setLanguage(value: string): Promise<void> | void;
  readonly ready: Promise<void>;
  getLanguage(): string;
}

export interface SimjectureMarkdownOptions {
  autoMath?: boolean;
  inline?: boolean;
}

export interface SimjectureMarkdownApi {
  plainText(markdown: unknown): string;
  prepare(markdown: unknown, options?: SimjectureMarkdownOptions): string;
  render(target: HTMLElement, markdown: unknown, options?: SimjectureMarkdownOptions): HTMLElement;
}

export type ThemeChoice = "light" | "dark";

export interface WorkspaceThemeApi {
  set(theme: ThemeChoice | string): void;
  get(): ThemeChoice;
}

export type PanelSide = "left" | "right";
export type InspectorWidthMode = "normal" | "wide" | "focus";
export type MobilePane = "conversation" | "inspector";

export interface WorkspacePanelsApi {
  set(side: PanelSide, collapsed: boolean, options?: { persist?: boolean }): void;
  resize(): void;
  restore(): void;
  toggleWide(): false | InspectorWidthMode;
  cycleWide(): false | InspectorWidthMode;
  setWideMode(next: InspectorWidthMode | string, options?: { persist?: boolean }): InspectorWidthMode;
  getWideMode(): InspectorWidthMode;
  setMobilePane(pane: MobilePane | string): MobilePane;
  getMobilePane(): MobilePane;
}

export interface WorkspaceRichApi {
  render(target: HTMLElement, text: unknown, project?: WorkspaceProject | null): void;
  renderStreaming?(target: HTMLElement, text: unknown, project?: WorkspaceProject | null): void;
  figure(source: string, caption: string, project?: WorkspaceProject | null): HTMLElement | null;
  artifactURL(source: string | null | undefined, project?: WorkspaceProject | null, preview?: boolean): string | null;
}

export interface WorkspaceComposerApi {
  mount(form: HTMLFormElement, input: HTMLTextAreaElement, controls: HTMLElement, scope: string): void;
  refresh(scope: string): void;
  open(scope: string): void;
  update(id: string): void;
}

export interface WorkspaceExtensionContext {
  composerReady?: (id: string) => boolean;
  hosted?: boolean;
  readonly: () => boolean;
  project: () => WorkspaceProject | null;
  settings?: () => WorkspaceSettings | undefined;
  api: <T = Record<string, unknown>>(path: string, payload?: unknown, options?: { signal?: AbortSignal }) => Promise<T>;
  action: (button: HTMLButtonElement, fn: () => Promise<void>) => Promise<void> | void;
  notify: (message: unknown, error?: boolean) => void;
  refreshProject: (projectId: string) => Promise<void>;
  getView?: () => string;
  setView?: (name: string) => void;
}

export interface WorkspaceSteeringApi {
  init(options: WorkspaceExtensionContext): void;
  render(project: WorkspaceProject | null | undefined): void;
  renderTimelineMarkers(article: HTMLElement, events: SteerEvent[] | null | undefined): void;
  isActive(): boolean;
  submitFromKeyboard(urgent?: boolean): void;
}

export interface TourInitData {
  hosting?: HostingState | null;
  knowledge_capabilities?: KnowledgeCapabilities | null;
  getView?: () => string;
  setView?: (name: string) => void;
}

export interface WorkspaceTourApi {
  init(data?: TourInitData | null): void;
  start(): void;
  stop(remember?: boolean): void;
  maybeStart(): void;
  readonly open: boolean;
}

export interface StudyBudgetOpenOptions {
  campaign: string;
  budget: StudyBudgetControl;
  request?: StudyBudgetRequest;
  readonly?: boolean;
  submit: (payload: {
    campaign: string;
    hours: number;
    reason: string;
    request_key: string;
    expected_deadline: number;
    request_id?: string;
  }) => Promise<unknown>;
  submitLimits?: (payload: {
    campaign: string;
    limits: StudyOperatingLimits;
    reason: string;
  }) => Promise<unknown>;
  onSaved: (result?: unknown) => Promise<void> | void;
  onLimitsSaved?: () => Promise<void> | void;
}

export interface StudyBudgetApi {
  open(options: StudyBudgetOpenOptions): void;
  render(container: HTMLElement, options: StudyBudgetOpenOptions): void;
}

export interface StudyNavigationWorkspaceOptions {
  space?: string | null;
  [key: string]: string | number | boolean | null | undefined;
}

export interface StudyNavigationRenderOptions {
  project?: string | null;
  campaign?: string | null;
  page?: "conversation" | "study" | "evidence" | string;
  title?: string;
  space?: string | null;
}

export interface StudyNavigationApi {
  workspace(
    project: string,
    campaign?: string | null,
    view?: string,
    options?: StudyNavigationWorkspaceOptions,
  ): string;
  evidence(campaign: string): string;
  selected(project: WorkspaceProject | null | undefined, requested?: string | null): string | null;
  render(container: HTMLElement, options: StudyNavigationRenderOptions): void;
}

export interface FileExtensionSpec {
  id: string;
  pluginId?: string;
  match?: (file: unknown, runtimeCtx: unknown) => boolean;
  [key: string]: unknown;
}

export interface WorkspacePluginsApi {
  init(options?: unknown): void;
  refresh(nextCtx?: unknown): void;
  isEnabled(pluginId?: string | null): boolean;
  setEnabled(pluginId: string, enabled: boolean, options?: { silent?: boolean }): void;
  onChange(fn: (pluginId: string, enabled: boolean) => void): () => boolean;
  registerFileExtension(spec: FileExtensionSpec): void;
  getFileExtensions(file: unknown, runtimeCtx?: unknown): FileExtensionSpec[];
}

export type WorkspaceUrlFn = (path: string, space?: string | null) => string;

export interface WorkspaceFilesBridge {
  refreshPluginUI?: () => void;
  open?: (...args: unknown[]) => unknown;
}

export interface WorkspaceRefsBridge {
  tryHandleSlashCommand?: () => boolean;
}

declare global {
  interface Window {
    SimjectureMessages: Record<string, Record<string, string>>;
    SimjectureLanguages: Record<string, string>;
    SimjectureMessagesReady: Promise<void>;
    SimjectureI18n: SimjectureI18nApi;
    SimjectureMarkdown: SimjectureMarkdownApi;
    WorkspaceTheme: WorkspaceThemeApi;
    WorkspacePanels: WorkspacePanelsApi;
    WorkspaceRich: WorkspaceRichApi;
    WorkspaceComposer: WorkspaceComposerApi;
    WorkspaceSteering: WorkspaceSteeringApi;
    WorkspaceTour: WorkspaceTourApi;
    StudyBudget: StudyBudgetApi;
    StudyNavigation: StudyNavigationApi;
    WorkspacePlugins: WorkspacePluginsApi;
    WorkspaceFiles?: WorkspaceFilesBridge;
    WorkspaceRefs?: WorkspaceRefsBridge;
    workspaceURL?: WorkspaceUrlFn;
    view?: (name: string) => void;
    state?: { view?: string; [key: string]: unknown };
  }

  var SimjectureMessages: Record<string, Record<string, string>>;
  var SimjectureLanguages: Record<string, string>;
  var SimjectureMessagesReady: Promise<void>;
  var SimjectureI18n: SimjectureI18nApi;
  var SimjectureMarkdown: SimjectureMarkdownApi;
  var WorkspaceTheme: WorkspaceThemeApi;
  var WorkspacePanels: WorkspacePanelsApi;
  var WorkspaceRich: WorkspaceRichApi;
  var WorkspaceComposer: WorkspaceComposerApi;
  var WorkspaceSteering: WorkspaceSteeringApi;
  var WorkspaceTour: WorkspaceTourApi;
  var StudyBudget: StudyBudgetApi;
  var StudyNavigation: StudyNavigationApi;
  var WorkspacePlugins: WorkspacePluginsApi;
  var workspaceURL: WorkspaceUrlFn | undefined;
}
