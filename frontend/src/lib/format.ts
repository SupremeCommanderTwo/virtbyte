import { format, formatDistanceToNowStrict } from "date-fns";
import { de, enUS, es, ru, zhCN, type Locale as DateFnsLocale } from "date-fns/locale";
import { translate, type Locale } from "./i18n";

const DATE_FNS_LOCALES: Record<Locale, DateFnsLocale> = {
  en: enUS,
  ru,
  de,
  es,
  zh: zhCN,
};

const UNIT_KEYS = ["units.b", "units.kib", "units.mib", "units.gib", "units.tib"] as const;

/** Format a byte count with binary units. */
export function formatBytes(bytes: number | null | undefined, locale: Locale = "en"): string {
  if (bytes == null) return "—";
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < UNIT_KEYS.length - 1) {
    value /= 1024;
    unit += 1;
  }
  const formatted = new Intl.NumberFormat(locale, {
    minimumFractionDigits: unit === 0 ? 0 : 1,
    maximumFractionDigits: unit === 0 ? 0 : 1,
  }).format(value);
  return `${formatted} ${translate(locale, UNIT_KEYS[unit])}`;
}

/** Format GiB values for compact display, e.g. 7.9 GiB, 1.8 TiB. */
export function formatGiB(gib: number, locale: Locale = "en"): string {
  if (gib >= 1024) {
    const tib = gib / 1024;
    const rounded = tib >= 10 ? Math.round(tib) : Number(tib.toFixed(1));
    return `${rounded} ${translate(locale, "units.tib")}`;
  }
  const value = Number.isInteger(gib) ? gib : Number(gib.toFixed(1));
  return `${value} ${translate(locale, "units.gib")}`;
}

/** Format MiB memory values, e.g. 512 MiB, 4.0 GiB. */
export function formatMemory(mib: number, locale: Locale = "en"): string {
  if (mib >= 1024) {
    const gib = mib / 1024;
    const value = Number.isInteger(gib) ? gib : Number(gib.toFixed(1));
    return `${value} ${translate(locale, "units.gib")}`;
  }
  return `${mib} ${translate(locale, "units.mib")}`;
}

/** Show how long ago a millisecond timestamp or ISO string was. */
export function formatAge(ts: number | string | null | undefined, locale: Locale = "en"): string {
  if (ts == null) return translate(locale, "units.never");
  try {
    return formatDistanceToNowStrict(new Date(ts), {
      addSuffix: true,
      locale: DATE_FNS_LOCALES[locale],
    });
  } catch {
    return translate(locale, "units.unknown");
  }
}

/** Absolute local timestamp like "Nov 17, 14:32:05". */
export function formatAbsolute(ts: number | string | null | undefined, locale: Locale = "en"): string {
  if (ts == null) return translate(locale, "units.unknown");
  try {
    return format(new Date(ts), "PP HH:mm:ss", { locale: DATE_FNS_LOCALES[locale] });
  } catch {
    return translate(locale, "units.unknown");
  }
}

/** Percentage clamped to 0-100. */
export function pct(value: number, total: number): number {
  if (total <= 0) return 0;
  return Math.min(100, Math.max(0, (value / total) * 100));
}

const UUID_RE = /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;

export function isValidUuid(value: string): boolean {
  return UUID_RE.test(value.trim());
}

/** Format an integer number of seconds into compact uptime like "3d 4h 12m". */
export function formatDuration(seconds: number | null | undefined, locale: Locale = "en"): string {
  if (seconds == null || !Number.isFinite(seconds)) return "—";
  const total = Math.max(0, Math.floor(seconds));
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const d = translate(locale, "units.daysShort");
  const h = translate(locale, "units.hoursShort");
  const m = translate(locale, "units.minutesShort");
  const s = translate(locale, "units.secondsShort");
  if (days > 0) return `${days}${d} ${hours}${h} ${minutes}${m}`;
  if (hours > 0) return `${hours}${h} ${minutes}${m}`;
  if (minutes > 0) return `${minutes}${m}`;
  return `${total}${s}`;
}
