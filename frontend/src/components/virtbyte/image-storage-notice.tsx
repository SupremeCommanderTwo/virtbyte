"use client";

import { AlertTriangle, ArrowRight } from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ToastAction } from "@/components/ui/toast";
import { translate, type Locale } from "@/lib/i18n";
import { useImageStorageStatus } from "@/queries/storage-ops";
import { useI18n } from "./i18n-provider";
import type { SectionId } from "./types";

function isImageStorageMissingError(error: unknown): boolean {
  const message = error instanceof Error ? error.message : String(error ?? "");
  return message.toLowerCase().includes("image storage");
}

export function imageStorageToastAction(
  error: unknown,
  {
    admin,
    onNavigate,
    onBeforeNavigate,
    locale = "en",
  }: {
    admin: boolean;
    onNavigate?: (section: SectionId) => void;
    onBeforeNavigate?: () => void;
    locale?: Locale;
  }
) {
  if (!admin || !onNavigate || !isImageStorageMissingError(error)) return undefined;
  return (
    <ToastAction
      altText={translate(locale, "coreUi.imageStorage.configure")}
      onClick={() => {
        onBeforeNavigate?.();
        onNavigate("storage");
      }}
    >
      {translate(locale, "coreUi.imageStorage.configureAction")}
    </ToastAction>
  );
}

export function ImageStorageNotice({
  admin,
  onNavigate,
  onBeforeNavigate,
}: {
  admin: boolean;
  onNavigate?: (section: SectionId) => void;
  onBeforeNavigate?: () => void;
}) {
  const { t } = useI18n();
  const statusQuery = useImageStorageStatus();
  const data = statusQuery.data;
  if (!data || data.configured || data.pool_storage_ready) return null;

  return (
    <Alert variant="destructive">
      <AlertTriangle className="size-4" aria-hidden="true" />
      <AlertTitle className="flex flex-wrap items-center justify-between gap-2 text-xs font-semibold">
        <span>{t("coreUi.imageStorage.notConfigured")}</span>
        {admin && onNavigate ? (
          <Button
            type="button"
            size="sm"
            variant="outline"
            className="h-7 gap-1 border-destructive/40 bg-background text-xs text-destructive hover:bg-destructive/10"
            onClick={() => {
              onBeforeNavigate?.();
              onNavigate("storage");
            }}
          >
            {t("coreUi.imageStorage.configure")}
            <ArrowRight className="size-3.5" aria-hidden="true" />
          </Button>
        ) : null}
      </AlertTitle>
      <AlertDescription className="text-xs">
        {admin ? t("coreUi.imageStorage.adminHint") : t("coreUi.imageStorage.memberHint")}
      </AlertDescription>
    </Alert>
  );
}
