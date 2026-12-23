"use client";

import * as React from "react";
import { CloudUpload, FileCode2, KeyRound, Plus, Trash2 } from "lucide-react";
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
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/hooks/use-toast";
import {
  useBackupTargets,
  useCloudInitSnippets,
  useCreateBackupTarget,
  useCreateCloudInitSnippet,
  useCreateSshKey,
  useDeleteBackupTarget,
  useDeleteCloudInitSnippet,
  useDeleteSshKey,
  useSshKeys,
} from "@/queries/extensions";
import { EmptyState } from "./empty-state";
import { Field } from "./form-bits";
import { useI18n } from "./i18n-provider";
import { SectionHeader } from "./section-header";

export function BackupTargetsSection({ projectId, admin }: { projectId: string; admin: boolean }) {
  const { t } = useI18n();
  const { toast } = useToast();
  const [createOpen, setCreateOpen] = React.useState(false);
  const [targetName, setTargetName] = React.useState("");
  const [endpointUrl, setEndpointUrl] = React.useState("https://s3.us-east-1.amazonaws.com");
  const [bucket, setBucket] = React.useState("");
  const [accessKey, setAccessKey] = React.useState("");
  const [secretKey, setSecretKey] = React.useState("");

  const targetsQuery = useBackupTargets(projectId);
  const createTarget = useCreateBackupTarget(projectId);
  const deleteTarget = useDeleteBackupTarget(projectId);
  const targets = targetsQuery.data ?? [];

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.operations")}
        title={t("nav.sections.backup-targets")}
        description={t("sections.descriptions.backup-targets")}
        actions={
          admin ? (
            <Button onClick={() => setCreateOpen(true)} className="gap-1.5">
              <Plus className="size-4" aria-hidden="true" />
              {t("computeCatalog.backupTargets.addTarget")}
            </Button>
          ) : null
        }
      />

      <Card>
        <CardHeader className="border-b pb-4">
          <CardTitle className="flex items-center gap-2 text-base">
            <CloudUpload className="size-4 text-primary" aria-hidden="true" />
            {t("computeCatalog.backupTargets.listTitle", { count: targets.length })}
          </CardTitle>
          <CardDescription>{t("computeCatalog.backupTargets.listDesc")}</CardDescription>
        </CardHeader>
        <CardContent className="p-0">
          {targets.length === 0 ? (
            <EmptyState
              icon={CloudUpload}
              title={t("computeCatalog.backupTargets.emptyTitle")}
              description={t("computeCatalog.backupTargets.emptyDesc")}
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("common.name")}</TableHead>
                  <TableHead>{t("computeCatalog.backupTargets.colBucket")}</TableHead>
                  <TableHead>{t("computeCatalog.backupTargets.colEndpoint")}</TableHead>
                  {admin ? <TableHead className="pr-6 text-right">{t("computeCatalog.backupTargets.colAction")}</TableHead> : null}
                </TableRow>
              </TableHeader>
              <TableBody>
                {targets.map((target) => (
                  <TableRow key={target.id}>
                    <TableCell className="pl-6 font-medium">{target.name}</TableCell>
                    <TableCell>
                      <Badge variant="secondary">{target.bucket}</Badge>
                    </TableCell>
                    <TableCell className="font-mono text-xs text-muted-foreground">{target.endpoint_url}</TableCell>
                    {admin ? (
                      <TableCell className="pr-6 text-right">
                        <Button
                          size="icon"
                          variant="ghost"
                          onClick={() => deleteTarget.mutate(target.id)}
                          aria-label={t("computeCatalog.backupTargets.deleteAria", { name: target.name })}
                        >
                          <Trash2 className="size-3.5 text-destructive" aria-hidden="true" />
                        </Button>
                      </TableCell>
                    ) : null}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      {admin ? (
        <Dialog open={createOpen} onOpenChange={setCreateOpen}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{t("computeCatalog.backupTargets.dialogTitle")}</DialogTitle>
              <DialogDescription>{t("computeCatalog.backupTargets.dialogDesc")}</DialogDescription>
            </DialogHeader>
            <form
              className="space-y-4"
              onSubmit={(e) => {
                e.preventDefault();
                createTarget.mutate(
                  {
                    name: targetName,
                    endpoint_url: endpointUrl,
                    bucket,
                    access_key_id: accessKey,
                    secret_access_key: secretKey,
                    encryption_enabled: true,
                  },
                  {
                    onSuccess: () => {
                      setTargetName("");
                      setBucket("");
                      setAccessKey("");
                      setSecretKey("");
                      setCreateOpen(false);
                      toast({ title: t("computeCatalog.backupTargets.createdTitle") });
                    },
                    onError: (err) =>
                      toast({
                        variant: "destructive",
                        title: t("computeCatalog.backupTargets.errorTitle"),
                        description:
                          err instanceof Error ? err.message : t("computeCatalog.backupTargets.errorFallback"),
                      }),
                  }
                );
              }}
            >
              <Field label={t("computeCatalog.backupTargets.targetNameLabel")} required>
                <Input
                  value={targetName}
                  placeholder={t("computeCatalog.backupTargets.targetNamePlaceholder")}
                  onChange={(e) => setTargetName(e.target.value)}
                />
              </Field>
              <Field label={t("computeCatalog.backupTargets.endpointUrlLabel")} required>
                <Input value={endpointUrl} onChange={(e) => setEndpointUrl(e.target.value)} />
              </Field>
              <div className="grid grid-cols-2 gap-3">
                <Field label={t("computeCatalog.backupTargets.colBucket")} required>
                  <Input
                    value={bucket}
                    placeholder={t("computeCatalog.backupTargets.bucketPlaceholder")}
                    onChange={(e) => setBucket(e.target.value)}
                  />
                </Field>
                <Field label={t("computeCatalog.backupTargets.accessKeyLabel")} required>
                  <Input value={accessKey} onChange={(e) => setAccessKey(e.target.value)} />
                </Field>
              </div>
              <Field label={t("computeCatalog.backupTargets.secretKeyLabel")} required>
                <Input type="password" value={secretKey} onChange={(e) => setSecretKey(e.target.value)} />
              </Field>
              <DialogFooter className="pt-2">
                <Button type="button" variant="outline" onClick={() => setCreateOpen(false)}>
                  {t("common.cancel")}
                </Button>
                <Button
                  type="submit"
                  disabled={!targetName || !bucket || !accessKey || !secretKey || createTarget.isPending}
                >
                  {t("computeCatalog.backupTargets.saveTarget")}
                </Button>
              </DialogFooter>
            </form>
          </DialogContent>
        </Dialog>
      ) : null}
    </div>
  );
}

export function SshKeysSection({ projectId, admin }: { projectId: string; admin: boolean }) {
  const { t } = useI18n();
  const { toast } = useToast();
  const [createOpen, setCreateOpen] = React.useState(false);
  const [keyName, setKeyName] = React.useState("");
  const [publicKey, setPublicKey] = React.useState("");

  const keysQuery = useSshKeys(projectId);
  const createKey = useCreateSshKey(projectId);
  const deleteKey = useDeleteSshKey(projectId);
  const keys = keysQuery.data ?? [];

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.operations")}
        title={t("nav.sections.ssh-keys")}
        description={t("sections.descriptions.ssh-keys")}
        actions={
          admin ? (
            <Button onClick={() => setCreateOpen(true)} className="gap-1.5">
              <Plus className="size-4" aria-hidden="true" />
              {t("computeCatalog.sshKeys.addKey")}
            </Button>
          ) : null
        }
      />

      <Card>
        <CardHeader className="border-b pb-4">
          <CardTitle className="flex items-center gap-2 text-base">
            <KeyRound className="size-4 text-primary" aria-hidden="true" />
            {t("computeCatalog.sshKeys.listTitle", { count: keys.length })}
          </CardTitle>
        </CardHeader>
        <CardContent className="p-0">
          {keys.length === 0 ? (
            <EmptyState
              icon={KeyRound}
              title={t("computeCatalog.sshKeys.emptyTitle")}
              description={t("computeCatalog.sshKeys.emptyDesc")}
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("common.name")}</TableHead>
                  <TableHead>{t("computeCatalog.sshKeys.colFingerprint")}</TableHead>
                  {admin ? <TableHead className="pr-6 text-right">{t("computeCatalog.sshKeys.colAction")}</TableHead> : null}
                </TableRow>
              </TableHeader>
              <TableBody>
                {keys.map((k) => (
                  <TableRow key={k.id}>
                    <TableCell className="pl-6 font-medium">{k.name}</TableCell>
                    <TableCell className="font-mono text-xs text-muted-foreground">{k.fingerprint}</TableCell>
                    {admin ? (
                      <TableCell className="pr-6 text-right">
                        <Button
                          size="icon"
                          variant="ghost"
                          onClick={() => deleteKey.mutate(k.id)}
                          aria-label={t("computeCatalog.sshKeys.deleteAria", { name: k.name })}
                        >
                          <Trash2 className="size-3.5 text-destructive" aria-hidden="true" />
                        </Button>
                      </TableCell>
                    ) : null}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      {admin ? (
        <Dialog open={createOpen} onOpenChange={setCreateOpen}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{t("computeCatalog.sshKeys.dialogTitle")}</DialogTitle>
              <DialogDescription>{t("computeCatalog.sshKeys.dialogDesc")}</DialogDescription>
            </DialogHeader>
            <form
              className="space-y-4"
              onSubmit={(e) => {
                e.preventDefault();
                createKey.mutate(
                  { name: keyName, public_key: publicKey },
                  {
                    onSuccess: () => {
                      setKeyName("");
                      setPublicKey("");
                      setCreateOpen(false);
                      toast({ title: t("computeCatalog.sshKeys.savedTitle") });
                    },
                    onError: (err) =>
                      toast({
                        variant: "destructive",
                        title: t("computeCatalog.sshKeys.errorTitle"),
                        description:
                          err instanceof Error ? err.message : t("computeCatalog.sshKeys.errorFallback"),
                      }),
                  }
                );
              }}
            >
              <Field label={t("computeCatalog.sshKeys.keyNameLabel")} required>
                <Input
                  value={keyName}
                  placeholder={t("computeCatalog.sshKeys.keyNamePlaceholder")}
                  onChange={(e) => setKeyName(e.target.value)}
                />
              </Field>
              <Field label={t("computeCatalog.sshKeys.publicKeyLabel")} required>
                <Textarea value={publicKey} rows={3} placeholder="ssh-ed25519 AAAA..." onChange={(e) => setPublicKey(e.target.value)} />
              </Field>
              <DialogFooter className="pt-2">
                <Button type="button" variant="outline" onClick={() => setCreateOpen(false)}>
                  {t("common.cancel")}
                </Button>
                <Button type="submit" disabled={!keyName || !publicKey || createKey.isPending}>
                  {t("computeCatalog.sshKeys.saveKey")}
                </Button>
              </DialogFooter>
            </form>
          </DialogContent>
        </Dialog>
      ) : null}
    </div>
  );
}

export function SnippetsSection({ projectId, admin }: { projectId: string; admin: boolean }) {
  const { t } = useI18n();
  const { toast } = useToast();
  const [createOpen, setCreateOpen] = React.useState(false);
  const [snippetName, setSnippetName] = React.useState("");
  const [packagesCsv, setPackagesCsv] = React.useState("qemu-guest-agent,curl");
  const [userData, setUserData] = React.useState("#cloud-config\npackage_update: true\n");

  const snippetsQuery = useCloudInitSnippets(projectId);
  const createSnippet = useCreateCloudInitSnippet(projectId);
  const deleteSnippet = useDeleteCloudInitSnippet(projectId);
  const snippets = snippetsQuery.data ?? [];

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.operations")}
        title={t("nav.sections.snippets")}
        description={t("sections.descriptions.snippets")}
        actions={
          admin ? (
            <Button onClick={() => setCreateOpen(true)} className="gap-1.5">
              <Plus className="size-4" aria-hidden="true" />
              {t("computeCatalog.snippets.newSnippet")}
            </Button>
          ) : null
        }
      />

      <Card>
        <CardHeader className="border-b pb-4">
          <CardTitle className="flex items-center gap-2 text-base">
            <FileCode2 className="size-4 text-primary" aria-hidden="true" />
            {t("computeCatalog.snippets.listTitle", { count: snippets.length })}
          </CardTitle>
        </CardHeader>
        <CardContent className="p-0">
          {snippets.length === 0 ? (
            <EmptyState
              icon={FileCode2}
              title={t("computeCatalog.snippets.emptyTitle")}
              description={t("computeCatalog.snippets.emptyDesc")}
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("common.name")}</TableHead>
                  <TableHead>{t("computeCatalog.snippets.colPackages")}</TableHead>
                  {admin ? <TableHead className="pr-6 text-right">{t("computeCatalog.snippets.colAction")}</TableHead> : null}
                </TableRow>
              </TableHeader>
              <TableBody>
                {snippets.map((s) => (
                  <TableRow key={s.id}>
                    <TableCell className="pl-6 font-medium">{s.name}</TableCell>
                    <TableCell className="text-xs text-muted-foreground">
                      {s.packages.join(", ") || t("computeCatalog.snippets.customUserData")}
                    </TableCell>
                    {admin ? (
                      <TableCell className="pr-6 text-right">
                        <Button
                          size="icon"
                          variant="ghost"
                          onClick={() => deleteSnippet.mutate(s.id)}
                          aria-label={t("computeCatalog.snippets.deleteAria", { name: s.name })}
                        >
                          <Trash2 className="size-3.5 text-destructive" aria-hidden="true" />
                        </Button>
                      </TableCell>
                    ) : null}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      {admin ? (
        <Dialog open={createOpen} onOpenChange={setCreateOpen}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{t("computeCatalog.snippets.dialogTitle")}</DialogTitle>
              <DialogDescription>{t("computeCatalog.snippets.dialogDesc")}</DialogDescription>
            </DialogHeader>
            <form
              className="space-y-4"
              onSubmit={(e) => {
                e.preventDefault();
                const packages = packagesCsv
                  .split(",")
                  .map((p) => p.trim())
                  .filter(Boolean);
                createSnippet.mutate(
                  { name: snippetName, user_data: userData, packages },
                  {
                    onSuccess: () => {
                      setSnippetName("");
                      setCreateOpen(false);
                      toast({ title: t("computeCatalog.snippets.createdTitle") });
                    },
                    onError: (err) =>
                      toast({
                        variant: "destructive",
                        title: t("computeCatalog.snippets.errorTitle"),
                        description:
                          err instanceof Error ? err.message : t("computeCatalog.snippets.errorFallback"),
                      }),
                  }
                );
              }}
            >
              <Field label={t("computeCatalog.snippets.snippetNameLabel")} required>
                <Input
                  value={snippetName}
                  placeholder={t("computeCatalog.snippets.snippetNamePlaceholder")}
                  onChange={(e) => setSnippetName(e.target.value)}
                />
              </Field>
              <Field label={t("computeCatalog.snippets.packagesLabel")}>
                <Input value={packagesCsv} onChange={(e) => setPackagesCsv(e.target.value)} />
              </Field>
              <Field label={t("computeCatalog.snippets.userDataLabel")} required>
                <Textarea value={userData} rows={4} onChange={(e) => setUserData(e.target.value)} />
              </Field>
              <DialogFooter className="pt-2">
                <Button type="button" variant="outline" onClick={() => setCreateOpen(false)}>
                  {t("common.cancel")}
                </Button>
                <Button type="submit" disabled={!snippetName || !userData || createSnippet.isPending}>
                  {t("computeCatalog.snippets.saveSnippet")}
                </Button>
              </DialogFooter>
            </form>
          </DialogContent>
        </Dialog>
      ) : null}
    </div>
  );
}
