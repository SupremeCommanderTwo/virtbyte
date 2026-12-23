export const SUPPORTED_LOCALES = ["en", "ru", "de", "es", "zh"] as const;

export type Locale = (typeof SUPPORTED_LOCALES)[number];

interface LocaleInfo {
  code: string;
  nativeName: string;
  englishName: string;
}

export const LOCALE_META: Record<Locale, LocaleInfo> = {
  en: { code: "EN", nativeName: "English", englishName: "English" },
  ru: { code: "RU", nativeName: "Русский", englishName: "Russian" },
  de: { code: "DE", nativeName: "Deutsch", englishName: "German" },
  es: { code: "ES", nativeName: "Español", englishName: "Spanish" },
  zh: { code: "ZH", nativeName: "中文", englishName: "Chinese (Simplified)" },
};

export type DeepString<T> = {
  [K in keyof T]: T[K] extends string ? string : DeepString<T[K]>;
};

export type DotPath<T, Prefix extends string = ""> = T extends string
  ? Prefix
  : {
      [K in keyof T & string]: DotPath<T[K], Prefix extends "" ? K : `${Prefix}.${K}`>;
    }[keyof T & string];

export type TranslationParams = Record<string, string | number>;
