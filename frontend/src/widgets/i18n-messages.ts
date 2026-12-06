/* Both servers supply the complete English catalog in this loader's final argument. */

type CatalogEntry = [string, string];

function filterValidEntries(source: unknown): CatalogEntry[] {
  if (!source || typeof source !== "object" || Array.isArray(source)) {
    return [];
  }
  return Object.entries(source as Record<string, unknown>).filter(
    (entry): entry is CatalogEntry => typeof entry[1] === "string" && entry[1].length > 0,
  );
}

export function initI18nMessages(english: unknown): void {
  window.SimjectureMessages = Object.create(null);
  window.SimjectureLanguages = { en: "English" };

  window.SimjectureMessagesReady = (async () => {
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

    const seeded = filterValidEntries(english);
    if (seeded.length) {
      add("en", seeded);
    } else {
      add("en", await load("en"));
    }

    const languages = await load("manifest");
    const available = await Promise.all(
      languages.map(async ([locale, name]): Promise<CatalogEntry | null> => {
        if (locale !== "en") {
          const entries = await load(locale);
          if (!entries.length) return null;
          add(locale, entries);
        }
        return [locale, name];
      }),
    );

    const valid = available.filter((item): item is CatalogEntry => item !== null);
    Object.assign(window.SimjectureLanguages, Object.fromEntries(valid));
  })();
}
