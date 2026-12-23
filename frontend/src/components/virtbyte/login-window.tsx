"use client";

import * as React from "react";
import { Loader2, LogIn, Shield } from "lucide-react";
import type { AuthProviderOption } from "@/api/types";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { useLocalSignIn } from "@/queries/session";
import { Field } from "./form-bits";
import { useI18n } from "./i18n-provider";
import { LanguageSwitcher } from "./language-switcher";

const PRESET_LABELS: Record<string, string> = {
  keycloak: "Keycloak",
  adfs: "AD FS",
  generic: "OIDC",
};

export function LoginWindow({
  mode,
  providers = [],
  sessionExpired = false,
}: {
  mode: string;
  providers?: AuthProviderOption[];
  sessionExpired?: boolean;
}) {
  const { t } = useI18n();
  const localSignIn = useLocalSignIn();
  const [username, setUsername] = React.useState("");
  const [password, setPassword] = React.useState("");

  const ssoOptions: AuthProviderOption[] =
    providers.length > 0
      ? providers
      : mode === "oidc"
        ? [{ id: "default", name: t("auth.singleSignOn"), preset: "generic", login_url: "/auth/login" }]
        : [];

  if (mode === "oidc") {
    return (
      <main className="vb-auth-screen relative flex min-h-screen items-center justify-center p-6">
        <div data-vb-shell="" className="absolute right-4 top-4 text-sidebar-foreground">
          <LanguageSwitcher />
        </div>
        <Card className="vb-auth-panel w-full max-w-sm">
          <CardHeader>
            <div className="flex items-center gap-3">
              <span className="vb-brand-mark" aria-hidden="true" />
              <CardTitle className="font-mono text-xl">Virtbyte</CardTitle>
            </div>
            <CardDescription>{t("auth.oidcSubtitle")}</CardDescription>
          </CardHeader>
          <CardContent className="space-y-2.5">
            {sessionExpired ? (
              <Alert variant="destructive" className="text-left">
                <AlertDescription>{t("auth.sessionExpired")}</AlertDescription>
              </Alert>
            ) : null}
            {ssoOptions.map((provider) => (
              <Button
                key={provider.id}
                asChild
                className="w-full justify-between"
                variant={provider.id === "default" ? "default" : "outline"}
              >
                <a href={provider.login_url}>
                  <span className="flex items-center gap-2">
                    <Shield className="size-4" aria-hidden="true" />
                    {t("auth.signInWith", { name: provider.name })}
                  </span>
                  {provider.preset !== "generic" ? (
                    <Badge variant="secondary" className="text-[10px]">
                      {PRESET_LABELS[provider.preset] ?? provider.preset}
                    </Badge>
                  ) : null}
                </a>
              </Button>
            ))}
          </CardContent>
        </Card>
      </main>
    );
  }

  return (
    <main className="vb-auth-screen relative flex min-h-screen items-center justify-center p-6">
      <div data-vb-shell="" className="absolute right-4 top-4 text-sidebar-foreground">
        <LanguageSwitcher />
      </div>
      <Card className="vb-auth-panel w-full max-w-sm">
        <CardHeader className="space-y-2">
          <span className="vb-brand-mark mb-1" aria-hidden="true" />
          <CardTitle className="text-xl">{t("auth.localTitle")}</CardTitle>
          <CardDescription>{t("auth.localSubtitle")}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          {ssoOptions.length > 0 ? (
            <div className="space-y-2">
              {ssoOptions.map((provider) => (
                <Button key={provider.id} asChild variant="outline" className="w-full justify-between">
                  <a href={provider.login_url}>
                    <span className="flex items-center gap-2">
                      <Shield className="size-4 text-primary" aria-hidden="true" />
                      {t("auth.signInWith", { name: provider.name })}
                    </span>
                    <Badge variant="secondary" className="text-[10px]">
                      {PRESET_LABELS[provider.preset] ?? "OIDC"}
                    </Badge>
                  </a>
                </Button>
              ))}
              <div className="relative py-1">
                <div className="absolute inset-0 flex items-center">
                  <span className="w-full border-t" />
                </div>
                <div className="relative flex justify-center text-[11px] uppercase tracking-wider">
                  <span className="bg-card px-2 text-muted-foreground">{t("auth.orPassword")}</span>
                </div>
              </div>
            </div>
          ) : null}

          <form
            className="space-y-4"
            onSubmit={(e) => {
              e.preventDefault();
              if (!username.trim() || !password) return;
              localSignIn.mutate({ username: username.trim(), password });
            }}
          >
            {localSignIn.isError ? (
              <Alert variant="destructive">
                <AlertDescription>{localSignIn.error.message}</AlertDescription>
              </Alert>
            ) : sessionExpired ? (
              <Alert variant="destructive">
                <AlertDescription>{t("auth.sessionExpired")}</AlertDescription>
              </Alert>
            ) : null}

            <Field label={t("auth.usernameOrEmail")} htmlFor="login-username" required>
              <Input
                id="login-username"
                autoComplete="username"
                autoFocus
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                placeholder="admin"
              />
            </Field>

            <Field label={t("auth.password")} htmlFor="login-password" required>
              <Input
                id="login-password"
                type="password"
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="••••••••"
              />
            </Field>

            <Button
              type="submit"
              className="w-full gap-2"
              disabled={!username.trim() || !password || localSignIn.isPending}
            >
              {localSignIn.isPending ? (
                <Loader2 className="size-4 animate-spin" aria-hidden="true" />
              ) : (
                <LogIn className="size-4" aria-hidden="true" />
              )}
              {t("auth.signIn")}
            </Button>
          </form>
        </CardContent>
      </Card>
    </main>
  );
}
