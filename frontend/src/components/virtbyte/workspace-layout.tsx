"use client";

import * as React from "react";

const STORAGE_WIDTH_KEY = "virtbyte-workspace-fullwidth";
const STORAGE_SIDEBAR_KEY = "virtbyte-sidebar-collapsed";

interface WorkspaceLayoutContextValue {
  fullWidth: boolean;
  sidebarCollapsed: boolean;
  setFullWidth: (value: boolean) => void;
  toggleFullWidth: () => void;
  toggleSidebarCollapsed: () => void;
  expandSidebar: () => void;
  maximizedLeftClass: string;
}

const DEFAULT_VALUE: WorkspaceLayoutContextValue = {
  fullWidth: true,
  sidebarCollapsed: false,
  setFullWidth: () => {},
  toggleFullWidth: () => {},
  toggleSidebarCollapsed: () => {},
  expandSidebar: () => {},
  maximizedLeftClass: "lg:left-60",
};

const WorkspaceLayoutContext = React.createContext<WorkspaceLayoutContextValue>(DEFAULT_VALUE);

function readBool(key: string, fallback: boolean): boolean {
  if (typeof window === "undefined") return fallback;
  try {
    const raw = window.localStorage.getItem(key);
    if (raw === "true") return true;
    if (raw === "false") return false;
    return fallback;
  } catch {
    return fallback;
  }
}

function writeBool(key: string, value: boolean): void {
  try {
    window.localStorage.setItem(key, String(value));
  } catch {
    // Ignore storage access errors.
  }
}

export function WorkspaceLayoutProvider({ children }: { children: React.ReactNode }) {
  const [fullWidth, setFullWidthState] = React.useState<boolean>(() => readBool(STORAGE_WIDTH_KEY, true));
  const [sidebarCollapsed, setSidebarCollapsed] = React.useState<boolean>(() => readBool(STORAGE_SIDEBAR_KEY, false));

  const setFullWidth = React.useCallback((value: boolean) => {
    setFullWidthState(value);
    writeBool(STORAGE_WIDTH_KEY, value);
  }, []);

  const toggleFullWidth = React.useCallback(() => {
    setFullWidthState((prev) => {
      const next = !prev;
      writeBool(STORAGE_WIDTH_KEY, next);
      return next;
    });
  }, []);

  const toggleSidebarCollapsed = React.useCallback(() => {
    setSidebarCollapsed((prev) => {
      const next = !prev;
      writeBool(STORAGE_SIDEBAR_KEY, next);
      return next;
    });
  }, []);

  const expandSidebar = React.useCallback(() => {
    setSidebarCollapsed(false);
    writeBool(STORAGE_SIDEBAR_KEY, false);
  }, []);

  const value = React.useMemo<WorkspaceLayoutContextValue>(
    () => ({
      fullWidth,
      sidebarCollapsed,
      setFullWidth,
      toggleFullWidth,
      toggleSidebarCollapsed,
      expandSidebar,
      maximizedLeftClass: sidebarCollapsed ? "lg:left-16" : "lg:left-60",
    }),
    [expandSidebar, fullWidth, setFullWidth, sidebarCollapsed, toggleFullWidth, toggleSidebarCollapsed]
  );

  return <WorkspaceLayoutContext.Provider value={value}>{children}</WorkspaceLayoutContext.Provider>;
}

export function useWorkspaceLayout(): WorkspaceLayoutContextValue {
  return React.useContext(WorkspaceLayoutContext);
}
