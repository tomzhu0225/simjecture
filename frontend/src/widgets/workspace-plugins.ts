import type { FileExtensionSpec, WorkspacePluginsApi } from "../../types/window-bridge.d.ts";

/* Lightweight file-viewer plugin registry for workspace extensions. */
// i18n-technical-start: workspace plugin registry implementation
export function createWorkspacePlugins(): WorkspacePluginsApi {
  let ctx: unknown = null;
  const enabledMap = new Map<string, boolean>();
  const fileExtensions: FileExtensionSpec[] = [];
  const listeners = new Set<(pluginId: string, enabled: boolean) => void>();

  function isEnabled(pluginId?: string | null): boolean {
    if (!pluginId) return true;
    return enabledMap.has(pluginId) ? Boolean(enabledMap.get(pluginId)) : true;
  }

  function setEnabled(
    pluginId: string,
    enabled: boolean,
    options: { silent?: boolean } = {},
  ): void {
    if (!pluginId) return;
    const next = Boolean(enabled);
    const hadKey = enabledMap.has(pluginId);
    const prev = hadKey ? Boolean(enabledMap.get(pluginId)) : true;
    enabledMap.set(pluginId, next);
    if (hadKey && prev === next) return;
    if (!options.silent) {
      refresh();
      for (const fn of listeners) {
        try {
          fn(pluginId, next);
        } catch (error) {
          console.warn("WorkspacePlugins listener error:", error);
        }
      }
    }
  }

  function onChange(fn: (pluginId: string, enabled: boolean) => void): () => boolean {
    if (typeof fn === "function") listeners.add(fn);
    return () => listeners.delete(fn);
  }

  function registerFileExtension(spec: FileExtensionSpec): void {
    if (!spec?.id) return;
    const idx = fileExtensions.findIndex((e) => e.id === spec.id);
    if (idx >= 0) fileExtensions[idx] = spec;
    else fileExtensions.push(spec);
    if (ctx) refresh();
  }

  function getFileExtensions(file: unknown, runtimeCtx: unknown = ctx): FileExtensionSpec[] {
    if (!file) return [];
    return fileExtensions.filter((ext) => {
      if (!isEnabled(ext.pluginId)) return false;
      if (!ext.match) return true;
      try {
        return Boolean(ext.match(file, runtimeCtx));
      } catch (error) {
        console.warn("WorkspacePlugins match error:", ext.id, error);
        return false;
      }
    });
  }

  function refresh(nextCtx?: unknown): void {
    if (nextCtx) ctx = nextCtx;
    window.WorkspaceFiles?.refreshPluginUI?.();
  }

  function init(options?: unknown): void {
    ctx = options ?? null;
    refresh();
  }

  return {
    init,
    refresh,
    isEnabled,
    setEnabled,
    onChange,
    registerFileExtension,
    getFileExtensions,
  };
}
// i18n-technical-end
