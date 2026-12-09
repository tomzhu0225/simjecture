/* Both servers supply the complete English catalog in this loader's final argument. */

type CatalogEntry = [string, string];

const STORAGE_KEY = "simjecture-language";
const DEFAULT_LANGUAGES: Readonly<Record<string, string>> = {
  en: "English",
  "zh-CN": "简体中文",
};

declare global {
  interface Window {
    SimjectureLoadLocale?: (locale: string) => Promise<boolean>;
    SimjectureLocaleLoaded?: (locale: string) => boolean;
  }
  var SimjectureLoadLocale: ((locale: string) => Promise<boolean>) | undefined;
  var SimjectureLocaleLoaded: ((locale: string) => boolean) | undefined;
}

function filterValidEntries(source: unknown): CatalogEntry[] {
  if (!source || typeof source !== "object" || Array.isArray(source)) {
    return [];
  }
  return Object.entries(source as Record<string, unknown>).filter(
    (entry): entry is CatalogEntry => typeof entry[1] === "string" && entry[1].length > 0,
  );
}

function readDefaultLanguage(): string {
  try {
    if (typeof document === "undefined" || typeof document.querySelector !== "function") {
      return "en";
    }
    const meta = document.querySelector('meta[name="simjecture-default-language"]');
    const value = meta?.getAttribute?.("content")?.trim();
    return typeof value === "string" && value.length > 0 ? value : "en";
  } catch {
    return "en";
  }
}

function readPreferredLanguage(): string {
  try {
    const saved =
      typeof localStorage !== "undefined" ? localStorage.getItem(STORAGE_KEY) : null;
    if (typeof saved === "string" && saved.length > 0) return saved;
  } catch {
    // Storage may be unavailable.
  }
  return readDefaultLanguage();
}

function replaceLanguages(next: Record<string, string>): void {
  for (const key of Object.keys(window.SimjectureLanguages)) {
    if (!Object.hasOwn(next, key)) {
      delete window.SimjectureLanguages[key];
    }
  }
  Object.assign(window.SimjectureLanguages, next);
}

export function initI18nMessages(english: unknown): void {
  window.SimjectureMessages = Object.create(null);
  window.SimjectureLanguages = { ...DEFAULT_LANGUAGES };

  const loadedLocales = new Set<string>();
  const inflightLocales = new Map<string, Promise<boolean>>();
  let manifestEntries: CatalogEntry[] | null = null;
  let manifestPromise: Promise<CatalogEntry[] | null> | null = null;

  async function load(name: string): Promise<CatalogEntry[]> {
    try {
      const response = await fetch(`/assets/language/${encodeURIComponent(name)}.json`);
      if (!response.ok) {
        throw new Error(`Unable to load interface language: ${name}`);
      }
      const copy: unknown = await response.json();
      if (!copy || typeof copy !== "object" || Array.isArray(copy)) {
        throw new TypeError(`Expected an interface language dictionary: ${name}`);
      }
      return filterValidEntries(copy);
    } catch (error) {
      console.warn(error);
      return [];
    }
  }

  function add(locale: string, entries: CatalogEntry[]): void {
    for (const [key, value] of entries) {
      (window.SimjectureMessages[key] ??= Object.create(null))[locale] = value;
    }
  }

  function notifyLanguagesUpdated(): void {
    if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
      try {
        window.dispatchEvent(new Event("simjecture-languages-updated"));
      } catch {
        // Ignore in minimal test environments without Event constructor.
      }
    }
  }

  function ensureManifest(): Promise<CatalogEntry[] | null> {
    if (manifestEntries !== null) return Promise.resolve(manifestEntries);
    if (manifestPromise) return manifestPromise;
    manifestPromise = load("manifest")
      .then((entries) => {
        if (!entries.length) {
          replaceLanguages({ en: "English" });
          manifestPromise = null;
          notifyLanguagesUpdated();
          return null;
        }
        const next: Record<string, string> = { en: "English" };
        for (const [locale, label] of entries) {
          next[locale] = label;
        }
        replaceLanguages(next);
        manifestEntries = entries;
        notifyLanguagesUpdated();
        return entries;
      })
      .catch(() => {
        replaceLanguages({ en: "English" });
        manifestPromise = null;
        notifyLanguagesUpdated();
        return null;
      });
    return manifestPromise;
  }

  function ensureEnglish(): Promise<boolean> {
    if (loadedLocales.has("en")) return Promise.resolve(true);
    const existing = inflightLocales.get("en");
    if (existing) return existing;
    const task = load("en")
      .then((entries) => {
        if (!entries.length) return false;
        add("en", entries);
        loadedLocales.add("en");
        return true;
      })
      .finally(() => {
        inflightLocales.delete("en");
      });
    inflightLocales.set("en", task);
    return task;
  }

  function ensureLanguage(locale: string): Promise<boolean> {
    if (typeof locale !== "string" || !locale) return Promise.resolve(false);
    if (locale === "en") return ensureEnglish();
    if (loadedLocales.has(locale)) return Promise.resolve(true);
    const existing = inflightLocales.get(locale);
    if (existing) return existing;
    const known = Object.hasOwn(window.SimjectureLanguages, locale);
    const task = (async (): Promise<boolean> => {
      let manifest: CatalogEntry[] | null;
      let entries: CatalogEntry[];
      if (known) {
        [manifest, entries] = await Promise.all([ensureManifest(), load(locale)]);
        if (!manifest || !Object.hasOwn(window.SimjectureLanguages, locale)) return false;
      } else {
        manifest = await ensureManifest();
        if (!manifest || !Object.hasOwn(window.SimjectureLanguages, locale)) return false;
        entries = await load(locale);
      }
      if (!entries.length) {
        delete window.SimjectureLanguages[locale];
        return false;
      }
      add(locale, entries);
      loadedLocales.add(locale);
      return true;
    })().finally(() => {
      inflightLocales.delete(locale);
    });
    inflightLocales.set(locale, task);
    return task;
  }

  window.SimjectureLoadLocale = ensureLanguage;
  window.SimjectureLocaleLoaded = (locale: string): boolean => loadedLocales.has(locale);

  const seeded = filterValidEntries(english);
  if (seeded.length) {
    add("en", seeded);
    loadedLocales.add("en");
  }

  const preferred = readPreferredLanguage();
  if (seeded.length > 0 && preferred === "en") {
    window.SimjectureMessagesReady = Promise.resolve();
    // Refresh the tiny 49B manifest in the background without blocking startup
    // or downloading any non-English catalog JSON.
    void ensureManifest();
    return;
  }

  window.SimjectureMessagesReady = (async () => {
    const tasks: Promise<boolean>[] = [];
    if (!seeded.length) tasks.push(ensureEnglish());
    if (preferred !== "en") tasks.push(ensureLanguage(preferred));
    await Promise.all(tasks);
  })();
}
