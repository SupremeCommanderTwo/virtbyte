"use client";

import * as React from "react";
import { useIsFetching, useQueryClient } from "@tanstack/react-query";
import { Loader2, Plus, RefreshCw, ServerCrash } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { cn } from "@/lib/utils";
import { useToast } from "@/hooks/use-toast";
import { useLiveEvents } from "@/queries/live-events";
import { useCreateProject, useProjects } from "@/queries/projects";
import { useAuthRequiredNotice, useSession } from "@/queries/session";
import { ClusterResilienceSection } from "./cluster-resilience-panel";
import { ContentLibrariesSection, CustomizationSpecsSection } from "./content-library-panels";
import { EmptyState } from "./empty-state";
import { AccessAclsSection } from "./sections/access-acls-section";
import { Field, UnitInput } from "./form-bits";
import { useI18n } from "./i18n-provider";
import { LoginWindow } from "./login-window";
import { BackupTargetsSection, SnippetsSection, SshKeysSection } from "./project-libraries-panel";
import { ActivitySection } from "./sections/activity-section";
import { ClustersSection } from "./sections/clusters-section";
import { DiscoveredVmsSection } from "./sections/discovered-vms-section";
import { HaClusterSection, IdentityRbacSection, TenancySection } from "./sections/enterprise-section";
import { FoldersSection } from "./sections/folders-section";
import { HostComplianceSection } from "./sections/host-compliance-section";
import { KmsFederationSection } from "./sections/kms-federation-section";
import { CustomRolesSection } from "./sections/custom-roles-section";
import { EventsSection } from "./sections/events-section";
import { ImagesSection, TemplatesSection } from "./sections/images-section";
import {
  ApiTokensSection,
  AutomationSection,
  MonitoringSection,
  ProfilesSection,
} from "./sections/monitoring-section";
import {
  HostBondsSection,
  IpamSection,
  NetworkingSection,
  SecurityGroupsSection,
} from "./sections/networking-section";
import { NodesSection } from "./sections/nodes-section";
import { OverviewSection } from "./sections/overview-section";
import { DisksSection, StoragePoolsSection } from "./sections/storage-section";
import { TagsSection } from "./sections/tags-section";
import { TasksSection } from "./sections/tasks-section";
import { UsersSection } from "./sections/users-section";
import { VappsSection } from "./sections/vapps-section";
import { VdsSection } from "./sections/vds-section";
import { WorkloadsSection } from "./sections/workloads-section";
import { SiteHeader, type Viewer } from "./site-header";
import { SiteSidebar } from "./site-sidebar";
import { SECTION_META, parseSectionFromLocation, pathForSection } from "./section-meta";
import { StoragePoliciesSection, IsosOvaSection } from "./storage-ops-panels";
import type { SectionId } from "./types";
import { WorkspaceLayoutProvider, useWorkspaceLayout } from "./workspace-layout";

const GIB = 1024 ** 3;
const PROJECT_STORAGE_KEY = "virtbyte-active-project";

export function ControlPlaneApp() {
  const session = useSession();
  const authRequiredNotice = useAuthRequiredNotice();
  const { t } = useI18n();

  if (session.isPending) {
    return (
      <main className="flex min-h-screen items-center justify-center bg-background p-6">
        <Card className="w-full max-w-sm shadow-sm">
          <CardContent className="flex items-center justify-center gap-3 py-8 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin text-primary" aria-hidden="true" />
            {t("auth.checkingSession")}
          </CardContent>
        </Card>
      </main>
    );
  }

  if (session.isError) {
    return (
      <main className="flex min-h-screen items-center justify-center bg-background p-6">
        <Card className="w-full max-w-md shadow-sm">
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <ServerCrash className="size-4 text-destructive" aria-hidden="true" />
              {t("auth.cannotReachTitle")}
            </CardTitle>
            <CardDescription>{t("auth.cannotReachDescription")}</CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <p className="rounded-lg border border-destructive/30 bg-destructive/10 p-3 text-sm text-destructive" role="alert">
              {session.error.message}
            </p>
            <Button className="w-full" disabled={session.isFetching} onClick={() => session.refetch()}>
              {session.isFetching ? <Loader2 className="size-4 animate-spin" aria-hidden="true" /> : <RefreshCw className="size-4" aria-hidden="true" />}
              {t("auth.retry")}
            </Button>
          </CardContent>
        </Card>
      </main>
    );
  }

  const {
    authenticated,
    avatar_url,
    can_sign_out,
    display_name,
    email,
    mode,
    platform_admin,
    project_roles,
    providers,
    user_id,
    username,
  } = session.data;
  if (!authenticated) {
    return <LoginWindow mode={mode} providers={providers ?? []} sessionExpired={authRequiredNotice} />;
  }

  const viewer: Viewer = {
    userId: user_id ?? null,
    username: username ?? null,
    email: email ?? null,
    avatarUrl: avatar_url ?? null,
    name: display_name ?? t("coreUi.shell.signedIn"),
    admin: platform_admin,
    projectRoles: project_roles ?? [],
    mode,
    canSignOut: Boolean(can_sign_out ?? mode === "oidc"),
  };

  return (
    <WorkspaceLayoutProvider>
      <SignedInShell viewer={viewer} />
    </WorkspaceLayoutProvider>
  );
}

function SignedInShell({ viewer }: { viewer: Viewer }) {
  const { t } = useI18n();
  const { fullWidth, sidebarCollapsed, toggleSidebarCollapsed, expandSidebar } = useWorkspaceLayout();
  const [activeSection, setActiveSection] = React.useState<SectionId>(() => {
    if (typeof window === "undefined") return "overview";
    return parseSectionFromLocation(window.location.pathname, window.location.hash, viewer.admin) ?? "overview";
  });
  const [selectedProjectId, setSelectedProjectId] = React.useState<string>(() => {
    try {
      return window.localStorage.getItem(PROJECT_STORAGE_KEY) ?? "";
    } catch {
      return "";
    }
  });
  const [mobileNavOpen, setMobileNavOpen] = React.useState(false);
  const [creatingProject, setCreatingProject] = React.useState(false);

  React.useEffect(() => {
    const resolved = parseSectionFromLocation(window.location.pathname, window.location.hash, viewer.admin) ?? "overview";
    const expectedPath = pathForSection(resolved);
    if (window.location.pathname !== expectedPath || window.location.hash) {
      window.history.replaceState(null, "", `${expectedPath}${window.location.search}`);
    }

    const syncFromLocation = () => {
      const next = parseSectionFromLocation(window.location.pathname, window.location.hash, viewer.admin) ?? "overview";
      setActiveSection(next);
    };
    window.addEventListener("popstate", syncFromLocation);
    window.addEventListener("hashchange", syncFromLocation);
    return () => {
      window.removeEventListener("popstate", syncFromLocation);
      window.removeEventListener("hashchange", syncFromLocation);
    };
  }, [viewer.admin]);

  React.useEffect(() => {
    const meta = SECTION_META[activeSection];
    const label = meta ? t(meta.labelKey) : t("header.appTitleSuffix");
    document.title = `${label} · ${t("header.appTitleSuffix")}`;
  }, [activeSection, t]);

  const projects = useProjects();
  const queryClient = useQueryClient();
  const fetchingCount = useIsFetching();
  const isRefreshing = fetchingCount > 0;

  const projectList = projects.data ?? [];
  const activeProject = projectList.find((p) => p.id === selectedProjectId) ?? projectList[0];
  const projectId = activeProject?.id ?? "";
  const activeProjectMembership = viewer.projectRoles.find((r) => r.project_id === projectId) ?? null;
  const activePermissions = activeProjectMembership?.effective_permissions ?? [];
  const activeRoleName =
    activeProjectMembership?.role_name ?? (activePermissions.length > 0 ? t("coreUi.shell.customPermissions") : null);
  const activeIsMemberAdmin = viewer.admin || activePermissions.includes("member.manage");
  const activeProjectScope: "all" | "own" =
    activeIsMemberAdmin ? "all" : (activeProjectMembership?.scope ?? "all");
  const canOperate =
    viewer.admin ||
    activePermissions.some((perm) =>
      ["vm.operate", "vm.provision", "network.manage", "security_group.manage", "disk.manage"].includes(perm)
    );

  useLiveEvents({
    projectId: viewer.admin ? undefined : projectId || undefined,
    admin: viewer.admin,
    enabled: viewer.admin || Boolean(projectId),
  });

  const handleSelectProject = React.useCallback((id: string) => {
    setSelectedProjectId(id);
    try {
      window.localStorage.setItem(PROJECT_STORAGE_KEY, id);
    } catch {
      // Ignore storage access errors.
    }
  }, []);

  const handleNavigate = React.useCallback((section: SectionId) => {
    setActiveSection(section);
    setMobileNavOpen(false);
    if (typeof window !== "undefined") {
      const targetPath = pathForSection(section);
      const nextUrl = `${targetPath}${window.location.search}`;
      if (window.location.pathname !== targetPath || window.location.hash) {
        window.history.pushState({ section }, "", nextUrl);
      }
    }
    window.scrollTo({ top: 0, behavior: "smooth" });
  }, []);

  const handleRefresh = React.useCallback(async () => {
    await queryClient.invalidateQueries();
  }, [queryClient]);

  const workspaceReady = Boolean(projectId);

  return (
    <div className="flex min-h-screen flex-col bg-background">
      <SiteHeader
        section={activeSection}
        projectName={activeProject?.name}
        projectRole={activeRoleName}
        viewer={viewer}
        isRefreshing={isRefreshing}
        onRefresh={handleRefresh}
        onMenuClick={() => setMobileNavOpen(true)}
        onHomeClick={() => handleNavigate("overview")}
        onNavigate={handleNavigate}
      />

      <div className="flex flex-1 pt-14">
        <SiteSidebar
          active={activeSection}
          projectId={projectId}
          projects={projectList}
          admin={viewer.admin}
          collapsed={sidebarCollapsed}
          onToggleCollapsed={toggleSidebarCollapsed}
          onExpandSidebar={expandSidebar}
          onSelectProject={handleSelectProject}
          onNewProject={() => setCreatingProject(true)}
          onNavigate={handleNavigate}
          className="fixed bottom-0 left-0 top-14 hidden lg:flex"
        />

        <div className={cn("flex min-w-0 flex-1 flex-col transition-[padding] duration-150", sidebarCollapsed ? "lg:pl-16" : "lg:pl-60")}>
          <main className="flex-1">
            <div className={cn("mx-auto w-full px-3 py-5 sm:px-5 lg:px-6", !fullWidth && "max-w-[1480px]")}>
              {projects.isPending ? (
                <div className="flex items-center gap-2 py-12 text-sm text-muted-foreground">
                  <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                  {t("common.loading")}
                </div>
              ) : projects.isError ? (
                <p className="rounded-lg border border-destructive/30 bg-destructive/10 p-4 text-sm text-destructive" role="alert">
                  {projects.error.message}
                </p>
              ) : !workspaceReady && !SECTION_META[activeSection]?.adminOnly ? (
                <Card className="shadow-xs">
                  <EmptyState
                    icon={Plus}
                    title={t("shell.noProjectTitle")}
                    description={t("shell.noProjectDescription")}
                    action={
                      viewer.admin ? (
                        <Button onClick={() => setCreatingProject(true)}>
                          <Plus className="size-4" aria-hidden="true" />
                          {t("nav.newProject")}
                        </Button>
                      ) : null
                    }
                  />
                </Card>
              ) : (
                <>
                  {activeSection === "overview" && (
                    <OverviewSection
                      projectId={projectId}
                      projectName={activeProject?.name ?? ""}
                      admin={viewer.admin}
                      permissions={activePermissions}
                      onNavigate={handleNavigate}
                    />
                  )}
                  {activeSection === "workloads" && (
                    <WorkloadsSection
                      projectId={projectId}
                      admin={viewer.admin}
                      canOperate={canOperate}
                      projectRole={activeRoleName}
                      projectPermissions={activePermissions}
                      projectScope={activeProjectScope}
                      currentUserId={viewer.userId}
                      onNavigate={handleNavigate}
                    />
                  )}
                  {activeSection === "folders" && <FoldersSection projectId={projectId} canOperate={canOperate} />}
                  {activeSection === "vapps" && <VappsSection projectId={projectId} canOperate={canOperate} />}
                  {activeSection === "tags" && (
                    <TagsSection projectId={projectId} admin={viewer.admin} canOperate={canOperate} />
                  )}
                  {activeSection === "images" && (
                    <ImagesSection projectId={projectId} admin={viewer.admin} onNavigate={handleNavigate} />
                  )}
                  {activeSection === "templates" && <TemplatesSection projectId={projectId} admin={viewer.admin} />}
                  {activeSection === "content-libraries" && (
                    <ContentLibrariesSection
                      projectId={projectId}
                      canManage={viewer.admin || canOperate}
                      admin={viewer.admin}
                      onNavigate={handleNavigate}
                    />
                  )}
                  {activeSection === "customization-specs" && (
                    <CustomizationSpecsSection projectId={projectId} canManage={viewer.admin || canOperate} />
                  )}
                  {activeSection === "disks" && (
                    <DisksSection
                      projectId={projectId}
                      projectName={activeProject?.name ?? ""}
                      admin={viewer.admin}
                      permissions={activePermissions}
                      currentUserId={viewer.userId}
                      onNavigate={handleNavigate}
                    />
                  )}
                  {activeSection === "isos" && (
                    <IsosOvaSection projectId={projectId} admin={viewer.admin} onNavigate={handleNavigate} />
                  )}
                  {activeSection === "networking" && <NetworkingSection admin={viewer.admin} />}
                  {activeSection === "vds" && <VdsSection admin={viewer.admin} />}
                  {activeSection === "ipam" && (
                    <IpamSection projectId={projectId} canOperate={canOperate} currentUserId={viewer.userId} />
                  )}
                  {activeSection === "security-groups" && (
                    <SecurityGroupsSection
                      projectId={projectId}
                      admin={viewer.admin}
                      canOperate={canOperate}
                      currentUserId={viewer.userId}
                    />
                  )}
                  {activeSection === "monitoring" && <MonitoringSection projectId={projectId} admin={viewer.admin} />}
                  {activeSection === "automation" && <AutomationSection projectId={projectId} admin={viewer.admin} />}
                  {activeSection === "profiles" && <ProfilesSection admin={viewer.admin} />}
                  {viewer.admin && activeSection === "api-tokens" && <ApiTokensSection admin={viewer.admin} />}
                  {activeSection === "ssh-keys" && <SshKeysSection projectId={projectId} admin={viewer.admin} />}
                  {activeSection === "snippets" && <SnippetsSection projectId={projectId} admin={viewer.admin} />}
                  {activeSection === "backup-targets" && <BackupTargetsSection projectId={projectId} admin={viewer.admin} />}
                  {activeSection === "tenancy" && <TenancySection projectId={projectId} admin={viewer.admin} />}
                  {activeSection === "access-acls" && (
                    <AccessAclsSection
                      projectId={projectId}
                      projectName={activeProject?.name ?? ""}
                      currentUserId={viewer.userId}
                      admin={viewer.admin}
                      activeRoleName={activeRoleName}
                      activeScope={activeProjectScope}
                      activeDirectPermissions={activeProjectMembership?.permissions ?? []}
                      activeEffectivePermissions={activePermissions}
                    />
                  )}
                  {activeSection === "tasks" && <TasksSection projectId={projectId} admin={viewer.admin} />}
                  {activeSection === "activity" && <ActivitySection projectId={projectId} />}
                  {viewer.admin && activeSection === "clusters" && <ClustersSection onNavigate={handleNavigate} />}
                  {viewer.admin && activeSection === "cluster-resilience" && <ClusterResilienceSection />}
                  {viewer.admin && activeSection === "host-compliance" && <HostComplianceSection />}
                  {viewer.admin && activeSection === "nodes" && <NodesSection onNavigate={handleNavigate} />}
                  {viewer.admin && activeSection === "storage" && <StoragePoolsSection admin={viewer.admin} />}
                  {viewer.admin && activeSection === "storage-policies" && <StoragePoliciesSection admin={viewer.admin} />}
                  {viewer.admin && activeSection === "bonds" && <HostBondsSection admin={viewer.admin} />}
                  {viewer.admin && activeSection === "discovered-vms" && (
                    <DiscoveredVmsSection projects={projectList} onAdopted={(pid) => { handleSelectProject(pid); handleNavigate("workloads"); }} />
                  )}
                  {viewer.admin && activeSection === "events" && <EventsSection />}
                  {viewer.admin && activeSection === "users" && <UsersSection currentUserId={viewer.userId} />}
                  {viewer.admin && activeSection === "identity-rbac" && <IdentityRbacSection />}
                  {viewer.admin && activeSection === "custom-roles" && <CustomRolesSection />}
                  {viewer.admin && activeSection === "kms-federation" && <KmsFederationSection projectId={projectId} />}
                  {viewer.admin && activeSection === "ha" && <HaClusterSection />}
                </>
              )}
            </div>
          </main>

        </div>
      </div>

      <Sheet open={mobileNavOpen} onOpenChange={setMobileNavOpen}>
        <SheetContent side="left" className="w-64 gap-0 p-0">
          <SheetHeader className="sr-only">
            <SheetTitle>{t("coreUi.shell.navigationTitle")}</SheetTitle>
            <SheetDescription className="sr-only">{t("coreUi.shell.navigationDesc")}</SheetDescription>
          </SheetHeader>
          <SiteSidebar
            active={activeSection}
            projectId={projectId}
            projects={projectList}
            admin={viewer.admin}
            onSelectProject={handleSelectProject}
            onNewProject={() => {
              setMobileNavOpen(false);
              setCreatingProject(true);
            }}
            onNavigate={handleNavigate}
            className="inset-auto static top-auto h-full"
          />
        </SheetContent>
      </Sheet>

      {viewer.admin ? (
        <NewProjectDialog
          open={creatingProject}
          onOpenChange={setCreatingProject}
          onCreated={(id) => {
            handleSelectProject(id);
            handleNavigate("overview");
          }}
        />
      ) : null}
    </div>
  );
}

function NewProjectDialog({
  open,
  onOpenChange,
  onCreated,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreated: (projectId: string) => void;
}) {
  const { t } = useI18n();
  const [name, setName] = React.useState("");
  const [maxVms, setMaxVms] = React.useState(100);
  const [maxVcpus, setMaxVcpus] = React.useState(1024);
  const [maxMemoryGib, setMaxMemoryGib] = React.useState(1024);
  const create = useCreateProject();
  const { toast } = useToast();

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t("nav.createProjectTitle")}</DialogTitle>
          <DialogDescription>{t("nav.createProjectDescription")}</DialogDescription>
        </DialogHeader>
        <form
          className="space-y-4"
          onSubmit={(event) => {
            event.preventDefault();
            create.mutate(
              { name, maxVms, maxVcpus, maxMemoryBytes: Math.round(maxMemoryGib * GIB) },
              {
                onSuccess: (created) => {
                  toast({ title: t("shell.creatingProjectTitle"), description: created.name });
                  setName("");
                  onOpenChange(false);
                  onCreated(created.id);
                },
                onError: (error) => {
                  toast({ title: t("shell.creatingProjectErrorTitle"), description: error.message, variant: "destructive" });
                },
              }
            );
          }}
        >
          <Field label={t("common.name")} htmlFor="new-project-name" required>
            <Input
              id="new-project-name"
              value={name}
              maxLength={128}
              placeholder={t("nav.projectNamePlaceholder")}
              onChange={(event) => setName(event.target.value)}
            />
          </Field>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <Field label={t("coreUi.project.maxVms")} htmlFor="new-project-vms" required>
              <Input
                id="new-project-vms"
                type="number"
                min={0}
                value={maxVms}
                onChange={(event) => setMaxVms(Number(event.target.value))}
                className="tabular-nums"
              />
            </Field>
            <Field label={t("coreUi.project.maxVcpus")} htmlFor="new-project-vcpus" required>
              <Input
                id="new-project-vcpus"
                type="number"
                min={0}
                value={maxVcpus}
                onChange={(event) => setMaxVcpus(Number(event.target.value))}
                className="tabular-nums"
              />
            </Field>
            <Field label={t("coreUi.project.maxRam")} htmlFor="new-project-ram" required>
              <UnitInput
                id="new-project-ram"
                type="number"
                min={0}
                unit={t("units.gib")}
                value={maxMemoryGib}
                onChange={(event) => setMaxMemoryGib(Number(event.target.value))}
              />
            </Field>
          </div>
          {create.isError ? (
            <p className="text-sm text-destructive" role="alert">
              {create.error.message}
            </p>
          ) : null}
          <DialogFooter className="pt-2">
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              {t("common.cancel")}
            </Button>
            <Button type="submit" disabled={!name.trim() || create.isPending}>
              {create.isPending ? <Loader2 className="size-4 animate-spin" aria-hidden="true" /> : null}
              {t("nav.createProjectTitle")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
