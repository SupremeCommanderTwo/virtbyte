"use client";

import { Check, Globe } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { LOCALE_META, SUPPORTED_LOCALES } from "@/lib/i18n";
import { useI18n } from "./i18n-provider";

export function LanguageSwitcher({ compact = true }: { compact?: boolean }) {
  const { locale, explicitLocale, setLocale, t } = useI18n();
  const current = LOCALE_META[locale];

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size="sm"
          aria-label={t("header.languageLabel")}
          className="h-8 gap-1.5 px-2 text-xs font-medium text-muted-foreground hover:text-foreground"
        >
          <Globe className="size-3.5" aria-hidden="true" />
          <span>{compact ? current.code : current.nativeName}</span>
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-48">
        <DropdownMenuLabel className="text-xs font-medium text-muted-foreground">
          {t("header.languageLabel")}
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        {SUPPORTED_LOCALES.map((code) => {
          const info = LOCALE_META[code];
          const active = locale === code;
          return (
            <DropdownMenuItem
              key={code}
              onClick={() => setLocale(code)}
              className="flex items-center justify-between gap-2"
            >
              <span className="flex items-center gap-2">
                <span className="w-6 font-mono text-[11px] font-semibold text-muted-foreground">
                  {info.code}
                </span>
                <span>{info.nativeName}</span>
              </span>
              {active ? <Check className="size-3.5 text-primary" aria-hidden="true" /> : null}
            </DropdownMenuItem>
          );
        })}
        {explicitLocale !== null ? (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuItem onClick={() => setLocale(null)} className="text-xs text-muted-foreground">
              {t("header.autoLanguage")}
            </DropdownMenuItem>
          </>
        ) : null}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
