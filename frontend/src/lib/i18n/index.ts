import { de } from "./locales/de";
import { en, type TranslationMessages } from "./locales/en";
import { es } from "./locales/es";
import { ru } from "./locales/ru";
import { zh } from "./locales/zh";
import {
  LOCALE_META,
  SUPPORTED_LOCALES,
  type DeepString,
  type DotPath,
  type Locale,
  type TranslationParams,
} from "./types";

export { LOCALE_META, SUPPORTED_LOCALES };
export type { Locale, TranslationParams };
export type MessageKey = DotPath<TranslationMessages>;

export const LOCALE_STORAGE_KEY = "virtbyte.locale";

const CATALOGS: Record<Locale, DeepString<TranslationMessages>> = {
  en,
  ru,
  de,
  es,
  zh,
};

export function isSupportedLocale(value: unknown): value is Locale {
  return typeof value === "string" && (SUPPORTED_LOCALES as readonly string[]).includes(value);
}

export function parseStoredLocale(raw: string | null | undefined): Locale | null {
  if (!raw) return null;
  const trimmed = raw.trim().toLowerCase();
  return isSupportedLocale(trimmed) ? trimmed : null;
}

export function detectBrowserLocale(languages?: readonly string[] | null): Locale {
  const candidates =
    languages && languages.length > 0
      ? languages
      : typeof navigator !== "undefined"
        ? navigator.languages?.length
          ? navigator.languages
          : [navigator.language]
        : [];

  for (const raw of candidates) {
    const base = raw.toLowerCase().split(/[-_]/)[0];
    if (isSupportedLocale(base)) {
      return base;
    }
  }
  return "en";
}

function lookupPath(tree: Record<string, unknown>, key: string): string | null {
  const parts = key.split(".");
  let current: unknown = tree;
  for (const part of parts) {
    if (current && typeof current === "object" && part in current) {
      current = (current as Record<string, unknown>)[part];
    } else {
      return null;
    }
  }
  return typeof current === "string" ? current : null;
}

export function translate(locale: Locale, key: MessageKey, params?: TranslationParams): string {
  const template =
    lookupPath(CATALOGS[locale] as unknown as Record<string, unknown>, key) ??
    lookupPath(CATALOGS.en as unknown as Record<string, unknown>, key) ??
    key;

  if (!params) return template;

  return template.replace(/\{(\w+)\}/g, (match, name: string) =>
    name in params ? String(params[name]) : match
  );
}
