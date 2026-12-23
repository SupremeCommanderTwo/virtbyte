"use client";

import * as React from "react";
import { useTheme } from "next-themes";
import { Menu, Moon, PanelLeftClose, PanelLeftOpen, RefreshCw, RectangleHorizontal, Sun } from "lucide-react";
import {
  Breadcrumb,
  BreadcrumbItem,
  BreadcrumbLink,
  BreadcrumbList,
  BreadcrumbPage,
  BreadcrumbSeparator,
} from "@/components/ui/breadcrumb";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { SECTION_META } from "./section-meta";
import { useI18n } from "./i18n-provider";
import { LanguageSwitcher } from "./language-switcher";
import type { SectionId, Viewer } from "./types";
import { UserAvatarMenu } from "./user-avatar-menu";
import { useWorkspaceLayout } from "./workspace-layout";

export type { Viewer };

function BrandMark() {
  return <span className="vb-brand-mark" aria-hidden="true" />;
}

const emptySubscribe = () => () => {};

function ThemeToggle() {
  const { resolvedTheme, setTheme } = useTheme();
  const { t } = useI18n();
  const mounted = React.useSyncExternalStore(
    emptySubscribe,
    () => true,
    () => false
  );

  return (
    <Button
      variant="ghost"
      size="icon"
      aria-label={t("header.toggleTheme")}
      onClick={() => setTheme(resolvedTheme === "dark" ? "light" : "dark")}
    >
      {mounted && resolvedTheme === "dark" ? (
        <Sun className="size-4" aria-hidden="true" />
      ) : (
        <Moon className="size-4" aria-hidden="true" />
      )}
    </Button>
  );
}

interface SiteHeaderProps {
  section: SectionId;
  projectName?: string;
  projectRole?: string | null;
  viewer: Viewer;
  isRefreshing?: boolean;
  onRefresh?: () => void;
  onMenuClick: () => void;
  onHomeClick: () => void;
  onNavigate: (section: SectionId) => void;
}

export function SiteHeader({
  section,
  projectName,
  projectRole = null,
  viewer,
  isRefreshing = false,
  onRefresh,
  onMenuClick,
  onHomeClick,
  onNavigate,
}: SiteHeaderProps) {
  const meta = SECTION_META[section];
  const { t } = useI18n();
  const { fullWidth, sidebarCollapsed, toggleFullWidth, toggleSidebarCollapsed } = useWorkspaceLayout();

  return (
    <header data-vb-shell="" className="fixed inset-x-0 top-0 z-50 h-14 border-b border-sidebar-border bg-sidebar text-sidebar-foreground">
      <div className="flex h-full items-center gap-2 px-3 sm:gap-3 sm:px-5">
        <Button variant="ghost" size="icon" className="lg:hidden" aria-label={t("header.openNavigation")} onClick={onMenuClick}>
          <Menu className="size-5" aria-hidden="true" />
        </Button>

        <Button
          variant="ghost"
          size="icon"
          className="hidden lg:inline-flex text-muted-foreground hover:text-foreground"
          aria-label={sidebarCollapsed ? t("header.expandSidebar") : t("header.collapseSidebar")}
          onClick={toggleSidebarCollapsed}
        >
          {sidebarCollapsed ? (
            <PanelLeftOpen className="size-4" aria-hidden="true" />
          ) : (
            <PanelLeftClose className="size-4" aria-hidden="true" />
          )}
        </Button>

        <button
          type="button"
          onClick={onHomeClick}
          className="flex shrink-0 items-center gap-2 rounded-md focus-visible:outline-2 focus-visible:outline-ring"
          aria-label={t("coreUi.header.homeAria")}
        >
          <BrandMark />
          <span className="hidden font-mono text-[16px] font-semibold tracking-tight sm:inline">Virtbyte</span>
        </button>

        <div className="hidden h-5 w-px bg-border sm:block" aria-hidden="true" />

        <Breadcrumb className="hidden min-w-0 overflow-hidden md:block">
          <BreadcrumbList>
            <BreadcrumbItem>
              <BreadcrumbLink
                href="/"
                onClick={(event) => {
                  event.preventDefault();
                  onHomeClick();
                }}
                className="text-muted-foreground"
              >
                {meta.adminOnly ? t("nav.groups.platform") : projectName ?? t("header.appTitleSuffix")}
              </BreadcrumbLink>
            </BreadcrumbItem>
            <BreadcrumbSeparator />
            <BreadcrumbItem>
              <BreadcrumbPage className="truncate font-medium">{t(meta.labelKey)}</BreadcrumbPage>
            </BreadcrumbItem>
          </BreadcrumbList>
        </Breadcrumb>

        <div className="ml-auto flex shrink-0 items-center gap-1 sm:gap-2">
          <Badge
            variant="outline"
            className="hidden gap-1.5 rounded-sm border-sidebar-border bg-sidebar-accent px-2 py-0.5 text-[11px] font-medium text-sidebar-foreground lg:inline-flex"
          >
            <span className="size-1.5 rounded-[1px] bg-primary" aria-hidden="true" />
            {viewer.mode === "oidc" ? "OIDC" : t("header.localBadge")} ·{" "}
            {viewer.admin ? t("header.platformAdmin") : projectRole || t("header.projectMember")}
          </Badge>

          <TooltipProvider delayDuration={200}>
            {onRefresh ? (
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={onRefresh}
                    disabled={isRefreshing}
                    aria-label={t("common.refresh")}
                    className="h-8 gap-1.5 px-2.5 text-muted-foreground hover:text-foreground"
                  >
                    <RefreshCw
                      className={isRefreshing ? "size-3.5 animate-spin text-primary" : "size-3.5"}
                      aria-hidden="true"
                    />
                    <span className="hidden sm:inline text-xs font-medium">{t("common.refresh")}</span>
                  </Button>
                </TooltipTrigger>
                <TooltipContent>{t("header.refreshTitle")}</TooltipContent>
              </Tooltip>
            ) : null}
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={toggleFullWidth}
                  aria-label={fullWidth ? t("header.fullWidthRestore") : t("header.fullWidthExpand")}
                  className="hidden sm:inline-flex h-8 gap-1.5 px-2.5 text-muted-foreground hover:text-foreground"
                >
                  <RectangleHorizontal className="size-3.5" aria-hidden="true" />
                  <span className="hidden md:inline text-xs font-medium">
                    {fullWidth ? t("header.fullWidthExpand") : t("header.fullWidthRestore")}
                  </span>
                </Button>
              </TooltipTrigger>
              <TooltipContent>
                {fullWidth ? t("header.fullWidthRestore") : t("header.fullWidthExpand")}
              </TooltipContent>
            </Tooltip>
            <LanguageSwitcher />
            <Tooltip>
              <TooltipTrigger asChild>
                <ThemeToggle />
              </TooltipTrigger>
              <TooltipContent>{t("header.toggleTheme")}</TooltipContent>
            </Tooltip>
          </TooltipProvider>
          <UserAvatarMenu viewer={viewer} onNavigate={onNavigate} />
        </div>
      </div>
    </header>
  );
}
