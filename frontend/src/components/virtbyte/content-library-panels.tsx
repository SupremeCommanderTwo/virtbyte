"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import {
  CheckCircle2,
  DownloadCloud,
  Eye,
  FileCode2,
  FolderOpen,
  Globe,
  Plus,
  RefreshCw,
  Trash2,
} from "lucide-react";
import type { ContentLibraryView, CustomizationRenderPreview, CustomizationSpecView } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/hooks/use-toast";
import {
  useAddContentLibraryItem,
  useContentLibraries,
  useContentLibraryItems,
  useCreateContentLibrary,
  useCreateCustomizationSpec,
  useCustomizationSpecs,
  useDeleteContentLibrary,
  useDeleteContentLibraryItem,
  useDeleteCustomizationSpec,
  useImportContentLibraryItem,
  usePreviewCustomizationSpec,
  useSyncContentLibrary,
} from "@/queries/libraries";
import { usePools } from "@/queries/storage";
import { EmptyState } from "./empty-state";
import { Field } from "./form-bits";
import { useI18n } from "./i18n-provider";
import { ImageStorageNotice } from "./image-storage-notice";
import { SectionHeader } from "./section-header";
import type { SectionId } from "./types";

const GIB = 1024 ** 3;
const MIB = 1024 ** 2;

export function ContentLibrariesSection({
  projectId,
  canManage,
  admin = canManage,
  onNavigate,
}: {
  projectId: string;
  canManage: boolean;
  admin?: boolean;
  onNavigate?: (section: SectionId) => void;
}) {
  const { t, formatBytes } = useI18n();
  const { toast } = useToast();
  const [selectedLibraryId, setSelectedLibraryId] = React.useState<string | null>(null);
  const [createLibOpen, setCreateLibOpen] = React.useState(false);
  const [addItemOpen, setAddItemOpen] = React.useState(false);

  const [libName, setLibName] = React.useState("");
  const [libType, setLibType] = React.useState<"local" | "subscribed">("local");
  const [subUrl, setSubUrl] = React.useState("");
  const [autoSync, setAutoSync] = React.useState(false);
  const [libDesc, setLibDesc] = React.useState("");

  const [itemName, setItemName] = React.useState("");
  const [itemType, setItemType] = React.useState<"qcow2" | "raw" | "iso">("qcow2");
  const [itemVersion, setItemVersion] = React.useState("24.04");
  const [osFamily, setOsFamily] = React.useState("ubuntu");
  const [itemSha256, setItemSha256] = React.useState("");
  const [itemSizeMiB, setItemSizeMiB] = React.useState("512");
  const [itemVirtualGiB, setItemVirtualGiB] = React.useState("20");
  const [itemSourceUrl, setItemSourceUrl] = React.useState("");

  const librariesQuery = useContentLibraries(projectId);
  const poolsQuery = usePools({ enabled: canManage });
  const createLib = useCreateContentLibrary(projectId);
  const deleteLib = useDeleteContentLibrary(projectId);
  const syncLib = useSyncContentLibrary(projectId);

  const [targetPoolKey, setTargetPoolKey] = React.useState<string>("__metadata__");
  const activePools = React.useMemo(
    () => (poolsQuery.data ?? []).filter((p) => p.state === "running" && !p.stale),
    [poolsQuery.data]
  );

  const libraries = librariesQuery.data ?? [];
  const activeLib: ContentLibraryView | undefined =
    libraries.find((lib) => lib.id === selectedLibraryId) ?? libraries[0];
  const activeLibId = activeLib?.id ?? "";
  const itemsQuery = useContentLibraryItems(projectId, activeLib?.id ?? null);
  const addItem = useAddContentLibraryItem(projectId, activeLibId);
  const deleteItem = useDeleteContentLibraryItem(projectId, activeLibId);
  const importItem = useImportContentLibraryItem(projectId, activeLibId);
  const items = itemsQuery.data ?? [];

  const syncStatusLabel = (status: string) => {
    if (status === "idle") return t("computeCatalog.contentLibraries.syncIdle");
    if (status === "syncing") return t("computeCatalog.contentLibraries.syncSyncing");
    if (status === "synced") return t("computeCatalog.contentLibraries.syncSynced");
    if (status === "failed") return t("computeCatalog.contentLibraries.syncFailed");
    if (status === "never") return t("computeCatalog.contentLibraries.syncNever");
    if (status === "pending") return t("computeCatalog.contentLibraries.syncPending");
    return status;
  };

  const handleCreateLibrary = (e: React.FormEvent) => {
    e.preventDefault();
    createLib.mutate(
      {
        name: libName.trim(),
        library_type: libType,
        subscription_url: libType === "subscribed" ? subUrl.trim() : null,
        auto_sync: libType === "subscribed" ? autoSync : false,
        sync_interval_minutes: 60,
        description: libDesc.trim(),
      },
      {
        onSuccess: (created) => {
          setSelectedLibraryId(created.id);
          setCreateLibOpen(false);
          setLibName("");
          setSubUrl("");
          setLibDesc("");
          toast({
            title: t("computeCatalog.contentLibraries.createdTitle"),
            description: t("computeCatalog.contentLibraries.createdDesc", { name: created.name }),
          });
        },
        onError: (err) =>
          toast({
            title: t("computeCatalog.contentLibraries.createErrorTitle"),
            description:
              err instanceof Error ? err.message : t("computeCatalog.contentLibraries.createErrorFallback"),
            variant: "destructive",
          }),
      }
    );
  };

  const handleAddItem = (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeLib) return;
    const fileBytes = Math.max(1, Number(itemSizeMiB) || 1) * MIB;
    const virtualBytes = itemType === "iso" ? null : Math.max(1, Number(itemVirtualGiB) || 1) * GIB;
    addItem.mutate(
      {
        name: itemName.trim(),
        item_type: itemType,
        version: itemVersion.trim() || "1.0",
        os_family: osFamily.trim() || null,
        sha256: itemSha256.trim().toLowerCase(),
        file_bytes: fileBytes,
        virtual_bytes: virtualBytes,
        source_url: itemSourceUrl.trim() || null,
      },
      {
        onSuccess: (created) => {
          setAddItemOpen(false);
          setItemName("");
          setItemSha256("");
          setItemSourceUrl("");
          toast({
            title: t("computeCatalog.contentLibraries.itemAddedTitle"),
            description: t("computeCatalog.contentLibraries.itemAddedDesc", {
              name: created.name,
              version: created.version,
            }),
          });
        },
        onError: (err) =>
          toast({
            title: t("computeCatalog.contentLibraries.addItemErrorTitle"),
            description:
              err instanceof Error ? err.message : t("computeCatalog.contentLibraries.addItemErrorFallback"),
            variant: "destructive",
          }),
      }
    );
  };

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.catalog")}
        title={t("nav.sections.content-libraries")}
        description={t("sections.descriptions.content-libraries")}
        actions={
          canManage ? (
            <Button onClick={() => setCreateLibOpen(true)} className="gap-1.5">
              <Plus className="size-4" aria-hidden="true" />
              {t("computeCatalog.contentLibraries.newLibrary")}
            </Button>
          ) : null
        }
      />

      <ImageStorageNotice admin={admin} onNavigate={onNavigate} />

      <Card>
        <CardHeader className="border-b pb-4">
          <CardTitle className="flex items-center gap-2 text-base">
            <FolderOpen className="size-4 text-primary" aria-hidden="true" />
            {t("computeCatalog.contentLibraries.librariesTitle", { count: libraries.length })}
          </CardTitle>
          <CardDescription>{t("computeCatalog.contentLibraries.librariesDesc")}</CardDescription>
        </CardHeader>
        <CardContent className="p-0">
          {libraries.length === 0 ? (
            <EmptyState
              icon={FolderOpen}
              title={t("computeCatalog.contentLibraries.emptyTitle")}
              description={t("computeCatalog.contentLibraries.emptyDesc")}
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("common.name")}</TableHead>
                  <TableHead>{t("computeCatalog.contentLibraries.colMode")}</TableHead>
                  <TableHead>{t("computeCatalog.contentLibraries.colItems")}</TableHead>
                  <TableHead>{t("computeCatalog.contentLibraries.colSyncStatus")}</TableHead>
                  <TableHead className="pr-6 text-right">{t("common.actions")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {libraries.map((lib) => {
                  const selected = lib.id === activeLib?.id;
                  return (
                    <TableRow
                      key={lib.id}
                      onClick={() => setSelectedLibraryId(lib.id)}
                      className={selected ? "cursor-pointer bg-accent/40" : "cursor-pointer"}
                    >
                      <TableCell className="pl-6">
                        <p className="font-medium">{lib.name}</p>
                        {lib.subscription_url ? (
                          <p className="font-mono text-[11px] text-muted-foreground">{lib.subscription_url}</p>
                        ) : lib.description ? (
                          <p className="text-xs text-muted-foreground">{lib.description}</p>
                        ) : null}
                      </TableCell>
                      <TableCell>
                        <Badge variant={lib.library_type === "subscribed" ? "default" : "secondary"} className="gap-1">
                          {lib.library_type === "subscribed" ? <Globe className="size-3" aria-hidden="true" /> : null}
                          {lib.library_type === "subscribed"
                            ? t("computeCatalog.contentLibraries.typeSubscribed")
                            : t("computeCatalog.contentLibraries.typeLocal")}
                        </Badge>
                      </TableCell>
                      <TableCell className="font-mono text-xs">{lib.item_count}</TableCell>
                      <TableCell>
                        <Badge variant={lib.sync_status === "failed" ? "destructive" : "outline"}>
                          {syncStatusLabel(lib.sync_status)}
                        </Badge>
                      </TableCell>
                      <TableCell className="pr-6 text-right" onClick={(e) => e.stopPropagation()}>
                        <div className="inline-flex items-center gap-1">
                          {canManage && lib.library_type === "subscribed" ? (
                            <Button
                              size="sm"
                              variant="outline"
                              disabled={syncLib.isPending}
                              onClick={() =>
                                syncLib.mutate(
                                  { libraryId: lib.id },
                                  {
                                    onSuccess: (res) =>
                                      toast({
                                        title: t("computeCatalog.contentLibraries.syncSuccessTitle"),
                                        description: t("computeCatalog.contentLibraries.syncSuccessDesc", {
                                          added: res.added_count,
                                          updated: res.updated_count,
                                        }),
                                      }),
                                    onError: (err) =>
                                      toast({
                                        title: t("computeCatalog.contentLibraries.syncErrorTitle"),
                                        description:
                                          err instanceof Error
                                            ? err.message
                                            : t("computeCatalog.contentLibraries.syncErrorFallback"),
                                        variant: "destructive",
                                      }),
                                  }
                                )
                              }
                            >
                              <RefreshCw className="mr-1.5 size-3.5" aria-hidden="true" />
                              {t("computeCatalog.contentLibraries.syncButton")}
                            </Button>
                          ) : null}
                          {canManage ? (
                            <Button
                              size="icon"
                              variant="ghost"
                              aria-label={t("computeCatalog.contentLibraries.deleteLibAria", { name: lib.name })}
                              onClick={() =>
                                deleteLib.mutate(lib.id, {
                                  onSuccess: () => toast({ title: t("computeCatalog.contentLibraries.deletedTitle") }),
                                  onError: (err) =>
                                    toast({
                                      title: t("computeCatalog.contentLibraries.deleteErrorTitle"),
                                      description:
                                        err instanceof Error
                                          ? err.message
                                          : t("computeCatalog.contentLibraries.deleteErrorFallback"),
                                      variant: "destructive",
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

      {activeLib ? (
        <Card>
          <CardHeader className="flex flex-row items-center justify-between gap-4 border-b pb-4">
            <div>
              <CardTitle className="text-base">
                {t("computeCatalog.contentLibraries.itemsTitle", { name: activeLib.name })}
              </CardTitle>
              <CardDescription>{t("computeCatalog.contentLibraries.itemsDesc")}</CardDescription>
            </div>
            {canManage ? (
              <div className="flex flex-wrap items-center gap-2">
                {activePools.length > 0 ? (
                  <ResourceSelect
                    value={targetPoolKey}
                    onValueChange={setTargetPoolKey}
                    className="h-8 w-56 text-xs"
                    placeholder={t("computeCatalog.contentLibraries.downloadPoolLabel")}
                    options={[
                      { value: "__metadata__", label: t("computeCatalog.contentLibraries.downloadMetadataOnly") },
                      ...activePools.map((pool) => {
                        const key = `${pool.node_id}:${pool.pool_uuid}`;
                        return ({
                          value: key,
                          label: `${pool.node_name} · ${pool.name} (${formatBytes(pool.available_bytes)})`,
                          filters: { [t("workloads.colNode")]: pool.node_name },
                        });
                      }),
                    ]}
                  />
                ) : null}
                <Button size="sm" variant="outline" onClick={() => setAddItemOpen(true)}>
                  <Plus className="mr-1.5 size-3.5" aria-hidden="true" />
                  {t("computeCatalog.contentLibraries.addItemButton")}
                </Button>
              </div>
            ) : null}
          </CardHeader>
          <CardContent className="p-0">
            {items.length === 0 ? (
              <EmptyState
                icon={DownloadCloud}
                title={t("computeCatalog.contentLibraries.emptyItemsTitle")}
                description={
                  activeLib.library_type === "subscribed"
                    ? t("computeCatalog.contentLibraries.emptyItemsSubscribed")
                    : t("computeCatalog.contentLibraries.emptyItemsLocal")
                }
              />
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="pl-6">{t("computeCatalog.contentLibraries.colItem")}</TableHead>
                    <TableHead>{t("computeCatalog.contentLibraries.colVersion")}</TableHead>
                    <TableHead>{t("computeCatalog.contentLibraries.colFormat")}</TableHead>
                    <TableHead>{t("computeCatalog.contentLibraries.colSize")}</TableHead>
                    <TableHead>{t("computeCatalog.contentLibraries.colProjectStatus")}</TableHead>
                    <TableHead className="pr-6 text-right">{t("common.actions")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {items.map((item) => (
                    <TableRow key={item.id}>
                      <TableCell className="pl-6">
                        <p className="font-medium">{item.name}</p>
                        <p className="font-mono text-[11px] text-muted-foreground">{item.sha256.slice(0, 16)}…</p>
                      </TableCell>
                      <TableCell>
                        <Badge variant="outline">{item.version}</Badge>
                        {item.os_family ? (
                          <span className="ml-2 text-xs text-muted-foreground">{item.os_family}</span>
                        ) : null}
                      </TableCell>
                      <TableCell className="uppercase text-xs font-mono">{item.item_type}</TableCell>
                      <TableCell className="text-xs text-muted-foreground">{formatBytes(item.file_bytes)}</TableCell>
                      <TableCell>
                        {item.cached_image_id || item.cached_iso_id ? (
                          <Badge variant="default" className="gap-1">
                            <CheckCircle2 className="size-3" aria-hidden="true" />
                            {t("computeCatalog.contentLibraries.statusPublished")}
                          </Badge>
                        ) : (
                          <Badge variant="secondary">{t("computeCatalog.contentLibraries.statusCatalogOnly")}</Badge>
                        )}
                      </TableCell>
                      <TableCell className="pr-6 text-right">
                        <div className="inline-flex items-center gap-1">
                          {canManage ? (
                            <>
                              <Button
                                size="sm"
                                variant="outline"
                                disabled={importItem.isPending}
                                onClick={() => {
                                  const usePool =
                                    targetPoolKey !== "__metadata__" && Boolean(item.source_url);
                                  const [poolNodeId, targetPoolUuid] = usePool ? targetPoolKey.split(":") : [];
                                  importItem.mutate(
                                    {
                                      itemId: item.id,
                                      body: {
                                        download_from_source: usePool,
                                        node_id: poolNodeId ?? null,
                                        pool_uuid: targetPoolUuid ?? null,
                                      },
                                    },
                                    {
                                      onSuccess: (res) =>
                                        toast({
                                          title: t("computeCatalog.contentLibraries.publishedTitle"),
                                          description: t("computeCatalog.contentLibraries.publishedDesc", {
                                            kind: res.target_kind,
                                            id: res.target_id.slice(0, 8),
                                          }),
                                        }),
                                      onError: (err) =>
                                        toast({
                                          title: t("computeCatalog.contentLibraries.publishErrorTitle"),
                                          description:
                                            err instanceof Error
                                              ? err.message
                                              : t("computeCatalog.contentLibraries.publishErrorFallback"),
                                          variant: "destructive",
                                        }),
                                    }
                                  );
                                }}
                              >
                                <DownloadCloud className="mr-1.5 size-3.5" aria-hidden="true" />
                                {targetPoolKey !== "__metadata__" && item.source_url
                                  ? t("computeCatalog.contentLibraries.pullPublishButton")
                                  : t("computeCatalog.contentLibraries.publishButton")}
                              </Button>
                              <Button
                                size="icon"
                                variant="ghost"
                                aria-label={t("computeCatalog.contentLibraries.removeItemAria", { name: item.name })}
                                onClick={() => deleteItem.mutate(item.id)}
                              >
                                <Trash2 className="size-3.5 text-destructive" aria-hidden="true" />
                              </Button>
                            </>
                          ) : null}
                        </div>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </CardContent>
        </Card>
      ) : null}

      {canManage ? (
        <>
          <Dialog open={createLibOpen} onOpenChange={setCreateLibOpen}>
            <DialogContent>
              <DialogHeader>
                <DialogTitle>{t("computeCatalog.contentLibraries.createDialogTitle")}</DialogTitle>
                <DialogDescription>{t("computeCatalog.contentLibraries.createDialogDesc")}</DialogDescription>
              </DialogHeader>
              <form onSubmit={handleCreateLibrary} className="space-y-4">
                <Field label={t("computeCatalog.contentLibraries.libNameLabel")} htmlFor="cl-name" required>
                  <Input
                    id="cl-name"
                    value={libName}
                    onChange={(e) => setLibName(e.target.value)}
                    placeholder={t("computeCatalog.contentLibraries.libNamePlaceholder")}
                  />
                </Field>
                <Field label={t("computeCatalog.contentLibraries.libTypeLabel")}>
                  <Select value={libType} onValueChange={(v) => setLibType(v as "local" | "subscribed")}>
                    <SelectTrigger className="w-full">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="local">{t("computeCatalog.contentLibraries.libTypeLocal")}</SelectItem>
                      <SelectItem value="subscribed">{t("computeCatalog.contentLibraries.libTypeSubscribed")}</SelectItem>
                    </SelectContent>
                  </Select>
                </Field>
                {libType === "subscribed" ? (
                  <>
                    <Field label={t("computeCatalog.contentLibraries.subUrlLabel")} htmlFor="cl-url" required>
                      <Input
                        id="cl-url"
                        value={subUrl}
                        onChange={(e) => setSubUrl(e.target.value)}
                        placeholder={t("computeCatalog.contentLibraries.subUrlPlaceholder")}
                      />
                    </Field>
                    <label className="flex items-center gap-2 text-xs">
                      <Checkbox checked={autoSync} onCheckedChange={(c) => setAutoSync(c === true)} />
                      {t("computeCatalog.contentLibraries.autoSyncLabel")}
                    </label>
                  </>
                ) : null}
                <Field label={t("common.description")} htmlFor="cl-desc">
                  <Input
                    id="cl-desc"
                    value={libDesc}
                    onChange={(e) => setLibDesc(e.target.value)}
                    placeholder={t("computeCatalog.contentLibraries.libDescPlaceholder")}
                  />
                </Field>
                <DialogFooter>
                  <Button type="button" variant="outline" onClick={() => setCreateLibOpen(false)}>
                    {t("common.cancel")}
                  </Button>
                  <Button type="submit" disabled={createLib.isPending || !libName.trim()}>
                    {t("computeCatalog.contentLibraries.createLibSubmit")}
                  </Button>
                </DialogFooter>
              </form>
            </DialogContent>
          </Dialog>

          <Dialog open={addItemOpen} onOpenChange={setAddItemOpen}>
            <DialogContent>
              <DialogHeader>
                <DialogTitle>{t("computeCatalog.contentLibraries.addItemDialogTitle")}</DialogTitle>
                <DialogDescription>{t("computeCatalog.contentLibraries.addItemDialogDesc")}</DialogDescription>
              </DialogHeader>
              <form onSubmit={handleAddItem} className="space-y-4">
                <div className="grid gap-3 sm:grid-cols-2">
                  <Field label={t("common.name")} htmlFor="cli-name" required>
                    <Input
                      id="cli-name"
                      value={itemName}
                      onChange={(e) => setItemName(e.target.value)}
                      placeholder={t("computeCatalog.contentLibraries.itemNamePlaceholder")}
                    />
                  </Field>
                  <Field label={t("computeCatalog.contentLibraries.itemVersionLabel")} htmlFor="cli-ver" required>
                    <Input
                      id="cli-ver"
                      value={itemVersion}
                      onChange={(e) => setItemVersion(e.target.value)}
                      placeholder={t("computeCatalog.contentLibraries.itemVersionPlaceholder")}
                    />
                  </Field>
                </div>
                <div className="grid gap-3 sm:grid-cols-2">
                  <Field label={t("computeCatalog.contentLibraries.colFormat")}>
                    <Select value={itemType} onValueChange={(v) => setItemType(v as "qcow2" | "raw" | "iso")}>
                      <SelectTrigger className="w-full">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="qcow2">qcow2</SelectItem>
                        <SelectItem value="raw">raw</SelectItem>
                        <SelectItem value="iso">iso</SelectItem>
                      </SelectContent>
                    </Select>
                  </Field>
                  <Field label={t("computeCatalog.contentLibraries.osFamilyLabel")} htmlFor="cli-os">
                    <Input
                      id="cli-os"
                      value={osFamily}
                      onChange={(e) => setOsFamily(e.target.value)}
                      placeholder={t("computeCatalog.contentLibraries.osFamilyPlaceholder")}
                    />
                  </Field>
                </div>
                <Field label={t("computeCatalog.contentLibraries.sha256Label")} htmlFor="cli-sha" required>
                  <Input
                    id="cli-sha"
                    value={itemSha256}
                    onChange={(e) => setItemSha256(e.target.value)}
                    placeholder={t("computeCatalog.contentLibraries.sha256Placeholder")}
                    className="font-mono text-xs"
                  />
                </Field>
                <div className="grid gap-3 sm:grid-cols-2">
                  <Field label={t("computeCatalog.contentLibraries.fileSizeLabel")} htmlFor="cli-size" required>
                    <Input id="cli-size" type="number" min={1} value={itemSizeMiB} onChange={(e) => setItemSizeMiB(e.target.value)} />
                  </Field>
                  {itemType !== "iso" ? (
                    <Field label={t("computeCatalog.contentLibraries.virtualSizeLabel")} htmlFor="cli-vsize">
                      <Input
                        id="cli-vsize"
                        type="number"
                        min={1}
                        value={itemVirtualGiB}
                        onChange={(e) => setItemVirtualGiB(e.target.value)}
                      />
                    </Field>
                  ) : null}
                </div>
                <Field label={t("computeCatalog.contentLibraries.sourceUrlLabel")} htmlFor="cli-src">
                  <Input
                    id="cli-src"
                    value={itemSourceUrl}
                    onChange={(e) => setItemSourceUrl(e.target.value)}
                    placeholder={t("computeCatalog.contentLibraries.sourceUrlPlaceholder")}
                  />
                </Field>
                <DialogFooter>
                  <Button type="button" variant="outline" onClick={() => setAddItemOpen(false)}>
                    {t("common.cancel")}
                  </Button>
                  <Button type="submit" disabled={addItem.isPending || !itemName.trim() || itemSha256.trim().length !== 64}>
                    {t("computeCatalog.contentLibraries.registerItemSubmit")}
                  </Button>
                </DialogFooter>
              </form>
            </DialogContent>
          </Dialog>
        </>
      ) : null}
    </div>
  );
}

export function CustomizationSpecsSection({ projectId, canManage }: { projectId: string; canManage: boolean }) {
  const { t } = useI18n();
  const { toast } = useToast();
  const [createOpen, setCreateOpen] = React.useState(false);
  const [previewData, setPreviewData] = React.useState<CustomizationRenderPreview | null>(null);

  const [specName, setSpecName] = React.useState("");
  const [osFamily, setOsFamily] = React.useState<"linux" | "windows">("linux");
  const [hostnamePattern, setHostnamePattern] = React.useState("{name}");
  const [username, setUsername] = React.useState("ubuntu");
  const [keysText, setKeysText] = React.useState("");
  const [timezone, setTimezone] = React.useState("UTC");
  const [dnsDomain, setDnsDomain] = React.useState("");
  const [ntpText, setNtpText] = React.useState("");
  const [dhcp4, setDhcp4] = React.useState(true);
  const [ipv4Cidr, setIpv4Cidr] = React.useState("");
  const [gateway4, setGateway4] = React.useState("");
  const [dnsText, setDnsText] = React.useState("");
  const [packagesText, setPackagesText] = React.useState("");

  const specsQuery = useCustomizationSpecs(projectId);
  const createSpec = useCreateCustomizationSpec(projectId);
  const deleteSpec = useDeleteCustomizationSpec(projectId);
  const previewSpec = usePreviewCustomizationSpec(projectId);
  const specs: CustomizationSpecView[] = specsQuery.data ?? [];

  const splitCsv = (text: string): string[] =>
    text
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);

  const handleCreate = (e: React.FormEvent) => {
    e.preventDefault();
    const keys = keysText
      .split("\n")
      .map((k) => k.trim())
      .filter(Boolean);
    createSpec.mutate(
      {
        name: specName.trim(),
        os_family: osFamily,
        hostname_pattern: hostnamePattern.trim() || "{name}",
        username: username.trim() || "ubuntu",
        ssh_authorized_keys: keys,
        timezone: timezone.trim() || null,
        dns_domain: dnsDomain.trim() || null,
        ntp_servers: splitCsv(ntpText),
        dhcp4,
        ipv4_cidr: dhcp4 ? null : ipv4Cidr.trim() || null,
        gateway4: dhcp4 ? null : gateway4.trim() || null,
        nameservers: dhcp4 ? [] : splitCsv(dnsText),
        packages: splitCsv(packagesText),
        description: "",
      },
      {
        onSuccess: (created) => {
          setCreateOpen(false);
          setSpecName("");
          toast({
            title: t("computeCatalog.customizationSpecs.savedTitle"),
            description: t("computeCatalog.customizationSpecs.savedDesc", { name: created.name }),
          });
        },
        onError: (err) =>
          toast({
            title: t("computeCatalog.customizationSpecs.saveErrorTitle"),
            description:
              err instanceof Error ? err.message : t("computeCatalog.customizationSpecs.saveErrorFallback"),
            variant: "destructive",
          }),
      }
    );
  };

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.catalog")}
        title={t("nav.sections.customization-specs")}
        description={t("sections.descriptions.customization-specs")}
        actions={
          canManage ? (
            <Button onClick={() => setCreateOpen(true)} className="gap-1.5">
              <Plus className="size-4" aria-hidden="true" />
              {t("computeCatalog.customizationSpecs.newSpec")}
            </Button>
          ) : null
        }
      />

      <Card>
        <CardHeader className="border-b pb-4">
          <CardTitle className="flex items-center gap-2 text-base">
            <FileCode2 className="size-4 text-primary" aria-hidden="true" />
            {t("computeCatalog.customizationSpecs.listTitle", { count: specs.length })}
          </CardTitle>
          <CardDescription>{t("computeCatalog.customizationSpecs.listDesc")}</CardDescription>
        </CardHeader>
        <CardContent className="p-0">
          {specs.length === 0 ? (
            <EmptyState
              icon={FileCode2}
              title={t("computeCatalog.customizationSpecs.emptyTitle")}
              description={t("computeCatalog.customizationSpecs.emptyDesc")}
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("common.name")}</TableHead>
                  <TableHead>{t("computeCatalog.customizationSpecs.colHostname")}</TableHead>
                  <TableHead>{t("computeCatalog.customizationSpecs.colUserTimezone")}</TableHead>
                  <TableHead>{t("computeCatalog.customizationSpecs.colNetwork")}</TableHead>
                  <TableHead className="pr-6 text-right">{t("common.actions")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {specs.map((spec) => (
                  <TableRow key={spec.id}>
                    <TableCell className="pl-6">
                      <p className="font-medium">{spec.name}</p>
                      <Badge variant="outline" className="mt-0.5 text-[10px] uppercase">
                        {spec.os_family}
                      </Badge>
                    </TableCell>
                    <TableCell className="font-mono text-xs">{spec.hostname_pattern}</TableCell>
                    <TableCell className="text-xs text-muted-foreground">
                      {spec.username} · {spec.timezone ?? "UTC"}
                      {spec.packages.length > 0
                        ? ` · ${t("computeCatalog.customizationSpecs.pkgCount", { count: spec.packages.length })}`
                        : ""}
                    </TableCell>
                    <TableCell>
                      {spec.dhcp4 ? (
                        <Badge variant="secondary">{t("computeCatalog.customizationSpecs.dhcp4Badge")}</Badge>
                      ) : (
                        <span className="font-mono text-xs">{spec.ipv4_cidr}</span>
                      )}
                    </TableCell>
                    <TableCell className="pr-6 text-right">
                      <div className="inline-flex items-center gap-1">
                        <Button
                          size="sm"
                          variant="outline"
                          disabled={previewSpec.isPending}
                          onClick={() =>
                            previewSpec.mutate(
                              { specId: spec.id, vmName: "web-01" },
                              {
                                onSuccess: (rendered) => setPreviewData(rendered),
                                onError: (err) =>
                                  toast({
                                    title: t("computeCatalog.customizationSpecs.previewErrorTitle"),
                                    description:
                                      err instanceof Error
                                        ? err.message
                                        : t("computeCatalog.customizationSpecs.previewErrorFallback"),
                                    variant: "destructive",
                                  }),
                              }
                            )
                          }
                        >
                          <Eye className="mr-1.5 size-3.5" aria-hidden="true" />
                          {t("computeCatalog.customizationSpecs.previewButton")}
                        </Button>
                        {canManage ? (
                          <Button
                            size="icon"
                            variant="ghost"
                            aria-label={t("computeCatalog.customizationSpecs.deleteAria", { name: spec.name })}
                            onClick={() => deleteSpec.mutate(spec.id)}
                          >
                            <Trash2 className="size-3.5 text-destructive" aria-hidden="true" />
                          </Button>
                        ) : null}
                      </div>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      {canManage ? (
        <Dialog open={createOpen} onOpenChange={setCreateOpen}>
          <DialogContent className="sm:max-w-xl">
            <DialogHeader>
              <DialogTitle>{t("computeCatalog.customizationSpecs.dialogTitle")}</DialogTitle>
              <DialogDescription>{t("computeCatalog.customizationSpecs.dialogDesc")}</DialogDescription>
            </DialogHeader>
            <form onSubmit={handleCreate} className="space-y-4">
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label={t("computeCatalog.customizationSpecs.specNameLabel")} htmlFor="cs-name" required>
                  <Input
                    id="cs-name"
                    value={specName}
                    onChange={(e) => setSpecName(e.target.value)}
                    placeholder={t("computeCatalog.customizationSpecs.specNamePlaceholder")}
                  />
                </Field>
                <Field label={t("computeCatalog.customizationSpecs.osFamilyLabel")}>
                  <Select value={osFamily} onValueChange={(v) => setOsFamily(v as "linux" | "windows")}>
                    <SelectTrigger className="w-full">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="linux">{t("computeCatalog.customizationSpecs.osLinux")}</SelectItem>
                      <SelectItem value="windows">{t("computeCatalog.customizationSpecs.osWindows")}</SelectItem>
                    </SelectContent>
                  </Select>
                </Field>
              </div>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label={t("computeCatalog.customizationSpecs.colHostname")} htmlFor="cs-host" required>
                  <Input id="cs-host" value={hostnamePattern} onChange={(e) => setHostnamePattern(e.target.value)} />
                </Field>
                <Field label={t("computeCatalog.customizationSpecs.usernameLabel")} htmlFor="cs-user" required>
                  <Input id="cs-user" value={username} onChange={(e) => setUsername(e.target.value)} />
                </Field>
              </div>
              <Field label={t("computeCatalog.customizationSpecs.sshKeysLabel")} htmlFor="cs-keys" required>
                <Textarea
                  id="cs-keys"
                  rows={3}
                  value={keysText}
                  onChange={(e) => setKeysText(e.target.value)}
                  placeholder="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA..."
                  className="font-mono text-xs"
                />
              </Field>
              <div className="grid gap-3 sm:grid-cols-3">
                <Field label={t("computeCatalog.customizationSpecs.timezoneLabel")} htmlFor="cs-tz">
                  <Input id="cs-tz" value={timezone} onChange={(e) => setTimezone(e.target.value)} placeholder="UTC" />
                </Field>
                <Field label={t("computeCatalog.customizationSpecs.dnsDomainLabel")} htmlFor="cs-dom">
                  <Input id="cs-dom" value={dnsDomain} onChange={(e) => setDnsDomain(e.target.value)} placeholder="prod.internal" />
                </Field>
                <Field label={t("computeCatalog.customizationSpecs.ntpLabel")} htmlFor="cs-ntp">
                  <Input id="cs-ntp" value={ntpText} onChange={(e) => setNtpText(e.target.value)} placeholder="pool.ntp.org" />
                </Field>
              </div>
              <Field label={t("computeCatalog.customizationSpecs.packagesLabel")} htmlFor="cs-pkg">
                <Input id="cs-pkg" value={packagesText} onChange={(e) => setPackagesText(e.target.value)} placeholder="qemu-guest-agent, curl" />
              </Field>
              <div className="space-y-3 rounded-lg border p-3">
                <div className="flex items-center gap-2">
                  <Checkbox id="cs-dhcp4" checked={dhcp4} onCheckedChange={(c) => setDhcp4(c === true)} />
                  <Label htmlFor="cs-dhcp4" className="text-xs font-medium">
                    {t("computeCatalog.customizationSpecs.useDhcp4Label")}
                  </Label>
                </div>
                {!dhcp4 ? (
                  <div className="grid gap-3 sm:grid-cols-3">
                    <Field label={t("computeCatalog.customizationSpecs.ipv4CidrLabel")} htmlFor="cs-cidr" required>
                      <Input id="cs-cidr" value={ipv4Cidr} onChange={(e) => setIpv4Cidr(e.target.value)} placeholder="10.0.10.25/24" />
                    </Field>
                    <Field label={t("computeCatalog.customizationSpecs.gatewayLabel")} htmlFor="cs-gw">
                      <Input id="cs-gw" value={gateway4} onChange={(e) => setGateway4(e.target.value)} placeholder="10.0.10.1" />
                    </Field>
                    <Field label={t("computeCatalog.customizationSpecs.dnsLabel")} htmlFor="cs-dns">
                      <Input id="cs-dns" value={dnsText} onChange={(e) => setDnsText(e.target.value)} placeholder="1.1.1.1, 8.8.8.8" />
                    </Field>
                  </div>
                ) : null}
              </div>
              <DialogFooter>
                <Button type="button" variant="outline" onClick={() => setCreateOpen(false)}>
                  {t("common.cancel")}
                </Button>
                <Button type="submit" disabled={createSpec.isPending || !specName.trim() || !keysText.trim()}>
                  {t("computeCatalog.customizationSpecs.saveSubmit")}
                </Button>
              </DialogFooter>
            </form>
          </DialogContent>
        </Dialog>
      ) : null}

      <Dialog open={previewData !== null} onOpenChange={(open) => !open && setPreviewData(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {t("computeCatalog.customizationSpecs.previewTitle", { name: previewData?.vm_name ?? "" })}
            </DialogTitle>
            <DialogDescription>{t("computeCatalog.customizationSpecs.previewDesc")}</DialogDescription>
          </DialogHeader>
          <pre className="max-h-72 overflow-auto rounded-lg border bg-muted/40 p-3 font-mono text-xs">
            {JSON.stringify(previewData?.cloud_init ?? {}, null, 2)}
          </pre>
        </DialogContent>
      </Dialog>
    </div>
  );
}
