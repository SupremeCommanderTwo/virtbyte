"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { KeyRound, Loader2, ShieldCheck } from "lucide-react";
import type { ProjectRoleView, UserProfileView } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useToast } from "@/hooks/use-toast";
import { useCustomRoles, usePermissionCatalog } from "@/queries/enterprise";
import { useAdminUpdateUser } from "@/queries/session";
import { Field } from "./form-bits";
import { useI18n } from "./i18n-provider";
import { getFallbackPermissions, PermissionChecklist } from "./permission-picker";

interface ProjectPermDraft {
  enabled: boolean;
  role_id: string | null;
  scope: "all" | "own";
  permissions: string[];
}

export function UserPermissionsDialog({
  open,
  user,
  projects,
  onOpenChange,
}: {
  open: boolean;
  user: UserProfileView | null;
  projects: Array<{ id: string; name: string }>;
  onOpenChange: (open: boolean) => void;
}) {
  const { t } = useI18n();
  const userId = user?.id ?? "";
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-3xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <KeyRound className="size-4 text-primary" aria-hidden="true" />
            {t("coreUi.userPerms.title", { name: user?.display_name ?? t("coreUi.userPerms.userFallback") })}
          </DialogTitle>
          <DialogDescription>{t("coreUi.userPerms.description")}</DialogDescription>
        </DialogHeader>
        {user && userId ? (
          <UserPermissionsEditor
            key={`${userId}:${user.project_roles.length}`}
            user={user}
            projects={projects}
            onClose={() => onOpenChange(false)}
          />
        ) : null}
      </DialogContent>
    </Dialog>
  );
}

function UserPermissionsEditor({
  user,
  projects,
  onClose,
}: {
  user: UserProfileView;
  projects: Array<{ id: string; name: string }>;
  onClose: () => void;
}) {
  const { t, locale } = useI18n();
  const { toast } = useToast();
  const updateUser = useAdminUpdateUser();
  const rolesQuery = useCustomRoles();
  const catalogQuery = usePermissionCatalog();

  const customRoles = rolesQuery.data ?? [];
  const catalog = catalogQuery.data?.permissions ?? getFallbackPermissions(locale);
  const roleById = React.useMemo(() => new Map(customRoles.map((r) => [r.id, r])), [customRoles]);

  const [selectedProjectId, setSelectedProjectId] = React.useState<string>(
    user.project_roles[0]?.project_id ?? projects[0]?.id ?? ""
  );
  const [drafts, setDrafts] = React.useState<Record<string, ProjectPermDraft>>(() => {
    const init: Record<string, ProjectPermDraft> = {};
    for (const r of user.project_roles) {
      init[r.project_id] = {
        enabled: true,
        role_id: r.role_id ?? null,
        scope: r.scope === "own" ? "own" : "all",
        permissions: r.permissions ?? [],
      };
    }
    return init;
  });

  const activeDraft: ProjectPermDraft = drafts[selectedProjectId] ?? {
    enabled: false,
    role_id: null,
    scope: "all",
    permissions: [],
  };

  const inheritedPerms = React.useMemo(() => {
    if (!activeDraft.enabled || !activeDraft.role_id) return [];
    return roleById.get(activeDraft.role_id)?.permissions ?? [];
  }, [activeDraft.enabled, activeDraft.role_id, roleById]);

  const setProjectDraft = (patch: Partial<ProjectPermDraft>) => {
    if (!selectedProjectId) return;
    setDrafts((prev) => {
      const current = prev[selectedProjectId] ?? {
        enabled: true,
        role_id: null,
        scope: "all" as const,
        permissions: [],
      };
      return {
        ...prev,
        [selectedProjectId]: { ...current, enabled: true, ...patch },
      };
    });
  };

  const savePermissions = () => {
    if (!user.id) return;
    const payload: ProjectRoleView[] = Object.entries(drafts)
      .filter(([, cfg]) => cfg.enabled && (cfg.role_id !== null || cfg.permissions.length > 0))
      .map(([project_id, cfg]) => ({
        project_id,
        role_id: cfg.role_id,
        scope: cfg.scope,
        permissions: cfg.permissions,
      }));

    updateUser.mutate(
      { userId: user.id, body: { project_roles: payload } },
      {
        onSuccess: () => {
          toast({ title: t("coreUi.userPerms.savedTitle"), description: user.display_name });
          onClose();
        },
        onError: (err) =>
          toast({
            variant: "destructive",
            title: t("coreUi.userPerms.saveErrorTitle"),
            description: err instanceof Error ? err.message : t("profile.updateFailed"),
          }),
      }
    );
  };

  if (projects.length === 0) {
    return (
      <p className="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
        {t("coreUi.userPerms.noProjects")}
      </p>
    );
  }

  return (
    <div className="space-y-4">
      {user.platform_admin ? (
        <div className="flex items-center gap-2 rounded-lg border bg-primary/5 px-3 py-2 text-xs text-foreground">
          <ShieldCheck className="size-4 text-primary" aria-hidden="true" />
          {t("coreUi.userPerms.adminNotice")}
        </div>
      ) : null}

      <div className="grid gap-3 sm:grid-cols-3">
        <Field label={t("nav.project")}>
          <ResourceSelect
            value={selectedProjectId}
            onValueChange={setSelectedProjectId}
            title={t("nav.project")}
            options={projects.map((p) => ({ value: p.id, label: p.name }))}
          />
        </Field>

        <Field label={t("coreUi.userPerms.assignedRole")}>
          <ResourceSelect
            value={!activeDraft.enabled ? "none" : activeDraft.role_id ?? "direct"}
            onValueChange={(val) => {
              if (val === "none") {
                setDrafts((prev) => ({
                  ...prev,
                  [selectedProjectId]: { enabled: false, role_id: null, scope: "all", permissions: [] },
                }));
              } else if (val === "direct") {
                setProjectDraft({ role_id: null });
              } else {
                setProjectDraft({ role_id: val });
              }
            }}
            title={t("coreUi.userPerms.assignedRole")}
            options={[
              { value: "none", label: t("coreUi.userPerms.noAccess") },
              { value: "direct", label: t("coreUi.userPerms.directOnly") },
              ...customRoles.map((r) => ({ value: r.id, label: r.name })),
            ]}
          />
        </Field>

        <Field label={t("coreUi.userPerms.visibilityScope")}>
          <Select
            disabled={!activeDraft.enabled}
            value={activeDraft.scope}
            onValueChange={(val) => setProjectDraft({ scope: val === "own" ? "own" : "all" })}
          >
            <SelectTrigger>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">{t("coreUi.userPerms.scopeAll")}</SelectItem>
              <SelectItem value="own">{t("coreUi.userPerms.scopeOwn")}</SelectItem>
            </SelectContent>
          </Select>
        </Field>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
        {(() => {
          const [before, after] = t("coreUi.userPerms.directHint", { badge: "\0" }).split("\0");
          return (
            <span>
              {before}
              <Badge variant="outline" className="mx-0.5 h-4 px-1 text-[9px]">
                {t("coreUi.permissions.roleBadge")}
              </Badge>
              {after}
            </span>
          );
        })()}
        {activeDraft.enabled && activeDraft.permissions.length > 0 ? (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="h-6 px-2 text-[11px]"
            onClick={() => setProjectDraft({ permissions: [] })}
          >
            {t("coreUi.userPerms.clearDirect", { count: activeDraft.permissions.length })}
          </Button>
        ) : null}
      </div>

      <PermissionChecklist
        catalog={catalog}
        selected={activeDraft.permissions}
        inherited={inheritedPerms}
        maxHeightClass="max-h-[340px]"
        onChange={(nextPerms) => setProjectDraft({ permissions: nextPerms })}
      />

      <DialogFooter>
        <Button type="button" variant="outline" onClick={onClose}>
          {t("common.cancel")}
        </Button>
        <Button type="button" disabled={updateUser.isPending} onClick={savePermissions} className="gap-1.5">
          {updateUser.isPending ? <Loader2 className="size-4 animate-spin" aria-hidden="true" /> : null}
          {t("coreUi.userPerms.saveBtn")}
        </Button>
      </DialogFooter>
    </div>
  );
}
