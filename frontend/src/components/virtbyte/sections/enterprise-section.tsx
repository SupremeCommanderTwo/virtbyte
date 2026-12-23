"use client";

import * as React from "react";
import { Download, KeyRound, Receipt, RefreshCw, ShieldCheck, Trash2, Users } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/hooks/use-toast";
import {
  useCreateIdentityProvider,
  useDeleteIdentityProvider,
  useIdentityProviders,
  useSampleTenancy,
  useShowback,
  useTenancyOverview,
  useTestIdentityProvider,
  useUpdateProjectQuotas,
} from "@/queries/enterprise";
import { useHaStatus, useStepDownHaRole } from "@/queries/operations-ha";
import { Field } from "../form-bits";
import { useI18n } from "../i18n-provider";
import { SectionHeader } from "../section-header";
import { QueryErrorState } from "../query-error-state";
import { StatCard } from "../stat-card";
import { StatusBadge } from "../status-badge";
import { ProjectUserQuotasCard } from "../user-quotas-panel";

export function TenancySection({ projectId, admin }: { projectId: string; admin: boolean }) {
  const { t, formatBytes } = useI18n();
  const { toast } = useToast();
  const overviewQuery = useTenancyOverview(projectId);
  const showbackQuery = useShowback(projectId);
  const sampleMut = useSampleTenancy(projectId);
  const updateQuotas = useUpdateProjectQuotas(projectId);

  const [snapGib, setSnapGib] = React.useState("100");
  const [backupGib, setBackupGib] = React.useState("200");

  const data = overviewQuery.data;
  const snapPct = data && data.snapshot_quota_bytes > 0 ? Math.min(100, (data.snapshot_used_bytes / data.snapshot_quota_bytes) * 100) : 0;
  const backupPct = data && data.backup_quota_bytes > 0 ? Math.min(100, (data.backup_used_bytes / data.backup_quota_bytes) * 100) : 0;

  return (
    <div className="space-y-5">
      <SectionHeader
        eyebrow={t("sections.eyebrows.operations")}
        title={t("nav.sections.tenancy")}
        description={t("sections.descriptions.tenancy")}
        actions={
          admin ? (
            <Button
              size="sm"
              disabled={sampleMut.isPending}
              onClick={() =>
                sampleMut.mutate(undefined, {
                  onSuccess: () => toast({ title: t("platformIdentity.tenancy.toastSampleRecorded") }),
                })
              }
            >
              <RefreshCw className="size-3.5" aria-hidden="true" />
              {t("platformIdentity.tenancy.recordSampleNow")}
            </Button>
          ) : null
        }
      />

      {data ? (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <StatCard label={t("platformIdentity.tenancy.managedVms")} value={String(data.vm_count)} icon={Receipt} />
          <StatCard
            label={t("platformIdentity.tenancy.allocatedVcpus")}
            value={String(data.running_vcpus)}
            icon={Receipt}
          />
          <StatCard
            label={t("platformIdentity.tenancy.snapshotFootprint")}
            value={`${formatBytes(data.snapshot_used_bytes)} / ${formatBytes(data.snapshot_quota_bytes)}`}
            icon={Receipt}
          />
          <StatCard
            label={t("platformIdentity.tenancy.backupFootprint")}
            value={`${formatBytes(data.backup_used_bytes)} / ${formatBytes(data.backup_quota_bytes)}`}
            icon={Receipt}
          />
        </div>
      ) : null}

      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader className="border-b pb-4">
            <CardTitle>{t("platformIdentity.tenancy.quotasTitle")}</CardTitle>
            <CardDescription>{t("platformIdentity.tenancy.quotasDesc")}</CardDescription>
          </CardHeader>
          <CardContent className="space-y-5 pt-5">
            <div className="space-y-2">
              <div className="flex justify-between text-xs">
                <span>{t("platformIdentity.tenancy.snapshotQuotaUtil")}</span>
                <span className="font-mono">{snapPct.toFixed(1)}%</span>
              </div>
              <Progress value={snapPct} />
            </div>
            <div className="space-y-2">
              <div className="flex justify-between text-xs">
                <span>{t("platformIdentity.tenancy.backupQuotaUtil")}</span>
                <span className="font-mono">{backupPct.toFixed(1)}%</span>
              </div>
              <Progress value={backupPct} />
            </div>

            {admin ? (
              <div className="flex flex-wrap items-end gap-2 border-t pt-4">
                <Field label={t("platformIdentity.tenancy.maxSnapshotGib")} className="w-36">
                  <Input type="number" min={1} value={snapGib} onChange={(e) => setSnapGib(e.target.value)} />
                </Field>
                <Field label={t("platformIdentity.tenancy.maxBackupGib")} className="w-36">
                  <Input type="number" min={1} value={backupGib} onChange={(e) => setBackupGib(e.target.value)} />
                </Field>
                <Button
                  size="sm"
                  disabled={updateQuotas.isPending}
                  onClick={() =>
                    updateQuotas.mutate(
                      { max_snapshot_bytes: Number(snapGib) * 1024 ** 3, max_backup_bytes: Number(backupGib) * 1024 ** 3 },
                      {
                        onSuccess: () => toast({ title: t("platformIdentity.tenancy.toastQuotasUpdated") }),
                        onError: (e) =>
                          toast({
                            variant: "destructive",
                            title: t("platformIdentity.tenancy.toastFailed"),
                            description: e.message,
                          }),
                      }
                    )
                  }
                >
                  {t("platformIdentity.tenancy.saveQuotas")}
                </Button>
              </div>
            ) : null}
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="border-b pb-4">
            <CardTitle>{t("platformIdentity.tenancy.showbackTitle")}</CardTitle>
            <CardDescription>
              {t("platformIdentity.tenancy.showbackDesc", {
                currency: showbackQuery.data?.currency ?? "USD",
                total: (Number(showbackQuery.data?.total_cents ?? 0) / 100).toFixed(2),
              })}
            </CardDescription>
          </CardHeader>
          <CardContent className="p-0">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("platformIdentity.tenancy.colResource")}</TableHead>
                  <TableHead>{t("platformIdentity.tenancy.colQuantity")}</TableHead>
                  <TableHead>{t("platformIdentity.tenancy.colRate")}</TableHead>
                  <TableHead className="pr-6 text-right">{t("platformIdentity.tenancy.colCost")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {(showbackQuery.data?.lines ?? []).map((line) => (
                  <TableRow key={line.resource}>
                    <TableCell className="pl-6 font-medium">{line.resource}</TableCell>
                    <TableCell className="font-mono text-xs">{line.quantity_hours} {line.unit}</TableCell>
                    <TableCell className="font-mono text-xs">{line.rate_cents}¢</TableCell>
                    <TableCell className="pr-6 text-right font-mono text-xs">${(line.cost_cents / 100).toFixed(2)}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      </div>

      <ProjectUserQuotasCard projectId={projectId} admin={admin} />
    </div>
  );
}

export function IdentityRbacSection() {
  const { t } = useI18n();
  const { toast } = useToast();
  const providersQuery = useIdentityProviders();
  const createProvider = useCreateIdentityProvider();
  const deleteProvider = useDeleteIdentityProvider();
  const testProvider = useTestIdentityProvider();

  const [provName, setProvName] = React.useState("keycloak-sso");
  const [provKind, setProvKind] = React.useState<"oidc" | "ldap" | "saml">("oidc");
  const [oidcPreset, setOidcPreset] = React.useState<"keycloak" | "adfs" | "generic">("keycloak");
  const [oidcIssuer, setOidcIssuer] = React.useState("https://keycloak.example.org/realms/virtbyte");
  const [oidcClientId, setOidcClientId] = React.useState("virtbyte");
  const [oidcClientSecret, setOidcClientSecret] = React.useState("");
  const [oidcScopes, setOidcScopes] = React.useState("openid profile email");
  const [oidcResource, setOidcResource] = React.useState("");
  const [oidcAdminGroups, setOidcAdminGroups] = React.useState("");
  const [oidcCaPem, setOidcCaPem] = React.useState("");
  const [ldapUrl, setLdapUrl] = React.useState("ldaps://ad.example.org:636");
  const [baseDn, setBaseDn] = React.useState("dc=example,dc=org");
  const [samlEntity, setSamlEntity] = React.useState("https://idp.example.org/app");
  const [samlSso, setSamlSso] = React.useState("https://idp.example.org/sso");

  const applyOidcPreset = (preset: "keycloak" | "adfs" | "generic") => {
    setOidcPreset(preset);
    if (preset === "keycloak") {
      setProvName("Keycloak");
      setOidcIssuer("https://keycloak.example.org/realms/virtbyte");
      setOidcScopes("openid profile email");
      setOidcResource("");
    } else if (preset === "adfs") {
      setProvName("AD FS");
      setOidcIssuer("https://adfs.example.org/adfs");
      setOidcScopes("openid profile email");
      setOidcResource("virtbyte");
    } else {
      setProvName(t("platformIdentity.identity.presetCorporateOidc"));
      setOidcScopes("openid profile email");
      setOidcResource("");
    }
  };

  const buildProviderConfig = () => {
    if (provKind === "ldap") {
      return { url: ldapUrl, base_dn: baseDn };
    }
    if (provKind === "saml") {
      return { entity_id: samlEntity, sso_url: samlSso };
    }
    const adminGroups = oidcAdminGroups
      .split(",")
      .map((item) => item.trim())
      .filter(Boolean);
    return {
      preset: oidcPreset,
      issuer: oidcIssuer.trim(),
      client_id: oidcClientId.trim(),
      ...(oidcClientSecret.trim() ? { client_secret: oidcClientSecret.trim() } : {}),
      ...(oidcScopes.trim() ? { scopes: oidcScopes.trim() } : {}),
      ...(oidcResource.trim() ? { resource: oidcResource.trim() } : {}),
      ...(oidcCaPem.trim() ? { ca_pem: oidcCaPem.trim() } : {}),
      ...(adminGroups.length > 0 ? { admin_groups: adminGroups } : {}),
    };
  };

  return (
    <div className="space-y-8">
      <SectionHeader
        eyebrow={t("sections.eyebrows.identity")}
        title={t("nav.sections.identity-rbac")}
        description={t("sections.descriptions.identity-rbac")}
        actions={
          <div className="flex gap-2">
            <Button variant="outline" size="sm" asChild>
              <a href="/api/v1/audit/export?format=csv" download>
                <Download className="size-3.5" aria-hidden="true" />
                {t("platformIdentity.identity.exportAuditCsv")}
              </a>
            </Button>
            <Button variant="outline" size="sm" asChild>
              <a href="/api/v1/audit/export?format=json" download>
                <Download className="size-3.5" aria-hidden="true" />
                {t("platformIdentity.identity.exportJson")}
              </a>
            </Button>
          </div>
        }
      />

      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader className="border-b pb-4">
            <CardTitle className="flex items-center gap-2">
              <Users className="size-4 text-primary" aria-hidden="true" />
              {t("platformIdentity.identity.providersTitle", { count: (providersQuery.data ?? []).length })}
            </CardTitle>
            <CardDescription>{t("platformIdentity.identity.providersDesc")}</CardDescription>
          </CardHeader>
          <CardContent className="space-y-4 pt-5">
            <div className="grid gap-2 sm:grid-cols-2">
              <Field label={t("platformIdentity.identity.providerNameLabel")}>
                <Input value={provName} onChange={(e) => setProvName(e.target.value)} />
              </Field>
              <Field label={t("platformIdentity.identity.kindLabel")}>
                <Select value={provKind} onValueChange={(v) => setProvKind(v as "oidc" | "ldap" | "saml")}>
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="oidc">{t("platformIdentity.identity.kindOidc")}</SelectItem>
                    <SelectItem value="ldap">{t("platformIdentity.identity.kindLdap")}</SelectItem>
                    <SelectItem value="saml">{t("platformIdentity.identity.kindSaml")}</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
              {provKind === "oidc" ? (
                <>
                  <Field label={t("platformIdentity.identity.presetLabel")}>
                    <Select value={oidcPreset} onValueChange={(v) => applyOidcPreset(v as "keycloak" | "adfs" | "generic")}>
                      <SelectTrigger>
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="keycloak">{t("platformIdentity.identity.presetKeycloak")}</SelectItem>
                        <SelectItem value="adfs">{t("platformIdentity.identity.presetAdfs")}</SelectItem>
                        <SelectItem value="generic">{t("platformIdentity.identity.presetGeneric")}</SelectItem>
                      </SelectContent>
                    </Select>
                  </Field>
                  <Field label={t("platformIdentity.identity.clientIdLabel")}>
                    <Input value={oidcClientId} onChange={(e) => setOidcClientId(e.target.value)} />
                  </Field>
                  <Field label={t("platformIdentity.identity.issuerUrlLabel")} className="sm:col-span-2">
                    <Input value={oidcIssuer} onChange={(e) => setOidcIssuer(e.target.value)} />
                  </Field>
                  <Field label={t("platformIdentity.identity.clientSecretLabel")}>
                    <Input
                      type="password"
                      value={oidcClientSecret}
                      onChange={(e) => setOidcClientSecret(e.target.value)}
                      placeholder={t("platformIdentity.identity.clientSecretPlaceholder")}
                    />
                  </Field>
                  <Field label={t("platformIdentity.identity.scopesLabel")}>
                    <Input value={oidcScopes} onChange={(e) => setOidcScopes(e.target.value)} />
                  </Field>
                  <Field label={t("platformIdentity.identity.adfsResourceLabel")}>
                    <Input
                      value={oidcResource}
                      onChange={(e) => setOidcResource(e.target.value)}
                      placeholder={t("platformIdentity.identity.adfsResourcePlaceholder")}
                    />
                  </Field>
                  <Field label={t("platformIdentity.identity.adminGroupsLabel")}>
                    <Input
                      value={oidcAdminGroups}
                      onChange={(e) => setOidcAdminGroups(e.target.value)}
                      placeholder="virtbyte-admins"
                    />
                  </Field>
                  <Field label={t("platformIdentity.identity.caPemLabel")} className="sm:col-span-2">
                    <Textarea
                      rows={3}
                      value={oidcCaPem}
                      onChange={(e) => setOidcCaPem(e.target.value)}
                      placeholder={t("platformIdentity.identity.caPemPlaceholder")}
                      className="font-mono text-xs"
                    />
                  </Field>
                </>
              ) : provKind === "ldap" ? (
                <>
                  <Field label={t("platformIdentity.identity.ldapUrlLabel")}>
                    <Input value={ldapUrl} onChange={(e) => setLdapUrl(e.target.value)} />
                  </Field>
                  <Field label={t("platformIdentity.identity.baseDnLabel")}>
                    <Input value={baseDn} onChange={(e) => setBaseDn(e.target.value)} />
                  </Field>
                </>
              ) : (
                <>
                  <Field label={t("platformIdentity.identity.entityIdLabel")}>
                    <Input value={samlEntity} onChange={(e) => setSamlEntity(e.target.value)} />
                  </Field>
                  <Field label={t("platformIdentity.identity.ssoUrlLabel")}>
                    <Input value={samlSso} onChange={(e) => setSamlSso(e.target.value)} />
                  </Field>
                </>
              )}
              <div className="sm:col-span-2">
                <Button
                  size="sm"
                  disabled={createProvider.isPending}
                  onClick={() =>
                    createProvider.mutate(
                      {
                        name: provName,
                        kind: provKind,
                        config: buildProviderConfig(),
                      },
                      {
                        onSuccess: () => toast({ title: t("platformIdentity.identity.toastProviderAdded") }),
                        onError: (e) =>
                          toast({
                            variant: "destructive",
                            title: t("platformIdentity.identity.toastFailed"),
                            description: e.message,
                          }),
                      }
                    )
                  }
                >
                  {t("platformIdentity.identity.addProvider")}
                </Button>
              </div>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="border-b pb-4">
            <CardTitle className="flex items-center gap-2">
              <ShieldCheck className="size-4 text-primary" aria-hidden="true" />
              {t("platformIdentity.identity.configuredTitle", { count: (providersQuery.data ?? []).length })}
            </CardTitle>
            <CardDescription>{t("platformIdentity.identity.configuredDesc")}</CardDescription>
          </CardHeader>
          <CardContent className="space-y-2 pt-5">
            {(providersQuery.data ?? []).length === 0 ? (
              <p className="py-6 text-center text-sm text-muted-foreground">
                {t("platformIdentity.identity.emptyProviders")}
              </p>
            ) : (
              (providersQuery.data ?? []).map((p) => (
                <div key={p.id} className="flex items-center justify-between rounded-lg border p-3 text-sm">
                  <div className="min-w-0">
                    <p className="truncate font-medium">{p.name}</p>
                    <p className="truncate font-mono text-xs text-muted-foreground">
                      {p.kind.toUpperCase()}
                      {typeof p.config?.issuer === "string" && p.config.issuer ? ` · ${p.config.issuer}` : ""}
                      {typeof p.config?.url === "string" && p.config.url ? ` · ${p.config.url}` : ""}
                    </p>
                  </div>
                  <div className="flex items-center gap-1">
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() =>
                        testProvider.mutate(p.id, {
                          onSuccess: (res) =>
                            toast({
                              variant: res.ok ? "default" : "destructive",
                              title: res.ok
                                ? t("platformIdentity.identity.toastValidationOk")
                                : t("platformIdentity.identity.toastValidationFailed"),
                              description: res.detail,
                            }),
                          onError: (e) =>
                            toast({
                              variant: "destructive",
                              title: t("platformIdentity.identity.toastTestFailed"),
                              description: e.message,
                            }),
                        })
                      }
                    >
                      {t("platformIdentity.identity.testBtn")}
                    </Button>
                    <Button size="icon" variant="ghost" onClick={() => deleteProvider.mutate(p.id)}>
                      <Trash2 className="size-3.5 text-destructive" aria-hidden="true" />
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

export function HaClusterSection() {
  const { t, formatAge } = useI18n();
  const { toast } = useToast();
  const haQuery = useHaStatus();
  const stepDown = useStepDownHaRole();
  const data = haQuery.data;

  const header = (
    <SectionHeader
      eyebrow={t("sections.eyebrows.platform")}
      title={t("nav.sections.ha")}
      description={t("sections.descriptions.ha")}
    />
  );

  if (!data) {
    return (
      <div className="space-y-8">
        {header}
        {haQuery.isError ? <QueryErrorState query={haQuery} /> : <p className="text-sm text-muted-foreground">{t("common.loading")}</p>}
      </div>
    );
  }

  return (
    <div className="space-y-8">
      {header}
      {haQuery.isError && <QueryErrorState query={haQuery} />}
      <div className="grid gap-4 sm:grid-cols-3">
        <StatCard
          label={t("platformIdentity.ha.currentBackendReplica")}
          value={data.this_backend_id.slice(0, 8)}
          icon={ShieldCheck}
        />
        <StatCard
          label={t("platformIdentity.ha.multiReplicaStatus")}
          value={
            data.multi_replica_ready
              ? t("platformIdentity.ha.statusReady")
              : t("platformIdentity.ha.statusSingleNode")
          }
          icon={ShieldCheck}
        />
        <StatCard
          label={t("platformIdentity.ha.crossReplicaHmac")}
          value={
            data.cross_replica_console_grants_enabled
              ? t("platformIdentity.ha.statusEnabled")
              : t("platformIdentity.ha.statusDisabled")
          }
          icon={KeyRound}
        />
      </div>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader className="border-b pb-4">
            <CardTitle>{t("platformIdentity.ha.leasesTitle", { count: data.leases.length })}</CardTitle>
            <CardDescription>{t("platformIdentity.ha.leasesDesc")}</CardDescription>
          </CardHeader>
          <CardContent className="p-0">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("platformIdentity.ha.colRole")}</TableHead>
                  <TableHead>{t("platformIdentity.ha.colLeaderReplica")}</TableHead>
                  <TableHead>{t("common.status")}</TableHead>
                  <TableHead className="pr-6 text-right">{t("platformIdentity.ha.colAction")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {data.leases.map((lease) => (
                  <TableRow key={lease.role}>
                    <TableCell className="pl-6 font-mono text-xs">{lease.role}</TableCell>
                    <TableCell className="font-mono text-xs">{lease.leader_id.slice(0, 8)}</TableCell>
                    <TableCell>
                      <StatusBadge status={lease.active ? "active" : "offline"} />
                    </TableCell>
                    <TableCell className="pr-6 text-right">
                      {lease.active && lease.leader_id === data.this_backend_id ? (
                        <Button
                          size="sm"
                          variant="outline"
                          disabled={stepDown.isPending}
                          onClick={() =>
                            stepDown.mutate(lease.role, {
                              onSuccess: () => toast({ title: t("platformIdentity.ha.toastSteppedDown") }),
                            })
                          }
                        >
                          {t("platformIdentity.ha.stepDown")}
                        </Button>
                      ) : null}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="border-b pb-4">
            <CardTitle>{t("platformIdentity.ha.replicasTitle", { count: data.replicas.length })}</CardTitle>
            <CardDescription>{t("platformIdentity.ha.replicasDesc")}</CardDescription>
          </CardHeader>
          <CardContent className="p-0">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("platformIdentity.ha.colReplica")}</TableHead>
                  <TableHead>{t("platformIdentity.ha.colHost")}</TableHead>
                  <TableHead className="pr-6 text-right">{t("platformIdentity.ha.colHeartbeat")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {data.replicas.map((r) => (
                  <TableRow key={r.id}>
                    <TableCell className="pl-6 font-mono text-xs">{r.id.slice(0, 8)}</TableCell>
                    <TableCell className="text-xs">{r.hostname}</TableCell>
                    <TableCell className="pr-6 text-right text-xs text-muted-foreground">{formatAge(r.last_heartbeat_at_unix_ms)}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
