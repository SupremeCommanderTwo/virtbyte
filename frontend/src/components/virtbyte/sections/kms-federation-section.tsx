"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { Globe, HeartHandshake, KeyRound, Lock, Plus, RefreshCw, Send, ShieldCheck, Trash2 } from "lucide-react";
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useToast } from "@/hooks/use-toast";
import { useDisks } from "@/queries/compute";
import {
  useBindDiskEncryption,
  useCreateFederationSite,
  useCreateKmsKey,
  useDeleteFederationSite,
  useDeleteKmsKey,
  useDiskEncryptionBindings,
  useFederationSummary,
  useKmsKeys,
  usePushKmsKeyToHosts,
  useRecordFederationHeartbeat,
  useRotateKmsKey,
} from "@/queries/kms-federation";
import { CheckboxRow, Field } from "../form-bits";
import { useI18n } from "../i18n-provider";
import { SectionHeader } from "../section-header";
import { StatusBadge } from "../status-badge";

type KmsProvider = "local_kms" | "kmip" | "vault";
type EncFormat = "luks" | "luks2" | "qcow";
type SiteRole = "primary" | "secondary" | "witness";

export function KmsFederationSection({ projectId }: { projectId: string }) {
  const { t, formatAbsolute } = useI18n();
  const { toast } = useToast();
  const keysQuery = useKmsKeys();
  const bindingsQuery = useDiskEncryptionBindings(projectId || undefined);
  const disksQuery = useDisks(projectId);
  const fedQuery = useFederationSummary();

  const createKey = useCreateKmsKey();
  const rotateKey = useRotateKmsKey();
  const pushKey = usePushKmsKeyToHosts();
  const deleteKey = useDeleteKmsKey();
  const bindDisk = useBindDiskEncryption();
  const createSite = useCreateFederationSite();
  const deleteSite = useDeleteFederationSite();
  const heartbeatSite = useRecordFederationHeartbeat();

  const keys = React.useMemo(() => keysQuery.data ?? [], [keysQuery.data]);
  const bindings = React.useMemo(() => bindingsQuery.data ?? [], [bindingsQuery.data]);
  const disks = React.useMemo(() => disksQuery.data ?? [], [disksQuery.data]);
  const fed = fedQuery.data;

  const [keyOpen, setKeyOpen] = React.useState(false);
  const [keyName, setKeyName] = React.useState("");
  const [keyProvider, setKeyProvider] = React.useState<KmsProvider>("local_kms");
  const [keyAlias, setKeyAlias] = React.useState("vm-storage-dek");

  const [selectedDiskId, setSelectedDiskId] = React.useState("");
  const [selectedKeyId, setSelectedKeyId] = React.useState("");
  const [encFormat, setEncFormat] = React.useState<EncFormat>("luks");
  const [pushSecrets, setPushSecrets] = React.useState(true);

  const [siteOpen, setSiteOpen] = React.useState(false);
  const [siteName, setSiteName] = React.useState("");
  const [siteRole, setSiteRole] = React.useState<SiteRole>("secondary");
  const [siteRegion, setSiteRegion] = React.useState("eu-central-1");
  const [siteUrl, setSiteUrl] = React.useState("https://dr.virtbyte.local:8000");
  const [siteIsSelf, setSiteIsSelf] = React.useState(false);

  const targetDiskId = selectedDiskId || disks[0]?.id || "";
  const targetKeyId = selectedKeyId || keys[0]?.id || "";

  const handleCreateKey = (e: React.FormEvent) => {
    e.preventDefault();
    if (!keyName.trim() || !keyAlias.trim()) return;
    createKey.mutate(
      {
        project_id: null,
        name: keyName.trim(),
        provider: keyProvider,
        key_alias: keyAlias.trim(),
        cipher: "aes-256-xts",
      },
      {
        onSuccess: (created) => {
          setKeyOpen(false);
          setKeyName("");
          toast({ title: t("platformIdentity.kmsFederation.toastKeyCreatedTitle"), description: created.name });
        },
        onError: (err) =>
          toast({
            variant: "destructive",
            title: t("platformIdentity.kmsFederation.toastCreateFailedTitle"),
            description:
              err instanceof Error ? err.message : t("platformIdentity.kmsFederation.toastCreateFailedDesc"),
          }),
      }
    );
  };

  const handleBindDisk = (e: React.FormEvent) => {
    e.preventDefault();
    if (!targetDiskId || !targetKeyId) return;
    bindDisk.mutate(
      {
        diskId: targetDiskId,
        body: { kms_key_id: targetKeyId, format: encFormat, push_secrets_to_hosts: pushSecrets },
      },
      {
        onSuccess: (res) =>
          toast({
            title: t("platformIdentity.kmsFederation.toastBindSuccessTitle"),
            description: t("platformIdentity.kmsFederation.toastBindSuccessDesc", {
              format: res.format.toUpperCase(),
              cipher: res.cipher,
              nodes: res.synced_nodes,
            }),
          }),
        onError: (err) =>
          toast({
            variant: "destructive",
            title: t("platformIdentity.kmsFederation.toastBindFailedTitle"),
            description:
              err instanceof Error ? err.message : t("platformIdentity.kmsFederation.toastBindFailedDesc"),
          }),
      }
    );
  };

  const handleCreateSite = (e: React.FormEvent) => {
    e.preventDefault();
    if (!siteName.trim() || !siteRegion.trim() || !siteUrl.trim()) return;
    createSite.mutate(
      {
        name: siteName.trim(),
        role: siteRole,
        region: siteRegion.trim(),
        api_url: siteUrl.trim(),
        is_self: siteIsSelf,
      },
      {
        onSuccess: (created) => {
          setSiteOpen(false);
          setSiteName("");
          toast({ title: t("platformIdentity.kmsFederation.toastSiteRegisteredTitle"), description: created.name });
        },
        onError: (err) =>
          toast({
            variant: "destructive",
            title: t("platformIdentity.kmsFederation.toastRegFailedTitle"),
            description: err instanceof Error ? err.message : t("platformIdentity.kmsFederation.toastRegFailedDesc"),
          }),
      }
    );
  };

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.identity")}
        title={t("nav.sections.kms-federation")}
        description={t("sections.descriptions.kms-federation")}
      />

      <Tabs defaultValue="kms" className="space-y-4">
        <TabsList>
          <TabsTrigger value="kms" className="gap-1.5">
            <KeyRound className="size-3.5" aria-hidden="true" />
            {t("platformIdentity.kmsFederation.tabKms")}
          </TabsTrigger>
          <TabsTrigger value="federation" className="gap-1.5">
            <Globe className="size-3.5" aria-hidden="true" />
            {t("platformIdentity.kmsFederation.tabFederation")}
          </TabsTrigger>
        </TabsList>

        <TabsContent value="kms" className="space-y-6">
          <Card>
            <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
              <div>
                <CardTitle className="text-base">
                  {t("platformIdentity.kmsFederation.vaultTitle", { count: keys.length })}
                </CardTitle>
                <CardDescription>{t("platformIdentity.kmsFederation.vaultDesc")}</CardDescription>
              </div>
              <Button type="button" size="sm" onClick={() => setKeyOpen(true)}>
                <Plus className="size-3.5" aria-hidden="true" />
                {t("platformIdentity.kmsFederation.newKmsKey")}
              </Button>
            </CardHeader>
            <CardContent>
              {keys.length === 0 ? (
                <p className="text-sm text-muted-foreground">{t("platformIdentity.kmsFederation.noKeysYet")}</p>
              ) : (
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>{t("platformIdentity.kmsFederation.colKey")}</TableHead>
                      <TableHead>{t("platformIdentity.kmsFederation.colProvider")}</TableHead>
                      <TableHead>{t("platformIdentity.kmsFederation.colSecretUuid")}</TableHead>
                      <TableHead>{t("platformIdentity.kmsFederation.colFingerprint")}</TableHead>
                      <TableHead className="text-right">{t("common.actions")}</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {keys.map((k) => (
                      <TableRow key={k.id}>
                        <TableCell className="font-medium">
                          <div>{k.name}</div>
                          <div className="text-xs text-muted-foreground">
                            {k.key_alias} · {k.cipher}
                          </div>
                        </TableCell>
                        <TableCell>
                          <Badge variant="outline">{k.provider}</Badge>
                        </TableCell>
                        <TableCell className="font-mono text-xs">{k.libvirt_secret_uuid}</TableCell>
                        <TableCell className="font-mono text-xs">
                          <div>{k.key_fingerprint.slice(0, 16)}…</div>
                          {k.rotated_at ? (
                            <div className="text-[10px] text-muted-foreground">
                              {t("platformIdentity.kmsFederation.rotatedAt", {
                                date: formatAbsolute(k.rotated_at),
                              })}
                            </div>
                          ) : null}
                        </TableCell>
                        <TableCell className="text-right">
                          <div className="inline-flex gap-1">
                            <Button
                              type="button"
                              size="sm"
                              variant="outline"
                              disabled={pushKey.isPending}
                              onClick={() =>
                                pushKey.mutate(k.id, {
                                  onSuccess: (res) =>
                                    toast({
                                      title: t("platformIdentity.kmsFederation.toastPushedTitle"),
                                      description: t("platformIdentity.kmsFederation.toastPushedDesc", {
                                        pushed: res.pushed_nodes,
                                        failed: res.failed_nodes,
                                      }),
                                    }),
                                })
                              }
                            >
                              <Send className="size-3.5" aria-hidden="true" />
                              {t("platformIdentity.kmsFederation.pushHosts")}
                            </Button>
                            <Button
                              type="button"
                              size="sm"
                              variant="ghost"
                              title={t("platformIdentity.kmsFederation.rotateDekTitle")}
                              disabled={rotateKey.isPending}
                              onClick={() =>
                                rotateKey.mutate(k.id, {
                                  onSuccess: () =>
                                    toast({
                                      title: t("platformIdentity.kmsFederation.toastDekRotated"),
                                      description: k.name,
                                    }),
                                })
                              }
                            >
                              <RefreshCw className="size-3.5" aria-hidden="true" />
                            </Button>
                            <Button
                              type="button"
                              size="icon"
                              className="size-8"
                              variant="ghost"
                              disabled={deleteKey.isPending}
                              onClick={() =>
                                deleteKey.mutate(k.id, {
                                  onSuccess: () =>
                                    toast({
                                      title: t("platformIdentity.kmsFederation.toastKeyRemoved"),
                                      description: k.name,
                                    }),
                                  onError: (err) =>
                                    toast({
                                      variant: "destructive",
                                      title: t("platformIdentity.kmsFederation.toastDeleteRefusedTitle"),
                                      description:
                                        err instanceof Error
                                          ? err.message
                                          : t("platformIdentity.kmsFederation.toastDeleteRefusedDesc"),
                                    }),
                                })
                              }
                            >
                              <Trash2 className="size-3.5" aria-hidden="true" />
                            </Button>
                          </div>
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </CardContent>
          </Card>

          <div className="grid gap-6 lg:grid-cols-12">
            <Card className="lg:col-span-5">
              <CardHeader>
                <CardTitle className="flex items-center gap-2 text-base">
                  <Lock className="size-4 text-primary" aria-hidden="true" />
                  {t("platformIdentity.kmsFederation.bindCardTitle")}
                </CardTitle>
                <CardDescription>{t("platformIdentity.kmsFederation.bindCardDesc")}</CardDescription>
              </CardHeader>
              <CardContent>
                <form className="space-y-3" onSubmit={handleBindDisk}>
                  <Field label={t("platformIdentity.kmsFederation.projectDiskLabel")} htmlFor="kms-disk">
                    <ResourceSelect
                      value={targetDiskId}
                      onValueChange={setSelectedDiskId}
                      id="kms-disk"
                      placeholder={t("platformIdentity.kmsFederation.chooseDisk")}
                      title={t("platformIdentity.kmsFederation.projectDiskLabel")}
                      options={disks.map((d) => ({
                        value: d.id,
                        label: `${d.volume_name} (${d.vm_name})`,
                        filters: {
                          [t("common.status")]: d.state,
                          [t("opsSecurity.accessAcls.colRole")]: d.role,
                          [t("opsSecurity.monitoring.kindVm")]: d.vm_name,
                        },
                      }))}
                    />
                  </Field>
                  <Field label={t("platformIdentity.kmsFederation.kmsKeyLabel")} htmlFor="kms-bind-key">
                    <ResourceSelect
                      value={targetKeyId}
                      onValueChange={setSelectedKeyId}
                      id="kms-bind-key"
                      placeholder={t("platformIdentity.kmsFederation.chooseKey")}
                      title={t("platformIdentity.kmsFederation.kmsKeyLabel")}
                      options={keys.map((k) => ({ value: k.id, label: k.name }))}
                    />
                  </Field>
                  <Field label={t("platformIdentity.kmsFederation.encFormatLabel")} htmlFor="kms-fmt">
                    <Select value={encFormat} onValueChange={(v) => setEncFormat(v as EncFormat)}>
                      <SelectTrigger id="kms-fmt">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="luks">{t("platformIdentity.kmsFederation.fmtLuks")}</SelectItem>
                        <SelectItem value="luks2">{t("platformIdentity.kmsFederation.fmtLuks2")}</SelectItem>
                        <SelectItem value="qcow">{t("platformIdentity.kmsFederation.fmtQcow")}</SelectItem>
                      </SelectContent>
                    </Select>
                  </Field>
                  <CheckboxRow
                    id="kms-push-sync"
                    checked={pushSecrets}
                    onCheckedChange={setPushSecrets}
                    label={t("platformIdentity.kmsFederation.pushSecretsLabel")}
                  />
                  <Button type="submit" size="sm" disabled={!targetDiskId || !targetKeyId || bindDisk.isPending}>
                    {t("platformIdentity.kmsFederation.bindDiskBtn")}
                  </Button>
                </form>
              </CardContent>
            </Card>

            <Card className="lg:col-span-7">
              <CardHeader>
                <CardTitle className="text-base">
                  {t("platformIdentity.kmsFederation.encryptedDisksTitle", { count: bindings.length })}
                </CardTitle>
                <CardDescription>{t("platformIdentity.kmsFederation.encryptedDisksDesc")}</CardDescription>
              </CardHeader>
              <CardContent>
                {bindings.length === 0 ? (
                  <p className="text-sm text-muted-foreground">{t("platformIdentity.kmsFederation.noDisksBound")}</p>
                ) : (
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>{t("platformIdentity.kmsFederation.colDiskId")}</TableHead>
                        <TableHead>{t("platformIdentity.kmsFederation.colFormatCipher")}</TableHead>
                        <TableHead>{t("platformIdentity.kmsFederation.colHostsSynced")}</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {bindings.map((b) => (
                        <TableRow key={b.id}>
                          <TableCell className="font-mono text-xs">{b.disk_id.slice(0, 12)}…</TableCell>
                          <TableCell className="text-xs">
                            <Badge variant="secondary">{b.format}</Badge> · {b.cipher}
                          </TableCell>
                          <TableCell className="text-xs tabular-nums">
                            {t("platformIdentity.kmsFederation.nodesSyncedCount", { count: b.synced_nodes })}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                )}
              </CardContent>
            </Card>
          </div>
        </TabsContent>

        <TabsContent value="federation" className="space-y-6">
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Card>
              <CardHeader className="pb-2">
                <CardDescription>{t("platformIdentity.kmsFederation.quorumState")}</CardDescription>
                <CardTitle className="flex items-center gap-2 text-lg">
                  <ShieldCheck
                    className={`size-5 ${fed?.has_quorum ? "text-status-good" : "text-destructive"}`}
                    aria-hidden="true"
                  />
                  {fed
                    ? fed.has_quorum
                      ? t("platformIdentity.kmsFederation.quorumHealthy")
                      : t("platformIdentity.kmsFederation.quorumDegraded")
                    : "—"}
                </CardTitle>
              </CardHeader>
              <CardContent className="text-xs text-muted-foreground">{fed?.verdict ?? ""}</CardContent>
            </Card>
            <Card>
              <CardHeader className="pb-2">
                <CardDescription>{t("platformIdentity.kmsFederation.onlineSites")}</CardDescription>
                <CardTitle className="text-2xl tabular-nums">
                  {fed ? `${fed.online_sites} / ${fed.total_sites}` : "—"}
                </CardTitle>
              </CardHeader>
            </Card>
            <Card>
              <CardHeader className="pb-2">
                <CardDescription>{t("platformIdentity.kmsFederation.primaryWitness")}</CardDescription>
                <CardTitle className="text-2xl tabular-nums">
                  {fed ? `${fed.primary_online} / ${fed.witness_online}` : "—"}
                </CardTitle>
              </CardHeader>
            </Card>
            <Card>
              <CardHeader className="pb-2">
                <CardDescription>{t("platformIdentity.kmsFederation.federatedInventory")}</CardDescription>
                <CardTitle className="text-2xl tabular-nums">
                  {fed
                    ? t("platformIdentity.kmsFederation.inventorySummary", {
                        clusters: fed.total_clusters,
                        vms: fed.total_vms,
                      })
                    : "—"}
                </CardTitle>
              </CardHeader>
            </Card>
          </div>

          <Card>
            <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
              <div>
                <CardTitle className="text-base">
                  {t("platformIdentity.kmsFederation.sitesTitle", { count: fed?.sites.length ?? 0 })}
                </CardTitle>
                <CardDescription>{t("platformIdentity.kmsFederation.sitesDesc")}</CardDescription>
              </div>
              <Button type="button" size="sm" onClick={() => setSiteOpen(true)}>
                <Plus className="size-3.5" aria-hidden="true" />
                {t("platformIdentity.kmsFederation.registerSite")}
              </Button>
            </CardHeader>
            <CardContent>
              {(fed?.sites ?? []).length === 0 ? (
                <p className="text-sm text-muted-foreground">{t("platformIdentity.kmsFederation.noSitesYet")}</p>
              ) : (
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>{t("platformIdentity.kmsFederation.colSite")}</TableHead>
                      <TableHead>{t("platformIdentity.kmsFederation.colRoleRegion")}</TableHead>
                      <TableHead>{t("common.status")}</TableHead>
                      <TableHead>{t("platformIdentity.kmsFederation.colLagInventory")}</TableHead>
                      <TableHead className="text-right">{t("common.actions")}</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {(fed?.sites ?? []).map((site) => (
                      <TableRow key={site.id}>
                        <TableCell className="font-medium">
                          <div className="flex items-center gap-1.5">
                            <span>{site.name}</span>
                            {site.is_self ? <Badge variant="default">{t("header.localBadge")}</Badge> : null}
                          </div>
                          <div className="text-xs text-muted-foreground">{site.api_url}</div>
                        </TableCell>
                        <TableCell className="text-xs">
                          <Badge variant="outline">{site.role}</Badge> · {site.region}
                        </TableCell>
                        <TableCell>
                          <StatusBadge status={site.status} />
                        </TableCell>
                        <TableCell className="text-xs tabular-nums">
                          {t("platformIdentity.kmsFederation.lagInventorySummary", {
                            lag: site.sync_lag_seconds,
                            clusters: site.cluster_count,
                            vms: site.vm_count,
                          })}
                        </TableCell>
                        <TableCell className="text-right">
                          <div className="inline-flex gap-1">
                            <Button
                              type="button"
                              size="sm"
                              variant="outline"
                              disabled={heartbeatSite.isPending}
                              onClick={() =>
                                heartbeatSite.mutate(
                                  { siteId: site.id, body: { status: "ONLINE", sync_lag_seconds: 0 } },
                                  {
                                    onSuccess: () =>
                                      toast({
                                        title: t("platformIdentity.kmsFederation.toastHeartbeatRecorded"),
                                        description: site.name,
                                      }),
                                  }
                                )
                              }
                            >
                              <HeartHandshake className="size-3.5" aria-hidden="true" />
                              {t("platformIdentity.kmsFederation.heartbeatBtn")}
                            </Button>
                            <Button
                              type="button"
                              size="icon"
                              className="size-8"
                              variant="ghost"
                              disabled={deleteSite.isPending}
                              onClick={() =>
                                deleteSite.mutate(site.id, {
                                  onSuccess: () =>
                                    toast({
                                      title: t("platformIdentity.kmsFederation.toastSiteRemoved"),
                                      description: site.name,
                                    }),
                                })
                              }
                            >
                              <Trash2 className="size-3.5" aria-hidden="true" />
                            </Button>
                          </div>
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>

      <Dialog open={keyOpen} onOpenChange={setKeyOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t("platformIdentity.kmsFederation.createKeyTitle")}</DialogTitle>
            <DialogDescription>{t("platformIdentity.kmsFederation.createKeyDesc")}</DialogDescription>
          </DialogHeader>
          <form className="space-y-3" onSubmit={handleCreateKey}>
            <Field label={t("platformIdentity.kmsFederation.keyNameLabel")} htmlFor="nk-name" required>
              <Input
                id="nk-name"
                value={keyName}
                maxLength={128}
                placeholder={t("platformIdentity.kmsFederation.keyNamePlaceholder")}
                onChange={(e) => setKeyName(e.target.value)}
              />
            </Field>
            <Field label={t("platformIdentity.kmsFederation.kmsProviderLabel")} htmlFor="nk-prov">
              <Select value={keyProvider} onValueChange={(v) => setKeyProvider(v as KmsProvider)}>
                <SelectTrigger id="nk-prov">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="local_kms">{t("platformIdentity.kmsFederation.providerLocal")}</SelectItem>
                  <SelectItem value="kmip">{t("platformIdentity.kmsFederation.providerKmip")}</SelectItem>
                  <SelectItem value="vault">{t("platformIdentity.kmsFederation.providerVault")}</SelectItem>
                </SelectContent>
              </Select>
            </Field>
            <Field label={t("platformIdentity.kmsFederation.keyAliasLabel")} htmlFor="nk-alias" required>
              <Input id="nk-alias" value={keyAlias} maxLength={128} onChange={(e) => setKeyAlias(e.target.value)} />
            </Field>
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setKeyOpen(false)}>
                {t("common.cancel")}
              </Button>
              <Button type="submit" disabled={!keyName.trim() || !keyAlias.trim() || createKey.isPending}>
                {t("platformIdentity.kmsFederation.createKmsKeyBtn")}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <Dialog open={siteOpen} onOpenChange={setSiteOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t("platformIdentity.kmsFederation.registerSiteTitle")}</DialogTitle>
            <DialogDescription>{t("platformIdentity.kmsFederation.registerSiteDesc")}</DialogDescription>
          </DialogHeader>
          <form className="space-y-3" onSubmit={handleCreateSite}>
            <Field label={t("platformIdentity.kmsFederation.siteNameLabel")} htmlFor="fs-name" required>
              <Input
                id="fs-name"
                value={siteName}
                maxLength={128}
                placeholder={t("platformIdentity.kmsFederation.siteNamePlaceholder")}
                onChange={(e) => setSiteName(e.target.value)}
              />
            </Field>
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label={t("platformIdentity.kmsFederation.roleLabel")} htmlFor="fs-role">
                <Select value={siteRole} onValueChange={(v) => setSiteRole(v as SiteRole)}>
                  <SelectTrigger id="fs-role">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="primary">{t("platformIdentity.kmsFederation.rolePrimary")}</SelectItem>
                    <SelectItem value="secondary">{t("platformIdentity.kmsFederation.roleSecondary")}</SelectItem>
                    <SelectItem value="witness">{t("platformIdentity.kmsFederation.roleWitness")}</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
              <Field label={t("platformIdentity.kmsFederation.regionLabel")} htmlFor="fs-reg" required>
                <Input id="fs-reg" value={siteRegion} maxLength={64} onChange={(e) => setSiteRegion(e.target.value)} />
              </Field>
            </div>
            <Field label={t("platformIdentity.kmsFederation.apiUrlLabel")} htmlFor="fs-url" required>
              <Input id="fs-url" value={siteUrl} maxLength={256} onChange={(e) => setSiteUrl(e.target.value)} />
            </Field>
            <CheckboxRow
              id="fs-self"
              checked={siteIsSelf}
              onCheckedChange={setSiteIsSelf}
              label={t("platformIdentity.kmsFederation.isSelfLabel")}
            />
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setSiteOpen(false)}>
                {t("common.cancel")}
              </Button>
              <Button type="submit" disabled={!siteName.trim() || createSite.isPending}>
                {t("platformIdentity.kmsFederation.registerSiteBtn")}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  );
}
