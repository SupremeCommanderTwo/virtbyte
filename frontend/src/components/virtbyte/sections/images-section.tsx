"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { CloudUpload, Disc3, Layers, Loader2, Plus, Search, Trash2, X } from "lucide-react";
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
import { Progress } from "@/components/ui/progress";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/hooks/use-toast";
import { DEFAULT_HARDWARE, hardwareOverrideNames, normalizeHardware } from "@/lib/hardware";
import { cn } from "@/lib/utils";
import {
  useDeleteImage,
  useImage,
  useImages,
  useInfiniteImages,
  usePullImageFromUrl,
  useUploadImage,
  type UploadProgress,
} from "@/queries/images";
import { usePools } from "@/queries/storage";
import { useImageStorageStatus } from "@/queries/storage-ops";
import { useCreateTemplate, useInfiniteTemplates, useTemplate } from "@/queries/templates";
import { CopyButton } from "../copy-button";
import { QueryErrorState } from "@/components/virtbyte/query-error-state";
import { EmptyState } from "../empty-state";
import { Field, PresetChips, ReviewGroup, ReviewRow, SliderInput } from "../form-bits";
import { imageStorageToastAction, ImageStorageNotice } from "../image-storage-notice";
import { useI18n } from "../i18n-provider";
import { SectionHeader } from "../section-header";
import { StatusBadge } from "../status-badge";
import type { SectionId } from "../types";

const ACCEPTED_EXTENSIONS = [".qcow2", ".raw", ".img"];

function defaultImageName(fileName: string): string {
  const base = fileName.replace(/\.(qcow2|raw|img)$/i, "");
  return base || fileName;
}

export function ImagesSection({
  projectId,
  admin,
  onNavigate,
}: {
  projectId: string;
  admin: boolean;
  onNavigate?: (section: SectionId) => void;
}) {
  const { t, locale, formatAge, formatAbsolute, formatBytes } = useI18n();
  const { toast } = useToast();
  const [imageSearch, setImageSearch] = React.useState("");
  const [selectedImageId, setSelectedImageId] = React.useState<string | null>(null);
  const [uploadOpen, setUploadOpen] = React.useState(false);

  const imagesQuery = useInfiniteImages(projectId, { search: imageSearch, refetchInterval: 4_000 });
  const poolsQuery = usePools({ enabled: admin });
  const imageStatusQuery = useImageStorageStatus({ enabled: admin });
  const uploadImage = useUploadImage(projectId);
  const pullImageUrl = usePullImageFromUrl(projectId);
  const deleteImage = useDeleteImage(projectId);

  const fileInputRef = React.useRef<HTMLInputElement>(null);
  const [uploadMode, setUploadMode] = React.useState<"file" | "url">("file");
  const [dragging, setDragging] = React.useState(false);
  const [selectedFile, setSelectedFile] = React.useState<File | null>(null);
  const [imageName, setImageName] = React.useState("");
  const [sourceUrl, setSourceUrl] = React.useState("");
  const [expectedSha256, setExpectedSha256] = React.useState("");
  const [selectedPoolKey, setSelectedPoolKey] = React.useState<string>("");
  const [uploadProgress, setUploadProgress] = React.useState<UploadProgress | null>(null);

  const activePools = React.useMemo(
    () => (poolsQuery.data ?? []).filter((p) => p.state === "running" && !p.stale),
    [poolsQuery.data]
  );
  const backendStoreConfigured = Boolean(imageStatusQuery.data?.configured);
  const effectivePoolKey =
    selectedPoolKey ||
    (activePools[0] ? `${activePools[0].node_id}:${activePools[0].pool_uuid}` : backendStoreConfigured ? "__backend__" : "");

  const images = React.useMemo(
    () => imagesQuery.data?.pages.flatMap((page) => page.items) ?? [],
    [imagesQuery.data]
  );

  const acceptFile = (file: File | undefined) => {
    if (!file) return;
    setSelectedFile(file);
    setImageName(defaultImageName(file.name));
  };

  const handleUpload = (e: React.FormEvent) => {
    e.preventDefault();
    if (uploadMode === "url") {
      if (!imageName.trim() || !sourceUrl.trim() || !effectivePoolKey || effectivePoolKey === "__backend__" || pullImageUrl.isPending) {
        return;
      }
      const [targetNodeId, targetPoolUuid] = effectivePoolKey.split(":");
      pullImageUrl.mutate(
        {
          name: imageName.trim(),
          sourceUrl: sourceUrl.trim(),
          nodeId: targetNodeId,
          poolUuid: targetPoolUuid,
          expectedSha256: expectedSha256.trim() || undefined,
        },
        {
          onSuccess: () => {
            toast({
              title: t("computeCatalog.images.pullSuccessTitle"),
              description: t("computeCatalog.images.uploadSuccessReadyDesc", { name: imageName.trim() }),
            });
            setImageName("");
            setSourceUrl("");
            setExpectedSha256("");
            setUploadOpen(false);
          },
          onError: (error) => {
            toast({
              variant: "destructive",
              title: t("computeCatalog.images.pullErrorTitle"),
              description: error instanceof Error ? error.message : t("computeCatalog.images.uploadErrorFallback"),
            });
          },
        }
      );
      return;
    }

    if (!selectedFile || !imageName.trim() || !effectivePoolKey || uploadImage.isPending) return;

    const useBackend = effectivePoolKey === "__backend__";
    const [targetNodeId, targetPoolUuid] = useBackend ? [null, null] : effectivePoolKey.split(":");
    setUploadProgress({ label: t("computeCatalog.images.preparingUpload"), fraction: 0 });
    uploadImage.mutate(
      {
        file: selectedFile,
        name: imageName.trim(),
        nodeId: targetNodeId,
        poolUuid: targetPoolUuid,
        onProgress: setUploadProgress,
      },
      {
        onSuccess: (uploaded) => {
          toast({
            title: t("computeCatalog.images.uploadSuccessTitle"),
            description:
              uploaded.state === "READY"
                ? t("computeCatalog.images.uploadSuccessReadyDesc", { name: imageName.trim() })
                : t("computeCatalog.images.uploadSuccessDesc", { name: imageName.trim() }),
          });
          setSelectedFile(null);
          setImageName("");
          setUploadProgress(null);
          setUploadOpen(false);
          if (fileInputRef.current) fileInputRef.current.value = "";
        },
        onError: (error) => {
          setUploadProgress(null);
          toast({
            variant: "destructive",
            title: t("computeCatalog.images.uploadErrorTitle"),
            description: error instanceof Error ? error.message : t("computeCatalog.images.uploadErrorFallback"),
            action: imageStorageToastAction(error, {
              admin,
              onNavigate,
              onBeforeNavigate: () => setUploadOpen(false),
              locale,
            }),
          });
        },
      }
    );
  };

  return (
    <div className="space-y-5">
      <SectionHeader
        eyebrow={t("sections.eyebrows.catalog")}
        title={t("nav.sections.images")}
        description={t("sections.descriptions.images")}
        actions={
          admin ? (
            <Button onClick={() => setUploadOpen(true)} className="gap-1.5">
              <CloudUpload className="size-4" aria-hidden="true" />
              {t("computeCatalog.images.uploadImage")}
            </Button>
          ) : null
        }
      />

      <ImageStorageNotice admin={admin} onNavigate={onNavigate} />

      <Card>
        <CardHeader className="flex flex-col gap-3 border-b pb-4 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <CardTitle>{t("computeCatalog.images.catalogTitle")}</CardTitle>
            <CardDescription>{t("computeCatalog.images.catalogDesc")}</CardDescription>
          </div>
          <div className="relative w-full sm:w-64">
            <Search
              className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground"
              aria-hidden="true"
            />
            <Input
              value={imageSearch}
              onChange={(e) => setImageSearch(e.target.value)}
              placeholder={t("computeCatalog.images.searchPlaceholder")}
              className="pl-8"
            />
          </div>
        </CardHeader>
        <CardContent className="p-0">
          {imagesQuery.isError && <QueryErrorState query={imagesQuery} />}
          {imagesQuery.isError && imagesQuery.data === undefined ? null : imagesQuery.isLoading ? (
            <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" aria-hidden="true" />
              {t("computeCatalog.images.loading")}
            </div>
          ) : images.length === 0 ? (
            <EmptyState
              icon={Disc3}
              title={
                imageSearch
                  ? t("computeCatalog.images.emptySearchTitle")
                  : t("computeCatalog.images.emptyTitle")
              }
              description={t("computeCatalog.images.emptyDesc")}
              action={
                admin && !imageSearch ? (
                  <Button size="sm" onClick={() => setUploadOpen(true)} className="gap-1.5">
                    <CloudUpload className="size-4" aria-hidden="true" />
                    {t("computeCatalog.images.uploadImage")}
                  </Button>
                ) : null
              }
            />
          ) : (
            <>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="pl-6">{t("computeCatalog.images.colName")}</TableHead>
                    <TableHead>{t("computeCatalog.images.colState")}</TableHead>
                    <TableHead>{t("computeCatalog.images.colFormat")}</TableHead>
                    <TableHead>{t("computeCatalog.images.colStoredSize")}</TableHead>
                    <TableHead>{t("computeCatalog.images.colVirtualSize")}</TableHead>
                    <TableHead className={admin ? "" : "pr-6 text-right"}>{t("computeCatalog.images.colUploaded")}</TableHead>
                    {admin ? <TableHead className="pr-6 text-right">{t("storageNetwork.isos.colAction")}</TableHead> : null}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {images.map((image) => (
                    <TableRow key={image.id}>
                      <TableCell className="pl-6">
                        <div className="space-y-0.5">
                          <div className="flex items-center gap-1.5">
                            <button
                              type="button"
                              onClick={() => setSelectedImageId(image.id)}
                              className="cursor-pointer font-medium text-foreground hover:text-primary hover:underline underline-offset-4"
                            >
                              {image.name}
                            </button>
                            <CopyButton
                              value={image.id}
                              label={t("computeCatalog.images.copyIdAria", { id: image.id })}
                            />
                          </div>
                          {image.volume_name ? (
                            <p className="font-mono text-[11px] text-muted-foreground">{image.volume_name}</p>
                          ) : null}
                          {image.error_code ? (
                            <p className="text-xs text-destructive">
                              {t("computeCatalog.images.errorPrefix", { code: image.error_code })}
                            </p>
                          ) : null}
                        </div>
                      </TableCell>
                      <TableCell>
                        <StatusBadge status={image.state} />
                      </TableCell>
                      <TableCell>
                        {image.source_format ? (
                          <Badge variant="outline" className="font-mono text-[11px]">
                            {image.source_format}
                          </Badge>
                        ) : (
                          <span className="text-xs text-muted-foreground">—</span>
                        )}
                      </TableCell>
                      <TableCell className="tabular-nums text-muted-foreground">
                        {formatBytes(image.file_bytes ?? image.source_bytes)}
                      </TableCell>
                      <TableCell className="tabular-nums text-muted-foreground">
                        {formatBytes(image.virtual_bytes)}
                      </TableCell>
                      <TableCell
                        className={admin ? "text-xs text-muted-foreground" : "pr-6 text-right text-xs text-muted-foreground"}
                        title={formatAbsolute(image.created_at_unix_ms)}
                      >
                        {formatAge(image.created_at_unix_ms)}
                      </TableCell>
                      {admin ? (
                        <TableCell className="pr-6 text-right">
                          <Button
                            size="sm"
                            variant="ghost"
                            disabled={deleteImage.isPending}
                            onClick={() =>
                              deleteImage.mutate(image.id, {
                                onSuccess: () =>
                                  toast({ title: t("computeCatalog.images.deletedTitle"), description: image.name }),
                                onError: (err) =>
                                  toast({
                                    variant: "destructive",
                                    title: t("computeCatalog.images.deleteErrorTitle"),
                                    description:
                                      err instanceof Error
                                        ? err.message
                                        : t("computeCatalog.images.deleteErrorFallback"),
                                  }),
                              })
                            }
                          >
                            <Trash2 className="size-3.5 text-destructive" aria-hidden="true" />
                          </Button>
                        </TableCell>
                      ) : null}
                    </TableRow>
                  ))}
                </TableBody>
              </Table>

              {imagesQuery.hasNextPage ? (
                <div className="flex justify-center border-t py-4">
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => imagesQuery.fetchNextPage()}
                    disabled={imagesQuery.isFetchingNextPage}
                  >
                    {imagesQuery.isFetchingNextPage
                      ? t("computeCatalog.images.loadingMore")
                      : t("computeCatalog.images.loadMore")}
                  </Button>
                </div>
              ) : null}
            </>
          )}
        </CardContent>
      </Card>

      {admin ? (
        <Dialog open={uploadOpen} onOpenChange={(open) => !uploadImage.isPending && setUploadOpen(open)}>
          <DialogContent className="sm:max-w-lg">
            <DialogHeader>
              <DialogTitle>{t("computeCatalog.images.uploadDialogTitle")}</DialogTitle>
              <DialogDescription>{t("computeCatalog.images.uploadDialogDesc")}</DialogDescription>
            </DialogHeader>
            <form onSubmit={handleUpload} className="space-y-4">
              <ImageStorageNotice
                admin={admin}
                onNavigate={onNavigate}
                onBeforeNavigate={() => setUploadOpen(false)}
              />
              <div className="grid grid-cols-2 gap-2 rounded-lg bg-muted p-1">
                <Button
                  type="button"
                  size="sm"
                  variant={uploadMode === "file" ? "default" : "ghost"}
                  onClick={() => setUploadMode("file")}
                >
                  {t("computeCatalog.images.modeUploadFile")}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant={uploadMode === "url" ? "default" : "ghost"}
                  onClick={() => setUploadMode("url")}
                >
                  {t("computeCatalog.images.modePullUrl")}
                </Button>
              </div>
              <Field label={t("storageNetwork.isos.targetPoolLabel")}>
                <ResourceSelect
                  value={effectivePoolKey}
                  onValueChange={setSelectedPoolKey}
                  placeholder={t("storageNetwork.isos.targetPoolPlaceholder")}
                  title={t("storageNetwork.isos.targetPoolLabel")}
                  options={[
                    ...activePools.map((pool) => {
                      const key = `${pool.node_id}:${pool.pool_uuid}`;
                      return ({
                        value: key,
                        label: `${pool.node_name} · ${pool.name}${pool.shared ? ` · ${t("storageNetwork.pools.sharedBadge")}` : ""} (${formatBytes(pool.available_bytes)})`,
                        filters: { [t("workloads.colNode")]: pool.node_name },
                      });
                    }),
                    uploadMode === "file" && backendStoreConfigured ? { value: "__backend__", label: t("storageNetwork.isos.backendFallbackOption") } : null,
                  ]}
                />
              </Field>
              {uploadMode === "url" ? (
                <>
                  <Field label={t("computeCatalog.images.imageNameLabel")} htmlFor="image-name" required>
                    <Input
                      id="image-name"
                      value={imageName}
                      onChange={(e) => setImageName(e.target.value)}
                      placeholder={t("computeCatalog.images.imageNamePlaceholder")}
                      disabled={pullImageUrl.isPending}
                    />
                  </Field>
                  <Field label={t("computeCatalog.images.sourceUrlLabel")} htmlFor="image-source-url" required>
                    <Input
                      id="image-source-url"
                      value={sourceUrl}
                      onChange={(e) => setSourceUrl(e.target.value)}
                      placeholder={t("computeCatalog.images.sourceUrlPlaceholder")}
                      disabled={pullImageUrl.isPending}
                    />
                  </Field>
                  <Field label={t("computeCatalog.images.expectedSha256Label")} htmlFor="image-source-sha">
                    <Input
                      id="image-source-sha"
                      value={expectedSha256}
                      onChange={(e) => setExpectedSha256(e.target.value)}
                      placeholder={t("computeCatalog.images.expectedSha256Placeholder")}
                      disabled={pullImageUrl.isPending}
                    />
                  </Field>
                  <DialogFooter>
                    <Button type="button" variant="outline" onClick={() => setUploadOpen(false)}>
                      {t("common.cancel")}
                    </Button>
                    <Button
                      type="submit"
                      disabled={
                        !imageName.trim() ||
                        !sourceUrl.trim() ||
                        !effectivePoolKey ||
                        effectivePoolKey === "__backend__" ||
                        pullImageUrl.isPending
                      }
                    >
                      {pullImageUrl.isPending ? (
                        <>
                          <Loader2 className="mr-1.5 size-4 animate-spin" aria-hidden="true" />
                          {t("computeCatalog.images.pulling")}
                        </>
                      ) : (
                        t("computeCatalog.images.pullSubmit")
                      )}
                    </Button>
                  </DialogFooter>
                </>
              ) : (
                <>
              <div
                role="button"
                tabIndex={0}
                onClick={() => fileInputRef.current?.click()}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    fileInputRef.current?.click();
                  }
                }}
                onDragOver={(e) => {
                  e.preventDefault();
                  setDragging(true);
                }}
                onDragLeave={() => setDragging(false)}
                onDrop={(e) => {
                  e.preventDefault();
                  setDragging(false);
                  acceptFile(e.dataTransfer.files[0]);
                }}
                className={cn(
                  "flex cursor-pointer flex-col items-center justify-center gap-2 rounded-xl border-2 border-dashed px-6 py-8 text-center transition-colors",
                  dragging ? "border-primary bg-primary/5" : "border-border hover:bg-muted/40"
                )}
              >
                <CloudUpload className="size-7 text-muted-foreground" aria-hidden="true" />
                {selectedFile ? (
                  <div className="space-y-0.5">
                    <p className="text-sm font-medium text-foreground">{selectedFile.name}</p>
                    <p className="text-xs text-muted-foreground">{formatBytes(selectedFile.size)}</p>
                  </div>
                ) : (
                  <div className="space-y-0.5">
                    <p className="text-sm font-medium text-foreground">
                      {t("computeCatalog.images.dropPrompt", { qcow2: ".qcow2", raw: ".raw" })}
                    </p>
                    <p className="text-xs text-muted-foreground">
                      {t("computeCatalog.images.supportedExtensions", {
                        extensions: ACCEPTED_EXTENSIONS.join(", "),
                      })}
                    </p>
                  </div>
                )}
                <input
                  ref={fileInputRef}
                  type="file"
                  accept={ACCEPTED_EXTENSIONS.join(",")}
                  className="hidden"
                  onChange={(e) => acceptFile(e.target.files?.[0])}
                />
              </div>

              {selectedFile ? (
                <Field label={t("computeCatalog.images.imageNameLabel")} htmlFor="image-name" required>
                  <Input
                    id="image-name"
                    value={imageName}
                    onChange={(e) => setImageName(e.target.value)}
                    placeholder={t("computeCatalog.images.imageNamePlaceholder")}
                    disabled={uploadImage.isPending}
                  />
                </Field>
              ) : null}

              {uploadProgress ? (
                <div className="space-y-1.5 rounded-lg border bg-muted/30 p-3">
                  <div className="flex items-center justify-between text-xs">
                    <span className="font-medium text-foreground">{uploadProgress.label}</span>
                    {uploadProgress.fraction != null ? (
                      <span className="tabular-nums text-muted-foreground">
                        {Math.round(uploadProgress.fraction * 100)}%
                      </span>
                    ) : null}
                  </div>
                  <Progress
                    value={uploadProgress.fraction != null ? uploadProgress.fraction * 100 : 100}
                    className="h-1.5"
                  />
                </div>
              ) : null}

              <DialogFooter>
                {selectedFile ? (
                  <Button
                    type="button"
                    variant="outline"
                    disabled={uploadImage.isPending}
                    onClick={() => {
                      setSelectedFile(null);
                      setImageName("");
                      if (fileInputRef.current) fileInputRef.current.value = "";
                    }}
                  >
                    <X className="size-4" aria-hidden="true" />
                    {t("computeCatalog.images.clearFile")}
                  </Button>
                ) : null}
                  <Button
                  type="submit"
                  disabled={!selectedFile || !imageName.trim() || !effectivePoolKey || uploadImage.isPending}
                >
                  {uploadImage.isPending ? (
                    <>
                      <Loader2 className="mr-1.5 size-4 animate-spin" aria-hidden="true" />
                      {t("computeCatalog.images.uploading")}
                    </>
                  ) : (
                    t("computeCatalog.images.startUpload")
                  )}
                </Button>
              </DialogFooter>
                </>
              )}
            </form>
          </DialogContent>
        </Dialog>
      ) : null}

      <ImageDetailSheet
        key={selectedImageId ?? "closed"}
        projectId={projectId}
        imageId={selectedImageId}
        onClose={() => setSelectedImageId(null)}
      />
    </div>
  );
}

export function TemplatesSection({ projectId, admin }: { projectId: string; admin: boolean }) {
  const { t, formatAge, formatAbsolute, formatGiB, formatMemory } = useI18n();
  const [templateSearch, setTemplateSearch] = React.useState("");
  const [selectedTemplateId, setSelectedTemplateId] = React.useState<string | null>(null);
  const [templateOpen, setTemplateOpen] = React.useState(false);

  const readyImagesQuery = useImages(projectId, { readyOnly: true, refetchInterval: 10_000 });
  const templatesQuery = useInfiniteTemplates(projectId, { search: templateSearch, refetchInterval: 10_000 });
  const readyImages = readyImagesQuery.data ?? [];
  const templates = React.useMemo(
    () => templatesQuery.data?.pages.flatMap((page) => page.items) ?? [],
    [templatesQuery.data]
  );
  const imageNameById = React.useMemo(
    () => new Map(readyImages.map((img) => [img.id, img.name])),
    [readyImages]
  );

  return (
    <div className="space-y-8">
      <SectionHeader
        eyebrow={t("sections.eyebrows.catalog")}
        title={t("nav.sections.templates")}
        description={t("sections.descriptions.templates")}
        actions={
          admin ? (
            <Button
              onClick={() => setTemplateOpen(true)}
              disabled={readyImages.length === 0}
              className="gap-1.5"
            >
              <Plus className="size-4" aria-hidden="true" />
              {t("computeCatalog.templates.newTemplate")}
            </Button>
          ) : null
        }
      />

      <Card>
        <CardHeader className="flex flex-col gap-3 border-b pb-4 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <CardTitle>{t("computeCatalog.templates.listTitle")}</CardTitle>
            <CardDescription>{t("computeCatalog.templates.listDesc")}</CardDescription>
          </div>
          <div className="relative w-full sm:w-64">
            <Search
              className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground"
              aria-hidden="true"
            />
            <Input
              value={templateSearch}
              onChange={(e) => setTemplateSearch(e.target.value)}
              placeholder={t("computeCatalog.templates.searchPlaceholder")}
              className="pl-8"
            />
          </div>
        </CardHeader>
        <CardContent className="p-0">
          {templatesQuery.isError && <QueryErrorState query={templatesQuery} />}
          {templatesQuery.isError && templatesQuery.data === undefined ? null : templatesQuery.isLoading ? (
            <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" aria-hidden="true" />
              {t("computeCatalog.templates.loading")}
            </div>
          ) : templates.length === 0 ? (
            <EmptyState
              icon={Layers}
              title={
                templateSearch
                  ? t("computeCatalog.templates.emptySearchTitle")
                  : t("computeCatalog.templates.emptyTitle")
              }
              description={t("computeCatalog.templates.emptyDesc")}
              action={
                admin && readyImages.length > 0 && !templateSearch ? (
                  <Button size="sm" onClick={() => setTemplateOpen(true)} className="gap-1.5">
                    <Plus className="size-4" aria-hidden="true" />
                    {t("computeCatalog.templates.newTemplate")}
                  </Button>
                ) : null
              }
            />
          ) : (
            <>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="pl-6">{t("computeCatalog.images.colName")}</TableHead>
                    <TableHead>{t("computeCatalog.templates.colBootImage")}</TableHead>
                    <TableHead>{t("computeCatalog.templates.colCompute")}</TableHead>
                    <TableHead>{t("computeCatalog.templates.colRootDisk")}</TableHead>
                    <TableHead className="pr-6 text-right">{t("computeCatalog.templates.colCreated")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {templates.map((tpl) => (
                    <TableRow key={tpl.id}>
                      <TableCell className="pl-6">
                        <div className="flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => setSelectedTemplateId(tpl.id)}
                            className="cursor-pointer font-medium text-foreground hover:text-primary hover:underline underline-offset-4"
                          >
                            {tpl.name}
                          </button>
                          <CopyButton
                            value={tpl.id}
                            label={t("computeCatalog.templates.copyIdAria", { id: tpl.id })}
                          />
                        </div>
                      </TableCell>
                      <TableCell className="text-muted-foreground">
                        {imageNameById.get(tpl.image_version_id) ?? tpl.image_version_id.slice(0, 8)}
                      </TableCell>
                      <TableCell className="tabular-nums text-muted-foreground">
                        {tpl.vcpus} {t("units.vcpu")} · {formatMemory(tpl.memory_mib)}
                      </TableCell>
                      <TableCell className="tabular-nums text-muted-foreground">
                        {formatGiB(tpl.disk_gib)}
                      </TableCell>
                      <TableCell
                        className="pr-6 text-right text-xs text-muted-foreground"
                        title={formatAbsolute(tpl.created_at_unix_ms)}
                      >
                        {formatAge(tpl.created_at_unix_ms)}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>

              {templatesQuery.hasNextPage ? (
                <div className="flex justify-center border-t py-4">
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => templatesQuery.fetchNextPage()}
                    disabled={templatesQuery.isFetchingNextPage}
                  >
                    {templatesQuery.isFetchingNextPage
                      ? t("computeCatalog.templates.loadingMore")
                      : t("computeCatalog.templates.loadMore")}
                  </Button>
                </div>
              ) : null}
            </>
          )}
        </CardContent>
      </Card>

      {admin ? (
        <CreateTemplateDialog
          projectId={projectId}
          readyImages={readyImages}
          open={templateOpen}
          onOpenChange={setTemplateOpen}
        />
      ) : null}

      <TemplateDetailSheet
        key={selectedTemplateId ?? "closed"}
        projectId={projectId}
        templateId={selectedTemplateId}
        imageNameById={imageNameById}
        onClose={() => setSelectedTemplateId(null)}
      />
    </div>
  );
}

function ImageDetailSheet({
  projectId,
  imageId,
  onClose,
}: {
  projectId: string;
  imageId: string | null;
  onClose: () => void;
}) {
  const { t, formatAbsolute, formatBytes } = useI18n();
  const query = useImage(projectId, imageId ?? "");
  const img = query.data;

  return (
    <Sheet open={Boolean(imageId)} onOpenChange={(open) => !open && onClose()}>
      <SheetContent side="right" className="w-full overflow-y-auto sm:max-w-lg">
        <SheetHeader>
          <div className="flex flex-wrap items-center gap-2">
            <SheetTitle>{img?.name ?? t("computeCatalog.images.detailTitle")}</SheetTitle>
            {img ? <StatusBadge status={img.state} /> : null}
          </div>
          <SheetDescription className="font-mono text-xs">{imageId ?? ""}</SheetDescription>
        </SheetHeader>

        {query.isLoading || !img ? (
          <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" aria-hidden="true" />
            {t("computeCatalog.images.loadingMeta")}
          </div>
        ) : (
          <div className="space-y-5 p-6">
            <ReviewGroup title={t("computeCatalog.images.catalogRecord")}>
              <ReviewRow
                label={t("computeCatalog.images.imageIdLabel")}
                value={
                  <span className="inline-flex items-center gap-1 font-mono text-xs">
                    {img.id}
                    <CopyButton value={img.id} label={t("computeCatalog.images.copyUuidAria")} />
                  </span>
                }
              />
              <ReviewRow label={t("computeCatalog.images.colFormat")} value={img.source_format ?? "—"} />
              <ReviewRow label={t("computeCatalog.images.sourceSizeLabel")} value={formatBytes(img.source_bytes)} />
              <ReviewRow label={t("computeCatalog.images.colStoredSize")} value={formatBytes(img.file_bytes)} />
              <ReviewRow label={t("computeCatalog.images.colVirtualSize")} value={formatBytes(img.virtual_bytes)} />
              <ReviewRow label={t("computeCatalog.images.createdLabel")} value={formatAbsolute(img.created_at_unix_ms)} />
              {img.volume_name ? (
                <ReviewRow
                  label={t("computeCatalog.images.storageLocationLabel")}
                  value={<span className="font-mono text-xs">{img.volume_name}</span>}
                />
              ) : null}
              {img.error_code ? (
                <ReviewRow
                  label={t("computeCatalog.images.errorCodeLabel")}
                  value={<span className="text-destructive">{img.error_code}</span>}
                />
              ) : null}
            </ReviewGroup>

            <ReviewGroup title={t("computeCatalog.images.checksumsTitle")}>
              <ReviewRow
                label={t("computeCatalog.images.sourceSha256Label")}
                value={
                  <span className="inline-flex items-center gap-1 font-mono text-xs">
                    {img.source_sha256.slice(0, 16)}…
                    <CopyButton value={img.source_sha256} label={t("computeCatalog.images.copySourceShaAria")} />
                  </span>
                }
              />
              <ReviewRow
                label={t("computeCatalog.images.validatedSha256Label")}
                value={
                  img.sha256 ? (
                    <span className="inline-flex items-center gap-1 font-mono text-xs">
                      {img.sha256.slice(0, 16)}…
                      <CopyButton value={img.sha256} label={t("computeCatalog.images.copyValidatedShaAria")} />
                    </span>
                  ) : (
                    "—"
                  )
                }
              />
            </ReviewGroup>
          </div>
        )}
      </SheetContent>
    </Sheet>
  );
}

function TemplateDetailSheet({
  projectId,
  templateId,
  imageNameById,
  onClose,
}: {
  projectId: string;
  templateId: string | null;
  imageNameById: Map<string, string>;
  onClose: () => void;
}) {
  const { t, locale, formatAbsolute, formatGiB, formatMemory } = useI18n();
  const query = useTemplate(projectId, templateId ?? "");
  const tpl = query.data;

  return (
    <Sheet open={Boolean(templateId)} onOpenChange={(open) => !open && onClose()}>
      <SheetContent side="right" className="w-full overflow-y-auto sm:max-w-lg">
        <SheetHeader>
          <SheetTitle>{tpl?.name ?? t("computeCatalog.templates.detailTitle")}</SheetTitle>
          <SheetDescription className="font-mono text-xs">{templateId ?? ""}</SheetDescription>
        </SheetHeader>

        {query.isLoading || !tpl ? (
          <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" aria-hidden="true" />
            {t("computeCatalog.templates.loadingMeta")}
          </div>
        ) : (
          <div className="space-y-5 p-6">
            <ReviewGroup title={t("computeCatalog.templates.configGroupTitle")}>
              <ReviewRow
                label={t("computeCatalog.templates.templateIdLabel")}
                value={
                  <span className="inline-flex items-center gap-1 font-mono text-xs">
                    {tpl.id}
                    <CopyButton value={tpl.id} label={t("computeCatalog.templates.copyUuidAria")} />
                  </span>
                }
              />
              <ReviewRow
                label={t("computeCatalog.templates.imageVersionLabel")}
                value={
                  <span className="inline-flex items-center gap-1">
                    <span>{imageNameById.get(tpl.image_version_id) ?? tpl.image_version_id.slice(0, 8)}</span>
                    <CopyButton value={tpl.image_version_id} label={t("computeCatalog.templates.copyImageVersionAria")} />
                  </span>
                }
              />
              <ReviewRow label={t("computeCatalog.templates.vcpusLabel")} value={`${tpl.vcpus} ${t("units.vcpu")}`} />
              <ReviewRow label={t("computeCatalog.templates.memoryLabel")} value={formatMemory(tpl.memory_mib)} />
              <ReviewRow label={t("computeCatalog.templates.colRootDisk")} value={formatGiB(tpl.disk_gib)} />
              <ReviewRow
                label={t("computeCatalog.templates.hardwareDefaultsLabel")}
                value={
                  hardwareOverrideNames(normalizeHardware(tpl.hardware), locale).length === 0
                    ? t("computeCatalog.templates.platformDefaults")
                    : hardwareOverrideNames(normalizeHardware(tpl.hardware), locale).join(", ")
                }
              />
              <ReviewRow label={t("computeCatalog.templates.colCreated")} value={formatAbsolute(tpl.created_at_unix_ms)} />
            </ReviewGroup>
          </div>
        )}
      </SheetContent>
    </Sheet>
  );
}

function CreateTemplateDialog({
  projectId,
  readyImages,
  open,
  onOpenChange,
}: {
  projectId: string;
  readyImages: Array<{ id: string; name: string; virtual_bytes?: number | null }>;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { t, formatBytes, formatGiB, formatMemory } = useI18n();
  const { toast } = useToast();
  const createTemplate = useCreateTemplate(projectId);
  const [name, setName] = React.useState("");
  const [imageId, setImageId] = React.useState(readyImages[0]?.id ?? "");
  const [vcpus, setVcpus] = React.useState(2);
  const [memory, setMemory] = React.useState(2048);
  const [disk, setDisk] = React.useState(20);
  const [firmware, setFirmware] = React.useState<"bios" | "efi">("bios");
  const [cpuMode, setCpuMode] = React.useState<"default" | "host-model" | "host-passthrough">("default");

  const selectedImage = imageId || readyImages[0]?.id || "";
  const imageMeta = readyImages.find((img) => img.id === selectedImage);
  const minVirtualBytes = imageMeta?.virtual_bytes ?? null;
  const gib = 1024 ** 3;
  const diskTooSmall = minVirtualBytes != null && disk * gib < minVirtualBytes;
  const valid =
    name.trim().length > 0 && selectedImage.length > 0 && vcpus >= 1 && memory >= 256 && disk >= 1 && !diskTooSmall;

  const handleImageChange = (nextId: string) => {
    setImageId(nextId);
    const meta = readyImages.find((img) => img.id === nextId);
    if (meta?.virtual_bytes != null) {
      const minGib = Math.min(500, Math.max(4, Math.ceil(meta.virtual_bytes / gib)));
      setDisk((prev) => (prev < minGib ? minGib : prev));
    }
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!valid || createTemplate.isPending) return;
    createTemplate.mutate(
      {
        name: name.trim(),
        image: selectedImage,
        vcpus,
        memory,
        disk,
        hardware: { ...DEFAULT_HARDWARE, firmware, cpu_mode: cpuMode },
      },
      {
        onSuccess: () => {
          toast({
            title: t("computeCatalog.templates.savedTitle"),
            description: t("computeCatalog.templates.savedDesc", { name: name.trim() }),
          });
          setName("");
          onOpenChange(false);
        },
        onError: (error) => {
          toast({
            variant: "destructive",
            title: t("computeCatalog.templates.createErrorTitle"),
            description:
              error instanceof Error ? error.message : t("computeCatalog.templates.createErrorFallback"),
          });
        },
      }
    );
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{t("computeCatalog.templates.dialogTitle")}</DialogTitle>
          <DialogDescription>{t("computeCatalog.templates.dialogDesc")}</DialogDescription>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="space-y-4">
          <Field label={t("computeCatalog.templates.nameLabel")} htmlFor="tpl-name" required>
            <Input
              id="tpl-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={t("computeCatalog.templates.namePlaceholder")}
            />
          </Field>

          <Field label={t("computeCatalog.templates.colBootImage")} htmlFor="tpl-image" required>
            <ResourceSelect
              value={selectedImage}
              onValueChange={handleImageChange}
              id="tpl-image"
              placeholder={t("computeCatalog.templates.chooseImagePlaceholder")}
              title={t("computeCatalog.templates.colBootImage")}
              options={readyImages.map((image) => ({ value: image.id, label: image.name }))}
            />
          </Field>

          <Field label={t("computeCatalog.templates.vcpusLabel")} htmlFor="tpl-vcpus">
            <div className="space-y-2">
              <SliderInput
                id="tpl-vcpus"
                ariaLabel={t("computeCatalog.templates.vcpusLabel")}
                value={vcpus}
                onChange={setVcpus}
                min={1}
                max={32}
                step={1}
                unit={t("units.vcpu")}
              />
              <PresetChips options={[1, 2, 4, 8]} value={vcpus} onChange={setVcpus} />
            </div>
          </Field>

          <Field label={t("computeCatalog.templates.memoryLabel")} htmlFor="tpl-memory">
            <div className="space-y-2">
              <SliderInput
                id="tpl-memory"
                ariaLabel={t("computeCatalog.templates.memoryLabel")}
                value={memory}
                onChange={setMemory}
                min={256}
                max={32768}
                step={256}
                unit={t("units.mib")}
                format={formatMemory}
              />
              <PresetChips
                options={[512, 1024, 2048, 4096, 8192]}
                value={memory}
                onChange={setMemory}
                format={formatMemory}
              />
            </div>
          </Field>

          <Field
            label={t("computeCatalog.templates.colRootDisk")}
            htmlFor="tpl-disk"
            hint={
              minVirtualBytes != null
                ? t("computeCatalog.templates.diskHint", {
                    min: formatGiB(Math.ceil(minVirtualBytes / gib)),
                    size: formatBytes(minVirtualBytes),
                  })
                : undefined
            }
            error={
              diskTooSmall && minVirtualBytes != null
                ? t("computeCatalog.templates.diskTooSmall", { size: formatBytes(minVirtualBytes) })
                : undefined
            }
          >
            <div className="space-y-2">
              <SliderInput
                id="tpl-disk"
                ariaLabel={t("computeCatalog.templates.colRootDisk")}
                value={disk}
                onChange={setDisk}
                min={4}
                max={500}
                step={4}
                unit={t("units.gib")}
                format={formatGiB}
              />
              <PresetChips options={[10, 20, 40, 80, 160]} value={disk} onChange={setDisk} format={formatGiB} />
            </div>
          </Field>

          <div className="grid gap-3 sm:grid-cols-2">
            <Field label={t("computeCatalog.templates.defaultFirmwareLabel")} htmlFor="tpl-firmware">
              <Select value={firmware} onValueChange={(v) => setFirmware(v as "bios" | "efi")}>
                <SelectTrigger id="tpl-firmware">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="bios">{t("computeCatalog.templates.firmwareBios")}</SelectItem>
                  <SelectItem value="efi">{t("computeCatalog.templates.firmwareUefi")}</SelectItem>
                </SelectContent>
              </Select>
            </Field>
            <Field label={t("computeCatalog.templates.defaultCpuModeLabel")} htmlFor="tpl-cpu-mode">
              <Select value={cpuMode} onValueChange={(v) => setCpuMode(v as "default" | "host-model" | "host-passthrough")}>
                <SelectTrigger id="tpl-cpu-mode">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="default">default</SelectItem>
                  <SelectItem value="host-model">host-model</SelectItem>
                  <SelectItem value="host-passthrough">host-passthrough</SelectItem>
                </SelectContent>
              </Select>
            </Field>
          </div>

          <DialogFooter className="pt-2">
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              {t("common.cancel")}
            </Button>
            <Button type="submit" disabled={!valid || createTemplate.isPending}>
              {createTemplate.isPending ? t("common.saving") : t("computeCatalog.templates.saveTemplate")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
