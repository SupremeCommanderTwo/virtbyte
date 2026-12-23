"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { Gauge, KeyRound, Loader2, Pencil, Plus, ShieldCheck, Trash2, Users } from "lucide-react";
import type { ProjectRoleView, UserProfileView } from "@/api/types";
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/hooks/use-toast";
import { useCustomRoles } from "@/queries/enterprise";
import { useProjects } from "@/queries/projects";
import { useAdminUpdateUser, useCreateUser, useDeleteUser, useUsers } from "@/queries/session";
import { QueryErrorState } from "@/components/virtbyte/query-error-state";
import { EmptyState } from "../empty-state";
import { Field, SwitchRow } from "../form-bits";
import { useI18n } from "../i18n-provider";
import { SectionHeader } from "../section-header";
import { StatusBadge } from "../status-badge";
import { UserPermissionsDialog } from "../user-permissions-dialog";
import { UserQuotasDialog } from "../user-quotas-panel";
import { initialsFor } from "../user-avatar-menu";

const TIMEZONES = [
  "UTC",
  "America/New_York",
  "America/Los_Angeles",
  "Europe/London",
  "Europe/Berlin",
  "Asia/Novosibirsk",
  "Asia/Tokyo",
] as const;

export function UsersSection({ currentUserId }: { currentUserId: string | null }) {
  const { t } = useI18n();
  const { toast } = useToast();
  const usersQuery = useUsers();
  const projectsQuery = useProjects();
  const rolesQuery = useCustomRoles();
  const deleteUser = useDeleteUser();

  const [createOpen, setCreateOpen] = React.useState(false);
  const [editingUser, setEditingUser] = React.useState<UserProfileView | null>(null);
  const [permissionsUser, setPermissionsUser] = React.useState<UserProfileView | null>(null);
  const [quotasUser, setQuotasUser] = React.useState<UserProfileView | null>(null);

  const users = usersQuery.data ?? [];
  const projects = projectsQuery.data ?? [];
  const customRoles = rolesQuery.data ?? [];
  const projectNames = new Map(projects.map((p) => [p.id, p.name]));
  const customRoleNames = new Map(customRoles.map((r) => [r.id, r.name]));

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.identity")}
        title={t("nav.sections.users")}
        description={t("sections.descriptions.users")}
        actions={
          <Button onClick={() => setCreateOpen(true)} className="gap-1.5">
            <Plus className="size-4" aria-hidden="true" />
            {t("platformIdentity.users.newUser")}
          </Button>
        }
      />

      <Card>
        <CardHeader className="border-b pb-4">
          <CardTitle className="flex items-center gap-2">
            <Users className="size-4 text-primary" aria-hidden="true" />
            {t("platformIdentity.users.directoryTitle", { count: users.length })}
          </CardTitle>
          <CardDescription>{t("platformIdentity.users.directoryDesc")}</CardDescription>
        </CardHeader>
        <CardContent className="p-0">
          {usersQuery.isError && <QueryErrorState query={usersQuery} />}
          {usersQuery.isError && usersQuery.data === undefined ? null : usersQuery.isLoading ? (
            <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" aria-hidden="true" />
              {t("platformIdentity.users.loadingUsers")}
            </div>
          ) : users.length === 0 ? (
            <EmptyState
              icon={Users}
              title={t("platformIdentity.users.emptyTitle")}
              description={t("platformIdentity.users.emptyDesc")}
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("platformIdentity.users.colUser")}</TableHead>
                  <TableHead>{t("platformIdentity.users.colContactTitle")}</TableHead>
                  <TableHead>{t("platformIdentity.users.colAuthority")}</TableHead>
                  <TableHead>{t("platformIdentity.users.colProjectRoles")}</TableHead>
                  <TableHead>{t("platformIdentity.users.colState")}</TableHead>
                  <TableHead className="pr-6 text-right">{t("common.actions")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {users.map((user) => {
                  const isSelf = Boolean(currentUserId && user.id === currentUserId);
                  return (
                    <TableRow key={user.id ?? user.display_name}>
                      <TableCell className="pl-6">
                        <div className="flex items-center gap-3">
                          <Avatar className="size-8 border">
                            {user.avatar_url ? <AvatarImage src={user.avatar_url} alt={user.display_name} /> : null}
                            <AvatarFallback className="bg-primary/10 text-[11px] font-semibold text-primary">
                              {initialsFor(user.display_name)}
                            </AvatarFallback>
                          </Avatar>
                          <div>
                            <div className="flex items-center gap-1.5 font-medium text-foreground">
                              <span>{user.display_name}</span>
                              {isSelf ? <Badge variant="outline">{t("platformIdentity.users.youBadge")}</Badge> : null}
                            </div>
                            <p className="font-mono text-xs text-muted-foreground">
                              {user.username ? `@${user.username}` : user.issuer}
                            </p>
                          </div>
                        </div>
                      </TableCell>
                      <TableCell className="text-xs text-muted-foreground">
                        <p>{user.email ?? "—"}</p>
                        {user.job_title ? <p className="text-[11px]">{user.job_title}</p> : null}
                      </TableCell>
                      <TableCell>
                        <Badge variant={user.platform_admin ? "default" : "secondary"}>
                          {user.platform_admin ? (
                            <span className="inline-flex items-center gap-1">
                              <ShieldCheck className="size-3" aria-hidden="true" />
                              {t("header.platformAdmin")}
                            </span>
                          ) : (
                            t("header.projectMember")
                          )}
                        </Badge>
                      </TableCell>
                      <TableCell>
                        <div className="flex flex-wrap gap-1">
                          {user.project_roles.length === 0 ? (
                            <span className="text-xs text-muted-foreground">—</span>
                          ) : (
                            user.project_roles.map((r) => {
                              const roleLabel =
                                r.role_name ??
                                (r.role_id
                                  ? customRoleNames.get(r.role_id) ?? r.role_id.slice(0, 8)
                                  : t("platformIdentity.users.directPermissions"));
                              const directCount = r.permissions?.length ?? 0;
                              return (
                                <Badge key={r.project_id} variant="outline" className="text-[11px]">
                                  {projectNames.get(r.project_id) ?? r.project_id.slice(0, 6)}: {roleLabel}
                                  {r.scope === "own" ? t("platformIdentity.users.scopeOwnSuffix") : ""}
                                  {directCount > 0
                                    ? t("platformIdentity.users.directPermsSuffix", { count: directCount })
                                    : ""}
                                </Badge>
                              );
                            })
                          )}
                        </div>
                      </TableCell>
                      <TableCell>
                        <StatusBadge
                          status={user.disabled ? "failed" : "active"}
                          labelOverride={user.disabled ? t("common.disabled") : t("status.active")}
                        />
                      </TableCell>
                      <TableCell className="pr-6 text-right">
                        <div className="inline-flex items-center gap-1">
                          {user.id ? (
                            <>
                              <Button
                                size="sm"
                                variant="outline"
                                onClick={() => setPermissionsUser(user)}
                                className="gap-1.5"
                              >
                                <KeyRound className="size-3.5" aria-hidden="true" />
                                {t("platformIdentity.users.permissionsBtn")}
                              </Button>
                              <Button
                                size="sm"
                                variant="outline"
                                onClick={() => setQuotasUser(user)}
                                className="gap-1.5"
                              >
                                <Gauge className="size-3.5" aria-hidden="true" />
                                {t("platformIdentity.users.quotasBtn")}
                              </Button>
                            </>
                          ) : null}
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => setEditingUser(user)}
                            className="gap-1.5"
                          >
                            <Pencil className="size-3.5" aria-hidden="true" />
                            {t("common.edit")}
                          </Button>
                          {!isSelf && user.id ? (
                            <Button
                              size="icon"
                              variant="ghost"
                              disabled={deleteUser.isPending}
                              aria-label={t("platformIdentity.users.deleteAria", { name: user.display_name })}
                              onClick={() =>
                                deleteUser.mutate(user.id!, {
                                  onSuccess: () =>
                                    toast({
                                      title: t("platformIdentity.users.toastDeletedTitle"),
                                      description: user.display_name,
                                    }),
                                  onError: (err) =>
                                    toast({
                                      variant: "destructive",
                                      title: t("platformIdentity.users.toastDeleteFailedTitle"),
                                      description:
                                        err instanceof Error
                                          ? err.message
                                          : t("platformIdentity.users.toastDeleteFailedDesc"),
                                    }),
                                })
                              }
                            >
                              <Trash2 className="size-3.5 text-destructive" aria-hidden="true" />
                            </Button>
                          ) : null}
                        </div>
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      <UserFormDialog
        key="create-user"
        mode="create"
        open={createOpen}
        user={null}
        projects={projects}
        onOpenChange={setCreateOpen}
      />

      <UserFormDialog
        key={editingUser?.id ?? "edit-closed"}
        mode="edit"
        open={Boolean(editingUser)}
        user={editingUser}
        projects={projects}
        onOpenChange={(open) => !open && setEditingUser(null)}
      />

      <UserPermissionsDialog
        open={Boolean(permissionsUser)}
        user={permissionsUser}
        projects={projects}
        onOpenChange={(open) => !open && setPermissionsUser(null)}
      />

      <UserQuotasDialog
        open={Boolean(quotasUser)}
        user={quotasUser}
        projects={projects}
        onOpenChange={(open) => !open && setQuotasUser(null)}
      />
    </div>
  );
}

function UserFormDialog({
  mode,
  open,
  user,
  projects,
  onOpenChange,
}: {
  mode: "create" | "edit";
  open: boolean;
  user: UserProfileView | null;
  projects: Array<{ id: string; name: string }>;
  onOpenChange: (open: boolean) => void;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const createUser = useCreateUser();
  const updateUser = useAdminUpdateUser();

  const rolesQuery = useCustomRoles();
  const customRoles = rolesQuery.data ?? [];

  const [username, setUsername] = React.useState(user?.username ?? "");
  const [displayName, setDisplayName] = React.useState(user?.display_name ?? "");
  const [fullName, setFullName] = React.useState(user?.full_name ?? "");
  const [email, setEmail] = React.useState(user?.email ?? "");
  const [jobTitle, setJobTitle] = React.useState(user?.job_title ?? "");
  const [avatarUrl, setAvatarUrl] = React.useState(user?.avatar_url ?? "");
  const [timezone, setTimezone] = React.useState(user?.timezone ?? "UTC");
  const [bio, setBio] = React.useState(user?.bio ?? "");
  const [password, setPassword] = React.useState("");
  const [platformAdmin, setPlatformAdmin] = React.useState(user?.platform_admin ?? false);
  const [disabled, setDisabled] = React.useState(user?.disabled ?? false);
  const [membershipsByProject, setMembershipsByProject] = React.useState<
    Record<string, { enabled: boolean; role_id: string | null; scope: "all" | "own"; permissions: string[] }>
  >(() => {
    const init: Record<string, { enabled: boolean; role_id: string | null; scope: "all" | "own"; permissions: string[] }> = {};
    for (const r of user?.project_roles ?? []) {
      init[r.project_id] = {
        enabled: true,
        role_id: r.role_id ?? null,
        scope: r.scope === "own" ? "own" : "all",
        permissions: r.permissions ?? [],
      };
    }
    return init;
  });

  const pending = createUser.isPending || updateUser.isPending;

  const projectRolesPayload = (): ProjectRoleView[] =>
    Object.entries(membershipsByProject)
      .filter(([, cfg]) => cfg.enabled && (cfg.role_id !== null || cfg.permissions.length > 0))
      .map(([project_id, cfg]) => ({
        project_id,
        role_id: cfg.role_id,
        scope: cfg.scope,
        permissions: cfg.permissions,
      }));

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!displayName.trim() || pending) return;

    if (mode === "create") {
      if (!username.trim() || password.length < 4) return;
      createUser.mutate(
        {
          username: username.trim(),
          display_name: displayName.trim(),
          password,
          full_name: fullName.trim() || null,
          email: email.trim() || null,
          job_title: jobTitle.trim() || null,
          avatar_url: avatarUrl.trim() || null,
          bio: bio.trim() || null,
          timezone,
          platform_admin: platformAdmin,
          project_roles: projectRolesPayload(),
        },
        {
          onSuccess: (created) => {
            toast({ title: t("platformIdentity.users.toastCreatedTitle"), description: created.display_name });
            onOpenChange(false);
          },
          onError: (err) =>
            toast({
              variant: "destructive",
              title: t("platformIdentity.users.toastCreateErrorTitle"),
              description: err instanceof Error ? err.message : t("platformIdentity.users.toastCreateErrorDesc"),
            }),
        }
      );
      return;
    }

    if (!user?.id) return;
    updateUser.mutate(
      {
        userId: user.id,
        body: {
          username: username.trim() || null,
          display_name: displayName.trim(),
          full_name: fullName.trim() || null,
          email: email.trim() || null,
          job_title: jobTitle.trim() || null,
          avatar_url: avatarUrl.trim() || null,
          bio: bio.trim() || null,
          timezone,
          platform_admin: platformAdmin,
          disabled,
          new_password: password || null,
          project_roles: projectRolesPayload(),
        },
      },
      {
        onSuccess: (updated) => {
          toast({ title: t("platformIdentity.users.toastUpdatedTitle"), description: updated.display_name });
          onOpenChange(false);
        },
        onError: (err) =>
          toast({
            variant: "destructive",
            title: t("platformIdentity.users.toastUpdateErrorTitle"),
            description: err instanceof Error ? err.message : t("platformIdentity.users.toastUpdateErrorDesc"),
          }),
      }
    );
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent expandable className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>
            {mode === "create"
              ? t("platformIdentity.users.dialogCreateTitle")
              : t("platformIdentity.users.dialogEditTitle", { name: user?.display_name ?? "" })}
          </DialogTitle>
          <DialogDescription>
            {mode === "create"
              ? t("platformIdentity.users.dialogCreateDesc")
              : t("platformIdentity.users.dialogEditDesc")}
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={handleSubmit} className="space-y-5 pt-2">
          <div className="flex items-center gap-4 rounded-lg border bg-muted/20 p-3.5">
            <Avatar className="size-12 border">
              {avatarUrl.trim() ? <AvatarImage src={avatarUrl.trim()} alt={displayName} /> : null}
              <AvatarFallback className="bg-primary/10 text-sm font-semibold text-primary">
                {initialsFor(displayName || username || "U")}
              </AvatarFallback>
            </Avatar>
            <div className="min-w-0 flex-1 space-y-0.5">
              <p className="text-sm font-medium">{displayName || t("platformIdentity.users.newUserFallback")}</p>
              <p className="font-mono text-xs text-muted-foreground">
                @{username || t("platformIdentity.users.usernameFallback")} ·{" "}
                {platformAdmin ? t("header.platformAdmin") : t("header.projectMember")}
              </p>
            </div>
          </div>

          <div className="grid gap-4 sm:grid-cols-2">
            <Field label={t("platformIdentity.users.usernameLabel")} htmlFor="usr-username" required={mode === "create"}>
              <Input
                id="usr-username"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                placeholder="jdoe"
              />
            </Field>
            <Field label={t("platformIdentity.users.displayNameLabel")} htmlFor="usr-display" required>
              <Input
                id="usr-display"
                value={displayName}
                onChange={(e) => setDisplayName(e.target.value)}
                placeholder="Jane Doe"
              />
            </Field>
            <Field label={t("platformIdentity.users.fullNameLabel")} htmlFor="usr-full">
              <Input id="usr-full" value={fullName} onChange={(e) => setFullName(e.target.value)} />
            </Field>
            <Field label={t("platformIdentity.users.emailLabel")} htmlFor="usr-email">
              <Input id="usr-email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} />
            </Field>
            <Field label={t("platformIdentity.users.jobTitleLabel")} htmlFor="usr-job">
              <Input id="usr-job" value={jobTitle} onChange={(e) => setJobTitle(e.target.value)} />
            </Field>
            <Field label={t("platformIdentity.users.avatarUrlLabel")} htmlFor="usr-avatar">
              <Input
                id="usr-avatar"
                value={avatarUrl}
                onChange={(e) => setAvatarUrl(e.target.value)}
                placeholder="https://..."
              />
            </Field>
            <Field label={t("platformIdentity.users.timezoneLabel")}>
              <ResourceSelect
                value={timezone}
                onValueChange={setTimezone}
                title={t("platformIdentity.users.timezoneLabel")}
                options={TIMEZONES.map((tz) => ({ value: tz, label: tz }))}
              />
            </Field>
            <Field
              label={
                mode === "create"
                  ? t("platformIdentity.users.passwordCreateLabel")
                  : t("platformIdentity.users.passwordEditLabel")
              }
              htmlFor="usr-password"
              required={mode === "create"}
            >
              <Input
                id="usr-password"
                type="password"
                minLength={mode === "create" ? 4 : undefined}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder={mode === "create" ? "••••••••" : t("platformIdentity.users.passwordKeepPlaceholder")}
              />
            </Field>
          </div>

          <Field label={t("platformIdentity.users.bioLabel")} htmlFor="usr-bio">
            <Textarea id="usr-bio" rows={2} value={bio} onChange={(e) => setBio(e.target.value)} />
          </Field>

          <div className="grid gap-3 sm:grid-cols-2">
            <SwitchRow
              id="usr-admin"
              label={t("platformIdentity.users.platformAdminSwitch")}
              description={t("platformIdentity.users.platformAdminDesc")}
              checked={platformAdmin}
              onCheckedChange={setPlatformAdmin}
            />
            {mode === "edit" ? (
              <SwitchRow
                id="usr-disabled"
                label={t("platformIdentity.users.accountDisabledSwitch")}
                description={t("platformIdentity.users.accountDisabledDesc")}
                checked={disabled}
                onCheckedChange={setDisabled}
              />
            ) : null}
          </div>

          {projects.length > 0 ? (
            <div className="space-y-2 rounded-lg border p-4">
              <p className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
                {t("platformIdentity.users.projectMemberships")}
              </p>
              <div className="space-y-3">
                {projects.map((proj) => {
                  const cfg = membershipsByProject[proj.id] ?? {
                    enabled: false,
                    role_id: null,
                    scope: "all" as const,
                    permissions: [],
                  };
                  const roleValue = !cfg.enabled ? "none" : cfg.role_id ?? "direct";

                  return (
                    <div key={proj.id} className="grid gap-2 rounded-md border bg-muted/20 p-2.5 sm:grid-cols-[1fr_12rem_10rem] sm:items-center">
                      <div className="min-w-0">
                        <span className="text-sm font-medium text-foreground">{proj.name}</span>
                        {cfg.enabled && cfg.permissions.length > 0 ? (
                          <p className="text-[11px] text-muted-foreground">
                            {t("platformIdentity.users.directPermsCount", { count: cfg.permissions.length })}
                          </p>
                        ) : null}
                      </div>
                      <ResourceSelect
                        value={roleValue}
                        onValueChange={(val) =>
                          setMembershipsByProject((prev) => ({
                            ...prev,
                            [proj.id]:
                              val === "none"
                                ? { enabled: false, role_id: null, scope: "all", permissions: [] }
                                : {
                                    enabled: true,
                                    role_id: val === "direct" ? null : val,
                                    scope: cfg.scope,
                                    permissions: cfg.permissions,
                                  },
                          }))
                        }
                        className="h-8 text-xs"
                        aria-label={t("platformIdentity.users.roleInProjectAria", { project: proj.name })}
                        options={[
                          { value: "none", label: t("platformIdentity.users.noProjectAccess") },
                          cfg.permissions.length > 0 ? { value: "direct", label: t("platformIdentity.users.directPermsOnly") } : null,
                          ...customRoles.map((role) => ({ value: role.id, label: role.name })),
                        ]}
                      />

                      <Select
                        disabled={!cfg.enabled}
                        value={cfg.scope}
                        onValueChange={(val) =>
                          setMembershipsByProject((prev) => ({
                            ...prev,
                            [proj.id]: { ...cfg, scope: val === "own" ? "own" : "all" },
                          }))
                        }
                      >
                        <SelectTrigger
                          className="h-8 text-xs"
                          aria-label={t("platformIdentity.users.scopeInProjectAria", { project: proj.name })}
                        >
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="all">{t("platformIdentity.users.scopeAllResources")}</SelectItem>
                          <SelectItem value="own">{t("platformIdentity.users.scopeOwnShared")}</SelectItem>
                        </SelectContent>
                      </Select>
                    </div>
                  );
                })}
              </div>
            </div>
          ) : null}

          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              {t("common.cancel")}
            </Button>
            <Button
              type="submit"
              disabled={
                !displayName.trim() ||
                (mode === "create" && (!username.trim() || password.length < 4)) ||
                pending
              }
            >
              {pending
                ? t("common.saving")
                : mode === "create"
                  ? t("platformIdentity.users.createUser")
                  : t("platformIdentity.users.saveUser")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
