"use client";

import * as React from "react";
import { KeyRound, Loader2, Pencil, Plus, ShieldCheck, Trash2, X } from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { useToast } from "@/hooks/use-toast";
import {
  useCreateCustomRole,
  useCustomRoles,
  useDeleteCustomRole,
  usePermissionCatalog,
  useUpdateCustomRole,
} from "@/queries/enterprise";
import { QueryErrorState } from "@/components/virtbyte/query-error-state";
import { EmptyState } from "../empty-state";
import { Field } from "../form-bits";
import { useI18n } from "../i18n-provider";
import { getFallbackPermissions, getFallbackPresets, PermissionChecklist } from "../permission-picker";
import { SectionHeader } from "../section-header";

export function CustomRolesSection() {
  const { t, locale } = useI18n();
  const { toast } = useToast();
  const rolesQuery = useCustomRoles();
  const catalogQuery = usePermissionCatalog();
  const createRole = useCreateCustomRole();
  const updateRole = useUpdateCustomRole();
  const deleteRole = useDeleteCustomRole();

  const [editingRoleId, setEditingRoleId] = React.useState<string | null>(null);
  const [name, setName] = React.useState("");
  const [description, setDescription] = React.useState("");
  const [selected, setSelected] = React.useState<string[]>(["vm.view", "vm.console", "vm.snapshot"]);

  const catalogPermissions = catalogQuery.data?.permissions ?? getFallbackPermissions(locale);
  const presets = catalogQuery.data?.presets ?? getFallbackPresets(locale);
  const roles = rolesQuery.data ?? [];
  const saving = createRole.isPending || updateRole.isPending;

  const startCreate = () => {
    setEditingRoleId(null);
    setName("");
    setDescription("");
    setSelected(["vm.view", "vm.console", "vm.snapshot"]);
  };

  const startEdit = (role: { id: string; name: string; description: string; permissions: string[] }) => {
    setEditingRoleId(role.id);
    setName(role.name);
    setDescription(role.description);
    setSelected(role.permissions);
  };

  const handleSave = () => {
    const trimmedName = name.trim();
    const trimmedDesc = description.trim();
    if (!trimmedName || selected.length === 0) return;

    if (editingRoleId) {
      updateRole.mutate(
        { roleId: editingRoleId, name: trimmedName, description: trimmedDesc, permissions: selected },
        {
          onSuccess: () => {
            toast({
              title: t("platformIdentity.customRoles.toastUpdatedTitle"),
              description: t("platformIdentity.customRoles.toastUpdatedDesc", { name: trimmedName }),
            });
            startCreate();
          },
          onError: (e) =>
            toast({
              variant: "destructive",
              title: t("platformIdentity.customRoles.toastFailedTitle"),
              description: e.message,
            }),
        }
      );
      return;
    }

    createRole.mutate(
      { name: trimmedName, description: trimmedDesc, permissions: selected },
      {
        onSuccess: () => {
          toast({
            title: t("platformIdentity.customRoles.toastCreatedTitle"),
            description: t("platformIdentity.customRoles.toastCreatedDesc", { name: trimmedName }),
          });
          startCreate();
        },
        onError: (e) =>
          toast({
            variant: "destructive",
            title: t("platformIdentity.customRoles.toastFailedTitle"),
            description: e.message,
          }),
      }
    );
  };

  return (
    <div className="space-y-5">
      <SectionHeader
        eyebrow={t("sections.eyebrows.identity")}
        title={t("nav.sections.custom-roles")}
        description={t("sections.descriptions.custom-roles")}
      />

      {catalogQuery.isError ? (
        <Alert variant="warning">
          <AlertTitle>{t("platformIdentity.customRoles.catalogUnavailableTitle")}</AlertTitle>
          <AlertDescription>
            {t("platformIdentity.customRoles.catalogUnavailableDesc", { error: catalogQuery.error.message })}
          </AlertDescription>
        </Alert>
      ) : null}

      <div className="grid gap-6 xl:grid-cols-5">
        <Card className="xl:col-span-3">
          <CardHeader className="flex flex-row items-start justify-between gap-2 border-b pb-4">
            <div className="space-y-1">
              <CardTitle className="flex items-center gap-2">
                {editingRoleId ? (
                  <Pencil className="size-4 text-primary" aria-hidden="true" />
                ) : (
                  <Plus className="size-4 text-primary" aria-hidden="true" />
                )}
                {editingRoleId
                  ? t("platformIdentity.customRoles.editRoleTitle", {
                      name: name || t("platformIdentity.customRoles.customFallback"),
                    })
                  : t("platformIdentity.customRoles.newRoleTitle")}
              </CardTitle>
              <CardDescription>
                {t("platformIdentity.customRoles.editorDesc", { count: catalogPermissions.length })}
              </CardDescription>
            </div>
            {editingRoleId ? (
              <Button type="button" variant="ghost" size="sm" onClick={startCreate} className="gap-1">
                <X className="size-3.5" aria-hidden="true" />
                {t("platformIdentity.customRoles.cancelEdit")}
              </Button>
            ) : null}
          </CardHeader>
          <CardContent className="space-y-4 pt-5">
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label={t("platformIdentity.customRoles.roleNameLabel")} htmlFor="custom-role-name" required>
                <Input
                  id="custom-role-name"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="console-support"
                />
              </Field>

              <Field label={t("common.description")} htmlFor="custom-role-description">
                <Input
                  id="custom-role-description"
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  placeholder={t("platformIdentity.customRoles.roleDescPlaceholder")}
                />
              </Field>
            </div>

            <div className="space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-xs font-medium text-foreground">
                  {t("platformIdentity.customRoles.quickPresets", {
                    selected: selected.length,
                    total: catalogPermissions.length,
                  })}
                </span>
                <div className="flex items-center gap-1">
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    className="h-6 px-2 text-[11px]"
                    onClick={() => setSelected(catalogPermissions.map((p) => p.key))}
                  >
                    {t("platformIdentity.customRoles.selectAll")}
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    className="h-6 px-2 text-[11px]"
                    onClick={() => setSelected([])}
                  >
                    {t("platformIdentity.customRoles.clear")}
                  </Button>
                </div>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {presets.map((preset) => (
                  <Button
                    key={preset.key}
                    type="button"
                    variant="outline"
                    size="sm"
                    title={preset.description}
                    className="h-7 px-2.5 text-xs"
                    onClick={() => {
                      setSelected(preset.permissions);
                      if (!description.trim()) setDescription(preset.description);
                    }}
                  >
                    {preset.label}
                  </Button>
                ))}
              </div>
            </div>

            <PermissionChecklist catalog={catalogPermissions} selected={selected} onChange={setSelected} />

            <Button
              className="w-full"
              disabled={!name.trim() || selected.length === 0 || saving}
              onClick={handleSave}
            >
              {saving ? (
                <Loader2 className="size-4 animate-spin" aria-hidden="true" />
              ) : editingRoleId ? (
                <Pencil className="size-4" aria-hidden="true" />
              ) : (
                <KeyRound className="size-4" aria-hidden="true" />
              )}
              {editingRoleId
                ? t("platformIdentity.customRoles.saveRoleChanges")
                : t("platformIdentity.customRoles.createRole")}
            </Button>
          </CardContent>
        </Card>

        <Card className="xl:col-span-2">
          <CardHeader className="border-b pb-4">
            <CardTitle className="flex items-center gap-2">
              <ShieldCheck className="size-4 text-primary" aria-hidden="true" />
              {t("platformIdentity.customRoles.definedRolesTitle", { count: roles.length })}
            </CardTitle>
            <CardDescription>{t("platformIdentity.customRoles.definedRolesDesc")}</CardDescription>
          </CardHeader>
          <CardContent className="space-y-3 pt-5">
            {rolesQuery.isError && <QueryErrorState query={rolesQuery} />}
            {rolesQuery.isError && rolesQuery.data === undefined ? null : rolesQuery.isLoading ? (
              <div className="flex items-center justify-center gap-2 py-10 text-sm text-muted-foreground">
                <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                {t("platformIdentity.customRoles.loadingRoles")}
              </div>
            ) : roles.length === 0 ? (
              <EmptyState
                icon={KeyRound}
                title={t("platformIdentity.customRoles.emptyRolesTitle")}
                description={t("platformIdentity.customRoles.emptyRolesDesc")}
              />
            ) : (
              roles.map((role) => (
                <div
                  key={role.id}
                  className={`flex items-start justify-between gap-4 rounded-lg border p-3.5 text-sm ${
                    editingRoleId === role.id ? "border-primary bg-primary/[0.04]" : ""
                  }`}
                >
                  <div className="min-w-0 space-y-1.5">
                    <div className="flex items-center gap-2">
                      <p className="font-medium text-foreground">{role.name}</p>
                      <Badge variant="outline" className="font-mono text-[10px]">
                        {t("platformIdentity.customRoles.permsCount", { count: role.permissions.length })}
                      </Badge>
                    </div>
                    {role.description ? <p className="text-xs text-muted-foreground">{role.description}</p> : null}
                    <div className="flex flex-wrap gap-1 pt-0.5">
                      {role.permissions.map((perm) => (
                        <Badge key={perm} variant="secondary" className="font-mono text-[10px]">
                          {perm}
                        </Badge>
                      ))}
                    </div>
                  </div>
                  <div className="flex shrink-0 items-center gap-1">
                    <Button
                      size="icon"
                      variant="ghost"
                      aria-label={t("platformIdentity.customRoles.editRoleAria", { name: role.name })}
                      onClick={() => startEdit(role)}
                    >
                      <Pencil className="size-4 text-muted-foreground" aria-hidden="true" />
                    </Button>
                    <Button
                      size="icon"
                      variant="ghost"
                      aria-label={t("platformIdentity.customRoles.deleteRoleAria", { name: role.name })}
                      disabled={deleteRole.isPending}
                      onClick={() =>
                        deleteRole.mutate(role.id, {
                          onSuccess: () => {
                            if (editingRoleId === role.id) startCreate();
                            toast({ title: t("platformIdentity.customRoles.toastDeletedTitle") });
                          },
                          onError: (e) =>
                            toast({
                              variant: "destructive",
                              title: t("platformIdentity.customRoles.toastDeleteFailedTitle"),
                              description: e.message,
                            }),
                        })
                      }
                    >
                      <Trash2 className="size-4 text-destructive" aria-hidden="true" />
                    </Button>
                  </div>
                </div>
              ))
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
