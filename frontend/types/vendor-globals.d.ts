export interface MarkedOptions {
  async?: boolean;
  breaks?: boolean;
  gfm?: boolean;
  pedantic?: boolean;
  silent?: boolean;
}

export interface MarkedNamespace {
  parse(src: string, options: MarkedOptions & { async: false }): string;
  parse(src: string, options?: MarkedOptions): string | Promise<string>;
  parseInline(src: string, options: MarkedOptions & { async: false }): string;
  parseInline(src: string, options?: MarkedOptions): string | Promise<string>;
}

export interface DOMPurifyConfig {
  USE_PROFILES?: {
    html?: boolean;
    svg?: boolean;
    svgFilters?: boolean;
    mathMl?: boolean;
  };
  SANITIZE_NAMED_PROPS?: boolean;
  FORBID_TAGS?: string[];
  FORBID_ATTR?: string[];
  ALLOWED_TAGS?: string[];
  ALLOWED_ATTR?: string[];
  RETURN_DOM?: boolean;
  RETURN_DOM_FRAGMENT?: boolean;
}

export interface DOMPurifyNamespace {
  readonly isSupported: boolean;
  sanitize(dirty: string | Node, cfg: DOMPurifyConfig & { RETURN_DOM_FRAGMENT: true }): DocumentFragment;
  sanitize(dirty: string | Node, cfg: DOMPurifyConfig & { RETURN_DOM: true }): HTMLElement;
  sanitize(dirty: string | Node, cfg?: DOMPurifyConfig): string;
  addHook(hookName: string, cb: (...args: unknown[]) => unknown): void;
  removeAllHooks(): void;
}

export interface KatexDelimiter {
  left: string;
  right: string;
  display: boolean;
}

export interface KatexOptions {
  displayMode?: boolean;
  output?: "html" | "mathml" | "htmlAndMathml";
  strict?: boolean | "ignore" | "warn" | "error" | ((...args: unknown[]) => unknown);
  throwOnError?: boolean;
  trust?: boolean | ((context: unknown) => boolean);
  macros?: Record<string, string>;
}

export interface KatexAutoRenderOptions extends KatexOptions {
  delimiters?: KatexDelimiter[];
  ignoredTags?: string[];
  ignoredClasses?: string[];
  errorCallback?: (msg: string, err: Error) => void;
}

export interface KatexNamespace {
  readonly version: string;
  render(expression: string, element: HTMLElement, options?: KatexOptions): void;
  renderToString(expression: string, options?: KatexOptions): string;
}

export type RenderMathInElementFn = (
  elem: HTMLElement,
  options?: KatexAutoRenderOptions,
) => void;

export interface DagreGraphLabel {
  rankdir?: "TB" | "BT" | "LR" | "RL";
  align?: "UL" | "UR" | "DL" | "DR";
  nodesep?: number;
  edgesep?: number;
  ranksep?: number;
  marginx?: number;
  marginy?: number;
  width?: number;
  height?: number;
  [key: string]: unknown;
}

export interface DagreNodeData {
  x: number;
  y: number;
  width: number;
  height: number;
  [key: string]: unknown;
}

export interface DagreEdgeData {
  points?: Array<{ x: number; y: number }>;
  [key: string]: unknown;
}

export interface DagreGraph {
  setGraph(label: DagreGraphLabel): this;
  setDefaultEdgeLabel(factory: () => Record<string, unknown>): this;
  setNode(id: string, value: { width: number; height: number; [key: string]: unknown }): this;
  hasNode(id: string): boolean;
  setEdge(v: string, w: string, value?: Record<string, unknown>): this;
  node(id: string): DagreNodeData;
  nodes(): string[];
  edges(): Array<{ v: string; w: string }>;
  edge(v: string, w: string): DagreEdgeData;
  graph(): DagreGraphLabel;
}

export interface DagreNamespace {
  readonly version?: string;
  graphlib: {
    Graph: new (opts?: {
      directed?: boolean;
      multigraph?: boolean;
      compound?: boolean;
    }) => DagreGraph;
  };
  layout(graph: DagreGraph): void;
}

export interface HljsHighlightResult {
  value: string;
  language?: string;
  relevance?: number;
  illegal?: boolean;
}

export interface HljsNamespace {
  highlightElement(element: HTMLElement): void;
  highlight(code: string, options: { language: string; ignoreIllegals?: boolean }): HljsHighlightResult;
  highlightAuto(code: string, languageSubset?: string[]): HljsHighlightResult;
  getLanguage(name: string): unknown | undefined;
  listLanguages(): string[];
  configure(options: Record<string, unknown>): void;
}

declare global {
  interface Window {
    marked?: MarkedNamespace;
    DOMPurify?: DOMPurifyNamespace;
    katex?: KatexNamespace;
    renderMathInElement?: RenderMathInElementFn;
    dagre?: DagreNamespace;
    hljs?: HljsNamespace;
  }

  var marked: MarkedNamespace | undefined;
  var DOMPurify: DOMPurifyNamespace | undefined;
  var katex: KatexNamespace | undefined;
  var renderMathInElement: RenderMathInElementFn | undefined;
  var dagre: DagreNamespace | undefined;
  var hljs: HljsNamespace | undefined;
}
