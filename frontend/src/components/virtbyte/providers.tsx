"use client";

import * as React from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ThemeProvider } from "next-themes";
import { onAuthenticationRequired, setAuthRequiredNotice } from "@/api/client";
import { ApiError } from "@/api/errors";
import type { SessionView } from "@/api/types";
import { sessionKeys } from "@/queries/session";
import { BrowserMediaProvider } from "./browser-iso";
import { I18nProvider } from "./i18n-provider";

const useClientLayoutEffect = typeof window !== "undefined" ? React.useLayoutEffect : React.useEffect;

export function Providers({ children }: { children: React.ReactNode }) {
  const [queryClient] = React.useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            staleTime: 15_000,
            refetchOnWindowFocus: false,
            retry: (failureCount, error) => {
              if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
                return false;
              }
              return failureCount < 1;
            },
          },
        },
      })
  );

  useClientLayoutEffect(() => {
    return onAuthenticationRequired(() => {
      const current = queryClient.getQueryData<SessionView | undefined>(sessionKeys.current);
      const wasAuthenticated = Boolean(current?.authenticated);

      queryClient.setQueryData<SessionView | undefined>(sessionKeys.current, (prev) =>
        prev
          ? {
              ...prev,
              authenticated: false,
              csrf_token: null,
              user_id: null,
              username: null,
              email: null,
              avatar_url: null,
              display_name: null,
              platform_admin: false,
              project_roles: [],
            }
          : prev
      );

      if (wasAuthenticated) {
        setAuthRequiredNotice(true);
        void queryClient.cancelQueries({ predicate: (query) => query.queryKey[0] !== "session" });
        queryClient.removeQueries({ predicate: (query) => query.queryKey[0] !== "session" });
        void queryClient.invalidateQueries({ queryKey: sessionKeys.current, exact: true });
      } else if (!current) {
        void queryClient.invalidateQueries({ queryKey: sessionKeys.current, exact: true });
      }
    });
  }, [queryClient]);

  return (
    <QueryClientProvider client={queryClient}>
      <ThemeProvider attribute="class" defaultTheme="light" enableSystem={false}>
        <I18nProvider><BrowserMediaProvider>{children}</BrowserMediaProvider></I18nProvider>
      </ThemeProvider>
    </QueryClientProvider>
  );
}
