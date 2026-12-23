"use client";

import { AlertTriangle } from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { useI18n } from "./i18n-provider";

interface FailedQuery {
  error: Error | null;
  isFetching: boolean;
  refetch: () => Promise<unknown>;
}

export function QueryErrorState({ query }: { query: FailedQuery }) {
  const { t } = useI18n();
  return (
    <div className="p-4">
      <Alert variant="destructive">
        <AlertTriangle aria-hidden="true" />
        <AlertTitle>{t("common.loadFailed")}</AlertTitle>
        <AlertDescription className="min-w-0 break-words">
          {query.error?.message}
          <Button size="sm" variant="outline" disabled={query.isFetching} onClick={() => void query.refetch()}>
            {t(query.isFetching ? "common.loading" : "common.retry")}
          </Button>
        </AlertDescription>
      </Alert>
    </div>
  );
}
