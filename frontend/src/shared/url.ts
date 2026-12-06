// i18n-technical-start: URL path and workspace query parameter helpers
export function activeSpace(search?: string): string {
  const raw = search ?? (typeof location !== "undefined" ? location.search : "");
  return new URLSearchParams(raw).get("workspace") || "personal";
}

export function workspaceURL(path: string, space?: string | null): string {
  const resolvedSpace =
    space === undefined
      ? typeof location !== "undefined"
        ? new URLSearchParams(location.search).get("workspace")
        : null
      : space;
  const origin =
    typeof location !== "undefined" && location.origin && location.origin !== "null"
      ? location.origin
      : "http://localhost";
  const url = new URL(path, origin);
  if (resolvedSpace && resolvedSpace !== "personal") {
    url.searchParams.set("workspace", resolvedSpace);
  }
  return url.pathname + url.search + url.hash;
}
// i18n-technical-end
