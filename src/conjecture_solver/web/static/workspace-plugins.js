/* Lightweight file-viewer plugin registry for workspace extensions. */
"use strict";
window.WorkspacePlugins = (() => {
  let ctx = null;
  const enabledMap = new Map();
  const fileExtensions = [];
  const listeners = new Set();

  function isEnabled(pluginId) {
    if (!pluginId) return true;
    return enabledMap.has(pluginId) ? Boolean(enabledMap.get(pluginId)) : true;
  }

  function setEnabled(pluginId, enabled, { silent = false } = {}) {
    if (!pluginId) return;
    enabledMap.set(pluginId, Boolean(enabled));
    if (!silent) {
      refresh();
      for (const fn of listeners) {
        try { fn(pluginId, Boolean(enabled)); } catch {}
      }
    }
  }

  function onChange(fn) {
    if (typeof fn === "function") listeners.add(fn);
    return () => listeners.delete(fn);
  }

  function registerFileExtension(spec) {
    if (!spec?.id) return;
    const idx = fileExtensions.findIndex((e) => e.id === spec.id);
    if (idx >= 0) fileExtensions[idx] = spec;
    else fileExtensions.push(spec);
    if (ctx) refresh();
  }

  function getFileExtensions(file, runtimeCtx = ctx) {
    if (!file) return [];
    return fileExtensions.filter(
      (ext) => isEnabled(ext.pluginId) && (!ext.match || ext.match(file, runtimeCtx)),
    );
  }

  function refresh(nextCtx) {
    if (nextCtx) ctx = nextCtx;
    window.WorkspaceFiles?.refreshPluginUI?.();
  }

  function init(options) {
    ctx = options;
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
})();
