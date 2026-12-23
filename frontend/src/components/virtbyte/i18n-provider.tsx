"use client";

import * as React from "react";
import {
  formatAbsolute,
  formatAge,
  formatBytes,
  formatDuration,
  formatGiB,
  formatMemory,
} from "@/lib/format";
import {
  LOCALE_STORAGE_KEY,
  detectBrowserLocale,
  isSupportedLocale,
  parseStoredLocale,
  translate,
  type Locale,
  type MessageKey,
  type TranslationParams,
} from "@/lib/i18n";
import { useSession, useUpdateLocale } from "@/queries/session";

interface I18nContextValue {
  locale: Locale;
  explicitLocale: Locale | null;
  setLocale: (next: Locale | null) => void;
  t: (key: MessageKey, params?: TranslationParams) => string;
  formatBytes: (bytes: number | null | undefined) => string;
  formatGiB: (gib: number) => string;
  formatMemory: (mib: number) => string;
  formatAge: (ts: number | string | null | undefined) => string;
  formatAbsolute: (ts: number | string | null | undefined) => string;
  formatDuration: (seconds: number | null | undefined) => string;
}

const I18nContext = React.createContext<I18nContextValue | null>(null);

const listeners = new Set<() => void>();

function subscribeLocaleStore(listener: () => void): () => void {
  listeners.add(listener);
  const onStorage = (event: StorageEvent) => {
    if (event.key === LOCALE_STORAGE_KEY) listener();
  };
  if (typeof window !== "undefined") {
    window.addEventListener("storage", onStorage);
  }
  return () => {
    listeners.delete(listener);
    if (typeof window !== "undefined") {
      window.removeEventListener("storage", onStorage);
    }
  };
}

function readStoredLocaleSnapshot(): Locale | null {
  if (typeof window === "undefined") return null;
  try {
    return parseStoredLocale(window.localStorage.getItem(LOCALE_STORAGE_KEY));
  } catch {
    return null;
  }
}

function writeStoredLocale(locale: Locale | null): void {
  if (typeof window === "undefined") return;
  try {
    if (locale === null) {
      window.localStorage.removeItem(LOCALE_STORAGE_KEY);
    } else {
      window.localStorage.setItem(LOCALE_STORAGE_KEY, locale);
    }
  } catch {
    // Ignore storage write errors.
  }
  for (const listener of listeners) {
    listener();
  }
}

const emptySubscribe = () => () => {};

export function I18nProvider({ children }: { children: React.ReactNode }) {
  const session = useSession();
  const updateLocale = useUpdateLocale();
  const mounted = React.useSyncExternalStore(emptySubscribe, () => true, () => false);
  const storedLocale = React.useSyncExternalStore(
    subscribeLocaleStore,
    readStoredLocaleSnapshot,
    () => null
  );

  const sessionLocale = isSupportedLocale(session.data?.locale) ? session.data.locale : null;
  const explicitLocale: Locale | null = storedLocale ?? sessionLocale;
  const locale: Locale = mounted ? (explicitLocale ?? detectBrowserLocale()) : "en";

  React.useEffect(() => {
    if (typeof document !== "undefined") {
      document.documentElement.lang = locale;
    }
  }, [locale]);

  const authenticated = session.data?.authenticated;
  const userId = session.data?.user_id ?? null;
  const setLocale = React.useCallback(
    (next: Locale | null) => {
      writeStoredLocale(next);
      if (authenticated) {
        updateLocale.mutate({ locale: next, userId });
      }
    },
    [authenticated, userId, updateLocale]
  );

  const t = React.useCallback(
    (key: MessageKey, params?: TranslationParams) => translate(locale, key, params),
    [locale]
  );

  const value = React.useMemo<I18nContextValue>(
    () => ({
      locale,
      explicitLocale,
      setLocale,
      t,
      formatBytes: (bytes) => formatBytes(bytes, locale),
      formatGiB: (gib) => formatGiB(gib, locale),
      formatMemory: (mib) => formatMemory(mib, locale),
      formatAge: (ts) => formatAge(ts, locale),
      formatAbsolute: (ts) => formatAbsolute(ts, locale),
      formatDuration: (seconds) => formatDuration(seconds, locale),
    }),
    [locale, explicitLocale, setLocale, t]
  );

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n(): I18nContextValue {
  const ctx = React.useContext(I18nContext);
  if (!ctx) {
    throw new Error("useI18n must be used inside I18nProvider");
  }
  return ctx;
}
