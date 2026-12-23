"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { ChevronRight, FolderCog, PanelLeftClose, PanelLeftOpen, Plus, Search, X } from "lucide-react";
import type { Project } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { useClusters } from "@/queries/clusters";
import { useManagedVms, useTasks } from "@/queries/compute";
import { useNodes } from "@/queries/nodes";
import { useI18n } from "./i18n-provider";
import {
  NAV_GROUPS,
  flattenNavEntries,
  folderContainsSection,
  isNavFolder,
  type NavEntry,
  type NavFolder,
} from "./section-meta";
import type { SectionId } from "./types";

const NAV_STORAGE_KEY = "virtbyte-sidebar-folders";

interface SiteSidebarProps {
  active: SectionId;
  projectId: string;
  projects: Project[];
  admin: boolean;
  collapsed?: boolean;
  onToggleCollapsed?: () => void;
  onExpandSidebar?: () => void;
  onSelectProject: (projectId: string) => void;
  onNewProject: () => void;
  onNavigate: (section: SectionId) => void;
  className?: string;
}

function readStoredFolders(): Record<string, boolean> {
  if (typeof window === "undefined") return {};
  try {
    const raw = window.localStorage.getItem(NAV_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as unknown;
    return parsed && typeof parsed === "object" ? (parsed as Record<string, boolean>) : {};
  } catch {
    return {};
  }
}

function writeStoredFolders(next: Record<string, boolean>): void {
  try {
    window.localStorage.setItem(NAV_STORAGE_KEY, JSON.stringify(next));
  } catch {
    // Ignore storage write errors.
  }
}

export function SiteSidebar({
  active,
  projectId,
  projects,
  admin,
  collapsed = false,
  onToggleCollapsed,
  onExpandSidebar,
  onSelectProject,
  onNewProject,
  onNavigate,
  className,
}: SiteSidebarProps) {
  const { t } = useI18n();
  const vms = useManagedVms(projectId);
  const tasks = useTasks(projectId);
  const clusters = useClusters({ enabled: admin });
  const nodes = useNodes(undefined, { enabled: admin });
  const [folderOverrides, setFolderOverrides] = React.useState<Record<string, boolean>>(() => readStoredFolders());
  const [menuQuery, setMenuQuery] = React.useState("");
  const searchInputRef = React.useRef<HTMLInputElement>(null);

  const normalizedQuery = menuQuery.trim().toLowerCase();
  const isFiltering = normalizedQuery.length > 0;

  const activeTaskCount = (tasks.data ?? []).filter(
    (task) => task.status === "PENDING" || task.status === "RUNNING" || task.status === "WAITING"
  ).length;

  const badgeCountFor = (id: SectionId): number => {
    if (id === "workloads") return vms.data?.length ?? 0;
    if (id === "tasks") return activeTaskCount;
    if (id === "clusters") return clusters.data?.length ?? 0;
    if (id === "nodes") return nodes.data?.length ?? 0;
    return 0;
  };

  const folderBadgeCount = (folder: NavFolder): number =>
    flattenNavEntries(folder.children)
      .filter((child) => !child.adminOnly || admin)
      .reduce((sum, child) => sum + badgeCountFor(child.id), 0);

  const isFolderOpen = (folder: NavFolder): boolean => {
    if (folder.key in folderOverrides) {
      return Boolean(folderOverrides[folder.key]);
    }
    return Boolean(folder.defaultOpen) || folderContainsSection(folder, active);
  };

  const toggleFolder = (folder: NavFolder) => {
    const nextOpen = !isFolderOpen(folder);
    setFolderOverrides((prev) => {
      const next = { ...prev, [folder.key]: nextOpen };
      writeStoredFolders(next);
      return next;
    });
  };

  const openFolderAndExpand = (folder: NavFolder) => {
    setFolderOverrides((prev) => {
      const next = { ...prev, [folder.key]: true };
      writeStoredFolders(next);
      return next;
    });
    onExpandSidebar?.();
  };

  const selectSection = (section: SectionId) => {
    setFolderOverrides((prev) => {
      let changed = false;
      const next = { ...prev };
      for (const group of NAV_GROUPS) {
        for (const entry of group.items) {
          if (isNavFolder(entry) && folderContainsSection(entry, section) && next[entry.key] === false) {
            next[entry.key] = true;
            changed = true;
          }
        }
      }
      if (changed) writeStoredFolders(next);
      return changed ? next : prev;
    });
    onNavigate(section);
  };

  const entryHasMatch = (entry: NavEntry): boolean => {
    if (entry.adminOnly && !admin) return false;
    if (!isFiltering) return true;
    if (t(entry.labelKey).toLowerCase().includes(normalizedQuery)) return true;
    return isNavFolder(entry) ? entry.children.some(entryHasMatch) : false;
  };

  const renderCollapsedEntry = (entry: NavEntry): React.ReactNode => {
    if (entry.adminOnly && !admin) return null;

    if (isNavFolder(entry)) {
      const visibleChildren = entry.children.filter((child) => !child.adminOnly || admin);
      if (visibleChildren.length === 0) return null;

      const hasActiveChild = folderContainsSection(entry, active);
      const summaryBadge = folderBadgeCount(entry);

      const entryLabel = t(entry.labelKey);

      return (
        <Tooltip key={entry.key}>
          <TooltipTrigger asChild>
            <button
              type="button"
              onClick={() => openFolderAndExpand(entry)}
              aria-label={entryLabel}
              className={cn(
                "vb-nav-item relative flex h-9 w-full items-center justify-center rounded-lg transition-colors focus-visible:outline-2 focus-visible:outline-ring",
                hasActiveChild
                  ? "vb-nav-selected"
                  : "text-muted-foreground hover:bg-accent hover:text-foreground"
              )}
            >
              <entry.icon className="size-4" aria-hidden="true" />
              {summaryBadge > 0 ? (
                <span className="absolute right-1.5 top-1.5 size-1.5 rounded-full bg-primary" aria-hidden="true" />
              ) : null}
            </button>
          </TooltipTrigger>
          <TooltipContent side="right">{entryLabel}</TooltipContent>
        </Tooltip>
      );
    }

    const isActive = active === entry.id;
    const badge = badgeCountFor(entry.id);
    const entryLabel = t(entry.labelKey);

    return (
      <Tooltip key={entry.id}>
        <TooltipTrigger asChild>
          <button
            type="button"
            onClick={() => selectSection(entry.id)}
            aria-current={isActive ? "page" : undefined}
            aria-label={entryLabel}
            className={cn(
              "vb-nav-item relative flex h-9 w-full items-center justify-center rounded-lg transition-colors focus-visible:outline-2 focus-visible:outline-ring",
              isActive
                ? "vb-nav-selected"
                : "text-muted-foreground hover:bg-accent hover:text-foreground"
            )}
          >
            <entry.icon className="size-4" aria-hidden="true" />
            {badge > 0 ? (
              <span className="absolute right-1.5 top-1.5 size-1.5 rounded-full bg-primary" aria-hidden="true" />
            ) : null}
          </button>
        </TooltipTrigger>
        <TooltipContent side="right">
          {entryLabel}
          {badge > 0 ? ` (${badge})` : ""}
        </TooltipContent>
      </Tooltip>
    );
  };

  const renderEntry = (entry: NavEntry, depth = 0, forceShow = false): React.ReactNode => {
    if (entry.adminOnly && !admin) return null;

    if (isNavFolder(entry)) {
      const folderLabel = t(entry.labelKey);
      const folderSelfMatch = isFiltering && folderLabel.toLowerCase().includes(normalizedQuery);
      const showAllChildren = forceShow || folderSelfMatch || !isFiltering;
      const visibleChildren = entry.children.filter(
        (child) => (!child.adminOnly || admin) && (showAllChildren || entryHasMatch(child))
      );
      if (visibleChildren.length === 0) return null;

      const open = isFiltering || isFolderOpen(entry);
      const hasActiveChild = folderContainsSection(entry, active);
      const summaryBadge = !open ? folderBadgeCount(entry) : 0;

      return (
        <div key={entry.key} className="space-y-0.5">
          <button
            type="button"
            onClick={() => toggleFolder(entry)}
            aria-expanded={open}
            className={cn(
              "vb-nav-item flex w-full items-center gap-2 rounded-md px-2.5 py-2 text-sm transition-colors focus-visible:outline-2 focus-visible:outline-ring",
              hasActiveChild && !open
                ? "vb-nav-selected font-medium"
                : hasActiveChild
                  ? "font-medium text-foreground hover:bg-accent"
                  : "text-muted-foreground hover:bg-accent hover:text-foreground"
            )}
          >
            <ChevronRight
              className={cn(
                "size-3.5 shrink-0 text-muted-foreground/70 transition-transform duration-150",
                open && "rotate-90"
              )}
              aria-hidden="true"
            />
            <entry.icon
              className={cn("size-4 shrink-0", hasActiveChild ? "text-primary" : "text-muted-foreground/80")}
              aria-hidden="true"
            />
            <span className="truncate">{folderLabel}</span>
            {summaryBadge > 0 ? (
              <span className="ml-auto rounded-sm bg-muted px-1.5 py-px text-[10px] font-semibold tabular-nums text-muted-foreground">
                {summaryBadge}
              </span>
            ) : null}
          </button>

          {open ? (
            <div className={cn("space-y-0.5 border-l border-sidebar-border/80 pl-2", depth === 0 ? "ml-4" : "ml-3")}>
              {visibleChildren.map((child) => renderEntry(child, depth + 1, showAllChildren))}
            </div>
          ) : null}
        </div>
      );
    }

    const entryLabel = t(entry.labelKey);
    if (isFiltering && !forceShow && !entryLabel.toLowerCase().includes(normalizedQuery)) {
      return null;
    }

    const isActive = active === entry.id;
    const badge = badgeCountFor(entry.id);

    return (
      <button
        key={entry.id}
        type="button"
        onClick={() => selectSection(entry.id)}
        aria-current={isActive ? "page" : undefined}
        className={cn(
          "vb-nav-item flex w-full items-center gap-2.5 rounded-md px-2.5 py-1.5 text-sm transition-colors focus-visible:outline-2 focus-visible:outline-ring",
          depth === 0 && "py-2",
          isActive
            ? "vb-nav-selected font-medium"
            : "text-muted-foreground hover:bg-accent hover:text-foreground"
        )}
      >
        <entry.icon
          className={cn("size-4 shrink-0", isActive ? "text-primary" : "text-muted-foreground/80")}
          aria-hidden="true"
        />
        <span className="truncate">{entryLabel}</span>
        {badge > 0 ? (
          <span
            className={cn(
              "ml-auto rounded-sm px-1.5 py-px text-[10px] font-semibold tabular-nums",
              isActive ? "bg-primary/15 text-primary" : "bg-muted text-muted-foreground"
            )}
          >
            {badge}
          </span>
        ) : null}
      </button>
    );
  };

  const visibleGroups = NAV_GROUPS.filter((group) => !group.adminOnly || admin);

  return (
    <aside
      data-vb-shell=""
      className={cn(
        "flex flex-col border-r border-sidebar-border bg-sidebar text-sidebar-foreground transition-[width] duration-150",
        collapsed ? "w-16" : "w-60",
        className
      )}
    >
      <TooltipProvider delayDuration={150}>
        <div className={cn("space-y-2 border-b border-sidebar-border", collapsed ? "p-2" : "p-3")}>
          {collapsed ? (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon"
                  className="w-full"
                  aria-label={t("header.expandSidebar")}
                  onClick={() => onToggleCollapsed?.()}
                >
                  <PanelLeftOpen className="size-4" aria-hidden="true" />
                </Button>
              </TooltipTrigger>
              <TooltipContent side="right">{t("header.expandSidebar")}</TooltipContent>
            </Tooltip>
          ) : (
            <>
              <div className="flex items-center justify-between px-1">
                <span className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-[0.1em] text-muted-foreground">
                  <FolderCog className="size-3.5" aria-hidden="true" />
                  {t("nav.project")}
                </span>
                <div className="flex items-center gap-1">
                  {admin ? (
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      className="h-6 gap-1 px-1.5 text-xs"
                      onClick={onNewProject}
                    >
                      <Plus className="size-3" aria-hidden="true" />
                      {t("common.create")}
                    </Button>
                  ) : null}
                  {onToggleCollapsed ? (
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon"
                      className="hidden h-6 w-6 text-muted-foreground lg:inline-flex"
                      aria-label={t("header.collapseSidebar")}
                      onClick={onToggleCollapsed}
                    >
                      <PanelLeftClose className="size-3.5" aria-hidden="true" />
                    </Button>
                  ) : null}
                </div>
              </div>
              {projects.length > 0 ? (
                <ResourceSelect
                  value={projectId}
                  onValueChange={onSelectProject}
                  className="w-full bg-card"
                  placeholder={t("nav.project")}
                  options={projects.map((project) => ({ value: project.id, label: project.name }))}
                />
              ) : (
                <p className="px-1 text-xs text-muted-foreground">{t("common.noResults")}</p>
              )}
            </>
          )}
        </div>
        {collapsed ? (
          <div className="border-b border-sidebar-border px-2 py-2.5">
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon"
                  className="w-full text-muted-foreground hover:text-foreground"
                  aria-label={t("nav.filterMenuPlaceholder")}
                  onClick={() => {
                    onExpandSidebar?.();
                    setTimeout(() => searchInputRef.current?.focus(), 30);
                  }}
                >
                  <Search className="size-4" aria-hidden="true" />
                </Button>
              </TooltipTrigger>
              <TooltipContent side="right">{t("nav.filterMenuPlaceholder")}</TooltipContent>
            </Tooltip>
          </div>
        ) : (
          <div className="border-b border-sidebar-border px-3 py-2.5">
            <div className="relative">
              <Search
                className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground"
                aria-hidden="true"
              />
              <Input
                ref={searchInputRef}
                value={menuQuery}
                onChange={(e) => setMenuQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Escape" && menuQuery) {
                    setMenuQuery("");
                  }
                }}
                placeholder={t("nav.filterMenuPlaceholder")}
                aria-label={t("nav.filterMenuPlaceholder")}
                className="h-8 bg-card pl-8 pr-7 text-xs"
              />
              {menuQuery ? (
                <button
                  type="button"
                  onClick={() => {
                    setMenuQuery("");
                    searchInputRef.current?.focus();
                  }}
                  aria-label={t("nav.clearFilter")}
                  className="absolute right-1.5 top-1/2 -translate-y-1/2 rounded p-0.5 text-muted-foreground hover:text-foreground"
                >
                  <X className="size-3.5" aria-hidden="true" />
                </button>
              ) : null}
            </div>
          </div>
        )}

        <nav
          aria-label="Sections"
          className={cn(
            "scrollbar-slim flex-1 overflow-y-auto",
            collapsed ? "space-y-3 px-2 py-4" : "space-y-5 px-3 py-4"
          )}
        >
          {(() => {
            const rendered = visibleGroups
              .map((group) => {
                if (collapsed) {
                  return (
                    <div key={group.labelKey} className="space-y-1">
                      <div className="mx-2 border-t border-sidebar-border/70 first:hidden" />
                      {group.items.map((item) => renderCollapsedEntry(item))}
                    </div>
                  );
                }

                const groupLabel = t(group.labelKey);
                const groupSelfMatch = isFiltering && groupLabel.toLowerCase().includes(normalizedQuery);
                const visibleItems = group.items.filter((item) => groupSelfMatch || entryHasMatch(item));
                if (visibleItems.length === 0) return null;

                return (
                  <div key={group.labelKey} className="space-y-1">
                    <p className="px-2.5 pb-1 text-[11px] font-semibold uppercase tracking-[0.12em] text-muted-foreground/80">
                      {groupLabel}
                    </p>
                    {visibleItems.map((item) => renderEntry(item, 0, groupSelfMatch))}
                  </div>
                );
              })
              .filter(Boolean);

            if (!collapsed && isFiltering && rendered.length === 0) {
              return (
                <p className="px-2.5 py-6 text-center text-xs text-muted-foreground">
                  {t("nav.noMenuMatch", { query: menuQuery.trim() })}
                </p>
              );
            }

            return rendered;
          })()}
        </nav>
      </TooltipProvider>
    </aside>
  );
}
