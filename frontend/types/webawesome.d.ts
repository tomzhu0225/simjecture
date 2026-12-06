export interface WebAwesomeElement extends HTMLElement {
  readonly updateComplete: Promise<boolean>;
  dir: string;
  lang: string;
  didSSR: boolean;
}

export interface WaSplitPanelElement extends WebAwesomeElement {
  position: number;
  positionInPixels: number;
  orientation: "horizontal" | "vertical";
  disabled: boolean;
  primary?: "start" | "end";
  snap?: string;
  snapThreshold: number;
}

export interface WaTabGroupEvent extends Event {
  readonly detail: {
    name: string;
  };
}

export interface WaTabGroupElement extends WebAwesomeElement {
  active: string;
  placement: "top" | "bottom" | "start" | "end";
  activation: "auto" | "manual";
  withoutScrollControls: boolean;
  readonly nav: HTMLElement | null;
}

export interface WaTabElement extends WebAwesomeElement {
  panel: string;
  active: boolean;
  disabled: boolean;
  tabIndex: number;
}

export interface WaTabPanelElement extends WebAwesomeElement {
  name: string;
  active: boolean;
}

export interface WaSpinnerElement extends WebAwesomeElement {}

declare global {
  interface HTMLElementTagNameMap {
    "wa-split-panel": WaSplitPanelElement;
    "wa-tab-group": WaTabGroupElement;
    "wa-tab": WaTabElement;
    "wa-tab-panel": WaTabPanelElement;
    "wa-spinner": WaSpinnerElement;
  }

  interface HTMLElementEventMap {
    "wa-reposition": Event;
    "wa-tab-show": WaTabGroupEvent;
    "wa-tab-hide": WaTabGroupEvent;
  }
}

declare module "./vendor/webawesome-3.14.0/components/split-panel/split-panel.js" {}
declare module "./vendor/webawesome-3.14.0/components/tab-group/tab-group.js" {}
declare module "./vendor/webawesome-3.14.0/components/tab/tab.js" {}
declare module "./vendor/webawesome-3.14.0/components/tab-panel/tab-panel.js" {}
declare module "./vendor/webawesome-3.14.0/components/spinner/spinner.js" {}
