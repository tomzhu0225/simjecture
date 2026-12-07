export interface ToolCategoryGroup<T> {
  category: string;
  items: T[];
}

export interface CategoryDividerElement {
  hidden: boolean;
  dataset: { toolCategoryHeader?: string };
  classList: { toggle(token: string, force?: boolean): boolean | void };
  querySelector<T extends Element = Element>(selector: string): T | null;
}

export interface CategoryDividerContainer {
  querySelectorAll<T extends Element = Element>(selector: string): Iterable<T>;
}

// i18n-technical-start: canonical category keys localized via SimjectureI18n.label()
export const TOOL_CATEGORY_ORDER: readonly string[] = [
  "Plasma & fusion",
  "Fluids & MHD",
  "Materials & radiation",
  "CAD & simulation",
  "Analysis & data",
  "Workflow assistance",
  "Connected tools",
];
// i18n-technical-end

export function compareToolCategories(a: string, b: string): number {
  const indexA = TOOL_CATEGORY_ORDER.indexOf(a);
  const indexB = TOOL_CATEGORY_ORDER.indexOf(b);
  if (indexA !== -1 || indexB !== -1) {
    if (indexA === -1) return 1;
    if (indexB === -1) return -1;
    return indexA - indexB;
  }
  return a.localeCompare(b);
}

export function groupToolsByCategory<T>(
  items: readonly T[],
  categoryOf: (item: T) => string,
): ToolCategoryGroup<T>[] {
  const buckets = new Map<string, T[]>();
  for (const item of items) {
    const category = categoryOf(item);
    let list = buckets.get(category);
    if (!list) {
      list = [];
      buckets.set(category, list);
    }
    list.push(item);
  }
  return Array.from(buckets.keys())
    .sort(compareToolCategories)
    .map((category) => ({ category, items: buckets.get(category)! }));
}

export function syncCategoryDividers(
  grid: CategoryDividerContainer,
  categoryCounts: ReadonlyMap<string, number>,
  setBadgeCount: (badge: HTMLElement, count: number) => void,
): void {
  let firstVisible = true;
  for (const divider of grid.querySelectorAll(".tool-category-divider") as Iterable<CategoryDividerElement>) {
    const category = divider.dataset.toolCategoryHeader || "";
    const visibleCount = categoryCounts.get(category) || 0;
    const isVisible = visibleCount > 0;
    divider.hidden = !isVisible;
    divider.classList.toggle("is-first-visible", isVisible && firstVisible);
    if (isVisible) firstVisible = false;
    const badge = divider.querySelector<HTMLElement>(".tool-category-count");
    if (badge) setBadgeCount(badge, visibleCount);
  }
}
