"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { AlertTriangle, Check, ChevronLeft, ChevronRight, CloudUpload, Info, Loader2, Plus, Save, Trash2, X } from "lucide-react";
import type { HardwareProfile } from "@/api/types";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Progress } from "@/components/ui/progress";

import { useToast } from "@/hooks/use-toast";
import type { MessageKey } from "@/lib/i18n";
import { DEFAULT_HARDWARE, hardwareOverrideNames, hardwareSizingError, normalizeHardware } from "@/lib/hardware";
import { evaluateNodeComputeFit, evaluatePlacementPair, placementPairs, relevantUserQuotas, type PlacementPair, type PlacementPairEvaluation } from "@/lib/placement";
import { cn } from "@/lib/utils";
import { useAttachableDisks } from "@/queries/compute";
import { useImages } from "@/queries/images";
import { useCustomizationSpecs } from "@/queries/libraries";
import { useUsage } from "@/queries/projects";
import { MAX_CANDIDATES, useCreateVm, usePlacementCapacity, usePlacementPreflight, type Destination, type VmSpec } from "@/queries/provisioning";
import { useNetworks, usePools } from "@/queries/storage";
import { useCreateTemplate, useTemplates } from "@/queries/templates";
import { useMyQuotas } from "@/queries/user-quotas";
import { Field, PresetChips, ReviewGroup, ReviewRow, SegmentedControl, SliderInput, UnitInput } from "./form-bits";
import { useI18n } from "./i18n-provider";
import type { SectionId } from "./types";
import { VmHardwareStep, type CloudInitDraft } from "./vm-hardware-step";

type BootSourceKind = "blank" | "image" | "template";

const STEPS: { labelKey: MessageKey; descKey: MessageKey }[] = [
  { labelKey: "workloads.vmWizardStepBasics", descKey: "workloads.vmWizardStepBasicsDesc" },
  { labelKey: "workloads.vmWizardStepStorage", descKey: "workloads.vmWizardStepStorageDesc" },
  { labelKey: "workloads.vmWizardStepHardware", descKey: "workloads.vmWizardStepHardwareDesc" },
  { labelKey: "workloads.vmWizardStepReview", descKey: "workloads.vmWizardStepReviewDesc" },
];

const CPU_PRESETS = [1, 2, 4, 8];
const MEMORY_PRESETS = [512, 1024, 2048, 4096, 8192];
const DISK_PRESETS = [8, 20, 40, 80, 160];
const NAME_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const HOSTNAME_RE = /^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$/;
const USERNAME_RE = /^[a-z][a-z0-9_-]{0,31}$/;
const MAX_DATA_DISKS = 16;
const GIB = 1024 ** 3;
const MIB = 1024 ** 2;

function StepIndicator({ current, maxStep, onSelect }: { current: number; maxStep: number; onSelect: (step: number) => void }) {
  const { t } = useI18n();
  return (
    <div className="hidden md:block" aria-label={t("vmOps.createVm.formProgress")}>
      <ol className="flex items-start">
        {STEPS.map((step, index) => {
          const stepNumber = index + 1;
          const isComplete = stepNumber < current;
          const isCurrent = stepNumber === current;
          const isClickable = stepNumber <= maxStep && stepNumber !== current;
          return (
            <li key={step.labelKey} className={cn("flex min-w-0", index < STEPS.length - 1 && "flex-1")}>
              <button
                type="button"
                disabled={!isClickable}
                onClick={() => onSelect(stepNumber)}
                className={cn(
                  "group flex items-center gap-2.5 rounded-lg px-1.5 py-1 text-left transition-colors focus-visible:outline-2 focus-visible:outline-ring",
                  isClickable && "cursor-pointer hover:bg-accent/60"
                )}
                aria-current={isCurrent ? "step" : undefined}
              >
                <span
                  className={cn(
                    "flex size-7 shrink-0 items-center justify-center rounded-full border text-xs font-semibold transition-colors",
                    isComplete
                      ? "border-primary bg-primary text-primary-foreground"
                      : isCurrent
                        ? "border-primary bg-primary/10 text-primary ring-4 ring-primary/15"
                        : "border-border bg-card text-muted-foreground"
                  )}
                >
                  {isComplete ? <Check className="size-3.5" aria-hidden="true" /> : stepNumber}
                </span>
                <span className="hidden lg:block">
                  <span className={cn("block text-[13px] font-medium leading-tight", isCurrent ? "text-foreground" : "text-muted-foreground")}>
                    {t(step.labelKey)}
                  </span>
                  <span className="block text-[11px] leading-tight text-muted-foreground/70">{t(step.descKey)}</span>
                </span>
              </button>
              {index < STEPS.length - 1 ? (
                <span aria-hidden="true" className={cn("mx-2 mt-3.5 h-px flex-1 transition-colors", stepNumber < current ? "bg-primary/50" : "bg-border")} />
              ) : null}
            </li>
          );
        })}
      </ol>
    </div>
  );
}

function MobileStepBar({ current }: { current: number }) {
  const { t } = useI18n();
  return (
    <div className="md:hidden">
      <div className="mb-2 flex items-baseline justify-between">
        <p className="text-sm font-medium">
          {current}. {t(STEPS[current - 1].labelKey)}
        </p>
        <p className="text-xs text-muted-foreground">
          {current} / {STEPS.length}
        </p>
      </div>
      <Progress value={(current / STEPS.length) * 100} className="h-1" aria-label={t("vmOps.createVm.formProgress")} />
    </div>
  );
}

export function CreateVmCard({
  projectId,
  onNavigate,
  onCancel,
}: {
  projectId: string;
  onNavigate: (section: SectionId) => void;
  onCancel?: () => void;
}) {
  const { t, locale, formatBytes, formatGiB, formatMemory } = useI18n();
  const [step, setStep] = React.useState(1);
  const [maxStep, setMaxStep] = React.useState(1);
  const [name, setName] = React.useState("");
  const [bootKind, setBootKind] = React.useState<BootSourceKind>("blank");
  const [sourceId, setSourceId] = React.useState("");
  const [vcpus, setVcpus] = React.useState(2);
  const [memoryMiB, setMemoryMiB] = React.useState(2048);
  const [diskGiB, setDiskGiB] = React.useState(20);
  const [linkedClone, setLinkedClone] = React.useState(false);
  const [dataDisks, setDataDisks] = React.useState<number[]>([]);
  const [attachedDiskIds, setAttachedDiskIds] = React.useState<string[]>([]);
  const [diskSearch, setDiskSearch] = React.useState("");
  const [autoPlacement, setAutoPlacement] = React.useState(false);
  const [selectedPairKey, setSelectedPairKey] = React.useState("");
  const [hardware, setHardware] = React.useState<HardwareProfile>(DEFAULT_HARDWARE);
  const [overrideTemplateHardware, setOverrideTemplateHardware] = React.useState(false);
  const [customizationSpecId, setCustomizationSpecId] = React.useState("");
  const [cloudInit, setCloudInit] = React.useState<CloudInitDraft>({
    enabled: false,
    hostname: "",
    username: "",
    keys: "",
    staticCidr: "",
    gateway4: "",
    nameservers: "",
  });

  const cardRef = React.useRef<HTMLDivElement>(null);
  const pools = usePools();
  const networks = useNetworks();
  const images = useImages(projectId, { readyOnly: true });
  const templates = useTemplates(projectId);
  const customizationSpecs = useCustomizationSpecs(projectId);
  const attachableQuery = useAttachableDisks(projectId, { search: diskSearch });
  const usage = useUsage(projectId);
  const myQuotas = useMyQuotas();
  const capacityQuery = usePlacementCapacity(projectId);
  const createVm = useCreateVm(projectId);
  const createTemplate = useCreateTemplate(projectId);
  const { toast } = useToast();
  const [attachedPoolById, setAttachedPoolById] = React.useState<Record<string, string>>({});

  React.useEffect(() => {
    if (step > 1) {
      cardRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }, [step]);

  const pairs = React.useMemo(
    () => placementPairs(pools.data ?? [], networks.data ?? [], locale),
    [pools.data, networks.data, locale]
  );
  const byNode = groupByNode(pairs);
  const imageList = images.data ?? [];
  const templateList = templates.data ?? [];
  const attachableList = attachableQuery.data ?? [];
  const capacity = capacityQuery.data;
  const poolLabelById = React.useMemo(
    () => new Map((pools.data ?? []).map((p) => [p.id, `${p.node_name} · ${p.name}`])),
    [pools.data]
  );

  const selectedTemplate = React.useMemo(
    () => (bootKind === "template" && sourceId ? templateList.find((t) => t.id === sourceId) : undefined),
    [bootKind, sourceId, templateList]
  );
  const selectedImage = React.useMemo(() => {
    if (bootKind === "image" && sourceId) return imageList.find((i) => i.id === sourceId);
    if (selectedTemplate) return imageList.find((i) => i.id === selectedTemplate.image_version_id);
    return undefined;
  }, [bootKind, sourceId, imageList, selectedTemplate]);

  const handleSourceChange = (kind: BootSourceKind, id: string) => {
    setBootKind(kind);
    setSourceId(id);
    if (kind === "image" && id) {
      const img = imageList.find((i) => i.id === id);
      if (img?.virtual_bytes != null) {
        const minGiB = Math.min(1024, Math.max(1, Math.ceil(img.virtual_bytes / GIB)));
        setDiskGiB((prev) => (prev < minGiB ? minGiB : prev));
      }
    }
    if (kind === "template" && id) {
      const chosen = templateList.find((t) => t.id === id);
      if (chosen) {
        const img = imageList.find((i) => i.id === chosen.image_version_id);
        const minGiB = img?.virtual_bytes != null ? Math.ceil(img.virtual_bytes / GIB) : 1;
        setVcpus(chosen.vcpus);
        setMemoryMiB(chosen.memory_mib);
        setDiskGiB(Math.min(1024, Math.max(chosen.disk_gib, minGiB)));
        setHardware(normalizeHardware(chosen.hardware));
        setOverrideTemplateHardware(false);
      }
    }
  };

  const goToStep = (next: number) => {
    setStep(next);
    setMaxStep((m) => Math.max(m, next));
  };

  const resetForm = () => {
    setName("");
    setBootKind("blank");
    setSourceId("");
    setVcpus(2);
    setMemoryMiB(2048);
    setDiskGiB(20);
    setDataDisks([]);
    setAttachedDiskIds([]);
    setAttachedPoolById({});
    setDiskSearch("");
    setAutoPlacement(false);
    setSelectedPairKey("");
    setHardware(DEFAULT_HARDWARE);
    setOverrideTemplateHardware(false);
    setCustomizationSpecId("");
    setCloudInit({ enabled: false, hostname: "", username: "", keys: "", staticCidr: "", gateway4: "", nameservers: "" });
    setStep(1);
    setMaxStep(1);
  };

  const keyLines = cloudInit.keys
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
  const wantsCloudInit = Boolean(customizationSpecId) || cloudInit.enabled;
  const blankCloudInitBlocked = bootKind === "blank" && wantsCloudInit;
  const cloudInitValid =
    !blankCloudInitBlocked &&
    (Boolean(customizationSpecId) ||
      !cloudInit.enabled ||
      (HOSTNAME_RE.test(cloudInit.hostname) &&
        USERNAME_RE.test(cloudInit.username) &&
        keyLines.length >= 1 &&
        keyLines.length <= 8 &&
        keyLines.every((line) => line.startsWith("ssh-ed25519 "))));

  const sizingError = hardwareSizingError(vcpus, memoryMiB, hardware, locale);
  const totalDiskGiB = diskGiB + dataDisks.reduce((sum, d) => sum + d, 0);
  const totalDiskBytes = totalDiskGiB * GIB + (wantsCloudInit ? MIB : 0);

  const attachedPoolIds = React.useMemo(() => {
    const ids = new Set<string>();
    for (const id of attachedDiskIds) {
      const poolId = attachedPoolById[id] ?? attachableList.find((d) => d.id === id)?.pool_id;
      if (poolId) ids.add(poolId);
    }
    return ids;
  }, [attachedDiskIds, attachedPoolById, attachableList]);
  const attachedPoolConflict = attachedPoolIds.size > 1;
  const requiredPoolId = attachedPoolIds.size === 1 ? [...attachedPoolIds][0] : null;

  const pairEvaluations = React.useMemo(() => {
    const map = new Map<string, PlacementPairEvaluation>();
    if (!capacity) return map;
    for (const pair of pairs) {
      map.set(
        pair.key,
        evaluatePlacementPair(pair, capacity, {
          vcpus,
          memoryMib: memoryMiB,
          diskBytes: totalDiskBytes,
          fromImage: bootKind !== "blank",
          cloudInit: wantsCloudInit,
          requiredPoolId,
          locale,
        })
      );
    }
    return map;
  }, [capacity, pairs, vcpus, memoryMiB, totalDiskBytes, bootKind, wantsCloudInit, requiredPoolId, locale]);

  const fitPairs = React.useMemo(
    () => (capacity ? pairs.filter((pair) => pairEvaluations.get(pair.key)?.fit) : pairs),
    [capacity, pairs, pairEvaluations]
  );
  const chosenPair = pairs.find((p) => p.key === selectedPairKey);
  const chosenPairEval = chosenPair ? pairEvaluations.get(chosenPair.key) : undefined;

  const personalQuotas = relevantUserQuotas(myQuotas.data, projectId);
  const quotaExceeded =
    usage.data != null &&
    (usage.data.used_vms + 1 > usage.data.max_vms ||
      usage.data.used_vcpus + vcpus > usage.data.max_vcpus ||
      usage.data.used_memory_bytes + memoryMiB * MIB > usage.data.max_memory_bytes);
  const userComputeQuotaExceeded = personalQuotas.some(
    (q) =>
      (q.max_vms != null && q.used.vms + 1 > q.max_vms) ||
      (q.max_vcpus != null && q.used.vcpus + vcpus > q.max_vcpus) ||
      (q.max_memory_bytes != null && q.used.memory_bytes + memoryMiB * MIB > q.max_memory_bytes)
  );
  const userDiskQuotaExceeded = personalQuotas.some(
    (q) => q.max_disk_bytes != null && q.used.disk_bytes + totalDiskGiB * GIB > q.max_disk_bytes
  );

  const hostStep1Error = React.useMemo(() => {
    if (!capacity) return null;
    if (capacity.nodes.length === 0) return t("vmOps.createVm.noActiveHosts");

    const eligibleNodes = capacity.nodes.filter(
      (node) =>
        evaluateNodeComputeFit(node, capacity, {
          vcpus: 1,
          memoryMib: 64,
          fromImage: bootKind !== "blank",
          locale,
        }) === null ||
        (node.online &&
          !node.maintenance &&
          node.can_provision &&
          (bootKind === "blank" || node.can_receive_images) &&
          (!capacity.require_kvm || node.kvm) &&
          node.architecture === capacity.supported_architecture)
    );
    if (eligibleNodes.length === 0) {
      return evaluateNodeComputeFit(capacity.nodes[0], capacity, {
        vcpus,
        memoryMib: memoryMiB,
        fromImage: bootKind !== "blank",
        locale,
      });
    }

    const fitting = eligibleNodes.filter(
      (node) => evaluateNodeComputeFit(node, capacity, { vcpus, memoryMib: memoryMiB, fromImage: bootKind !== "blank", locale }) === null
    );
    if (fitting.length > 0) return null;

    const memFitting = eligibleNodes.filter((node) => memoryMiB * MIB <= node.available_memory_bytes);
    if (memFitting.length === 0) {
      const maxMem = Math.max(0, ...eligibleNodes.map((n) => n.available_memory_bytes));
      return t("vmOps.createVm.notEnoughMemory", {
        max: formatBytes(maxMem),
        requested: formatMemory(memoryMiB),
      });
    }

    const maxCpu = Math.max(0, ...memFitting.map((n) => n.available_vcpus));
    return t("vmOps.createVm.notEnoughCpus", { max: maxCpu, requested: vcpus });
  }, [capacity, bootKind, vcpus, memoryMiB, t, locale, formatBytes, formatMemory]);

  const minImageDiskBytes = selectedImage?.virtual_bytes ?? null;
  const imageDiskTooSmall = minImageDiskBytes != null && diskGiB * GIB < minImageDiskBytes;

  const placementStep2Error = React.useMemo(() => {
    if (attachedPoolConflict) return t("vmOps.createVm.retainedPoolConflict");
    if (imageDiskTooSmall && minImageDiskBytes != null) {
      return t("vmOps.createVm.rootDiskSmallerThanImage", {
        diskGiB,
        imageSize: formatBytes(minImageDiskBytes),
      });
    }
    if (userDiskQuotaExceeded) return t("vmOps.createVm.userDiskQuotaExceeded");
    if (!capacity) return null;
    if (autoPlacement) {
      if (pairs.length === 0) return t("vmOps.createVm.noPlacementPairs");
      if (fitPairs.length === 0) {
        const firstReason = pairs.map((p) => pairEvaluations.get(p.key)?.reason).find(Boolean);
        return firstReason
          ? t("vmOps.createVm.noPairSatisfiesReason", { reason: firstReason })
          : t("vmOps.createVm.noPairSatisfies");
      }
      return null;
    }
    if (!chosenPair) return null;
    return chosenPairEval && !chosenPairEval.fit ? chosenPairEval.reason : null;
  }, [
    attachedPoolConflict,
    imageDiskTooSmall,
    minImageDiskBytes,
    diskGiB,
    userDiskQuotaExceeded,
    capacity,
    autoPlacement,
    pairs,
    fitPairs,
    pairEvaluations,
    chosenPair,
    chosenPairEval,
    t,
    formatBytes,
  ]);

  const specPayload: VmSpec = React.useMemo(
    () => ({
      name,
      image_version_id: bootKind === "image" ? sourceId : undefined,
      template_id: bootKind === "template" ? sourceId : undefined,
      linked_clone: bootKind !== "blank" ? linkedClone : false,
      override_template_sizes: true,
      override_template_hardware: bootKind === "template" ? overrideTemplateHardware : false,
      vcpus,
      memory_mib: memoryMiB,
      disk_gib: diskGiB,
      hardware,
      data_disks: dataDisks.map((size_gib) => ({ size_gib })),
      attached_disk_ids: attachedDiskIds,
      customization_spec_id: customizationSpecId || undefined,
      cloud_init:
        !customizationSpecId && cloudInit.enabled
          ? {
              hostname: cloudInit.hostname,
              username: cloudInit.username,
              ssh_authorized_keys: keyLines,
              network: cloudInit.staticCidr.trim()
                ? {
                    dhcp4: false,
                    addresses: [cloudInit.staticCidr.trim()],
                    gateway4: cloudInit.gateway4.trim() || null,
                    nameservers: cloudInit.nameservers
                      .split(",")
                      .map((s) => s.trim())
                      .filter(Boolean),
                  }
                : undefined,
            }
          : undefined,
    }),
    [
      name,
      bootKind,
      sourceId,
      overrideTemplateHardware,
      vcpus,
      memoryMiB,
      diskGiB,
      linkedClone,
      hardware,
      dataDisks,
      attachedDiskIds,
      customizationSpecId,
      cloudInit,
      keyLines,
    ]
  );

  const preflightCandidates = React.useMemo(() => {
    const sourcePairs = autoPlacement ? (fitPairs.length > 0 ? fitPairs : pairs).slice(0, MAX_CANDIDATES) : chosenPair ? [chosenPair] : [];
    return sourcePairs.map((pair) => ({ storage_pool_id: pair.pool, network_id: pair.network }));
  }, [autoPlacement, fitPairs, pairs, chosenPair]);

  const step1Valid =
    NAME_RE.test(name) &&
    (bootKind === "blank" || sourceId !== "") &&
    vcpus >= 1 &&
    memoryMiB >= 64 &&
    sizingError === null &&
    !quotaExceeded &&
    !userComputeQuotaExceeded &&
    !hostStep1Error;
  const step2Valid =
    diskGiB >= 1 &&
    dataDisks.length + attachedDiskIds.length <= MAX_DATA_DISKS &&
    dataDisks.every((d) => d >= 1 && d <= 1024) &&
    (autoPlacement ? pairs.length > 0 : selectedPairKey !== "") &&
    !placementStep2Error;
  const step3Valid = cloudInitValid && sizingError === null && !placementStep2Error;

  const preflightQuery = usePlacementPreflight(
    projectId,
    { ...specPayload, candidates: preflightCandidates },
    { enabled: step === 4 && NAME_RE.test(name) && step1Valid && step2Valid && step3Valid }
  );
  const preflightBlocked = preflightQuery.data != null && !preflightQuery.data.ok;
  const canContinue = step === 1 ? step1Valid : step === 2 ? step2Valid : step === 3 ? step3Valid : true;

  const submitCreate = () => {
    const autoCandidates = fitPairs.length > 0 ? fitPairs : pairs;
    const destination: Destination = autoPlacement
      ? { automatic: true, candidates: autoCandidates }
      : { automatic: false, pair: chosenPair };

    createVm.mutate(
      { spec: specPayload, destination },
      {
        onSuccess: () => {
          toast({
            title: t("vmOps.createVm.taskCreatedTitle"),
            description: t("vmOps.createVm.taskCreatedDesc", { name }),
          });
          resetForm();
          onNavigate("tasks");
        },
        onError: (error) => {
          toast({ title: t("vmOps.createVm.createFailedTitle"), description: error.message, variant: "destructive" });
        },
      }
    );
  };

  const submitTemplate = () => {
    if (bootKind !== "image" || !sourceId || imageDiskTooSmall || sizingError) return;
    const tplName = `${name.trim() || "vm"}-template`.slice(0, 128);
    createTemplate.mutate(
      { name: tplName, image: sourceId, vcpus, memory: memoryMiB, disk: diskGiB, hardware },
      {
        onSuccess: () => {
          toast({
            title: t("vmOps.createVm.templateSavedTitle"),
            description: t("vmOps.createVm.templateSavedDesc", { name: tplName }),
          });
        },
        onError: (error) => {
          toast({ title: t("vmOps.createVm.templateFailedTitle"), description: error.message, variant: "destructive" });
        },
      }
    );
  };

  const overrides = hardwareOverrideNames(hardware, locale);

  return (
    <Card ref={cardRef} className="scroll-mt-20">
      <CardHeader className="border-b pb-5">
        <div className="flex items-start justify-between gap-4">
          <div className="space-y-1">
            <CardTitle className="flex items-center gap-2 text-base">
              <CloudUpload className="size-4 text-primary" aria-hidden="true" />
              {t("workloads.vmWizardTitle")}
            </CardTitle>
            <CardDescription>{t("vmOps.createVm.wizardSubtitle")}</CardDescription>
          </div>
          {onCancel ? (
            <Button type="button" variant="ghost" size="icon" onClick={onCancel} aria-label={t("vmOps.createVm.closeWizard")}>
              <X className="size-4" aria-hidden="true" />
            </Button>
          ) : null}
        </div>
        <div className="mt-4">
          <StepIndicator current={step} maxStep={maxStep} onSelect={goToStep} />
          <MobileStepBar current={step} />
        </div>
      </CardHeader>

      <CardContent className="p-6">
        {step === 1 ? (
          <div className="max-w-2xl space-y-5">
            <Field
              label={t("vmOps.createVm.vmNameLabel")}
              htmlFor="vm-name"
              required
              hint={t("vmOps.createVm.vmNameHint")}
              error={name.length > 0 && !NAME_RE.test(name) ? t("vmOps.createVm.vmNameError") : undefined}
            >
              <Input
                id="vm-name"
                value={name}
                maxLength={64}
                aria-invalid={name.length > 0 && !NAME_RE.test(name) ? true : undefined}
                onChange={(e) => setName(e.target.value)}
                placeholder={t("vmOps.createVm.vmNamePlaceholder")}
              />
            </Field>

            <Field label={t("vmOps.createVm.bootSourceLabel")}>
              <SegmentedControl
                options={[
                  { value: "blank", label: t("vmOps.createVm.bootBlank") },
                  { value: "image", label: t("vmOps.createVm.bootImage") },
                  { value: "template", label: t("vmOps.createVm.bootTemplate") },
                ]}
                value={bootKind}
                onChange={(next) => handleSourceChange(next, "")}
                ariaLabel={t("vmOps.createVm.bootSourceLabel")}
              />
            </Field>

            {bootKind === "image" ? (
              <Field
                label={t("vmOps.createVm.readyImageLabel")}
                hint={imageList.length === 0 ? t("vmOps.createVm.noImagesHint") : undefined}
              >
                <ResourceSelect
                  value={sourceId}
                  onValueChange={(id) => handleSourceChange("image", id)}
                  disabled={imageList.length === 0}
                  className="w-full"
                  placeholder={t("vmOps.createVm.chooseImagePlaceholder")}
                  title={t("vmOps.createVm.readyImageLabel")}
                  options={imageList.map((image) => ({
                    value: image.id,
                    label: `${image.name} · ${image.source_format ?? t("vmOps.createVm.diskFormatFallback")} · ${formatBytes(image.virtual_bytes)}`,
                    filters: { [t("storageNetwork.dc.colType")]: image.source_format ?? t("common.unknown") },
                  }))}
                />
              </Field>
            ) : null}

            {bootKind === "template" ? (
              <Field
                label={t("vmOps.createVm.templateLabel")}
                hint={templateList.length === 0 ? t("vmOps.createVm.noTemplatesHint") : undefined}
              >
                <ResourceSelect
                  value={sourceId}
                  onValueChange={(id) => handleSourceChange("template", id)}
                  disabled={templateList.length === 0}
                  className="w-full"
                  placeholder={t("vmOps.createVm.chooseTemplatePlaceholder")}
                  title={t("vmOps.createVm.templateLabel")}
                  options={templateList.map((tpl) => ({
                    value: tpl.id,
                    label: `${tpl.name} · ${tpl.vcpus} ${t("units.vcpu")} · ${formatMemory(tpl.memory_mib)} · ${tpl.disk_gib} ${t("units.gib")}`,
                  }))}
                />
              </Field>
            ) : null}

            <div className="grid gap-6 sm:grid-cols-2">
              <div className="space-y-3">
                <Field label={t("vmOps.createVm.vcpusLabel")} htmlFor="vm-vcpus" required>
                  <SliderInput
                    id="vm-vcpus"
                    value={vcpus}
                    onChange={setVcpus}
                    min={1}
                    max={64}
                    unit={t("units.vcpu")}
                    ariaLabel={t("vmOps.createVm.vcpusLabel")}
                  />
                </Field>
                <PresetChips options={CPU_PRESETS} value={vcpus} onChange={setVcpus} format={(v) => `${v} ${t("units.vcpu")}`} />
              </div>

              <div className="space-y-3">
                <Field label={t("vmOps.createVm.memoryLabel", { memory: formatMemory(memoryMiB) })} htmlFor="vm-memory" required>
                  <SliderInput
                    id="vm-memory"
                    value={memoryMiB}
                    onChange={setMemoryMiB}
                    min={64}
                    max={65536}
                    step={64}
                    unit={t("units.mib")}
                    scale="log"
                    ariaLabel={t("vmOps.createVm.memoryAria")}
                    format={(v) => formatMemory(v)}
                  />
                </Field>
                <PresetChips options={MEMORY_PRESETS} value={memoryMiB} onChange={setMemoryMiB} format={(v) => formatMemory(v)} />
              </div>
            </div>

            {usage.data ? (
              <div className="flex flex-wrap items-center gap-2 rounded-lg border bg-muted/30 px-3 py-2 text-xs text-muted-foreground">
                <span>{t("vmOps.createVm.remainingProjectQuota")}</span>
                <Badge variant="secondary">
                  {t("vmOps.createVm.vmsCount", { count: Math.max(0, usage.data.max_vms - usage.data.used_vms) })}
                </Badge>
                <Badge variant="secondary">
                  {t("vmOps.createVm.vcpusCount", { count: Math.max(0, usage.data.max_vcpus - usage.data.used_vcpus) })}
                </Badge>
                <Badge variant="secondary">
                  {t("vmOps.createVm.ramAmount", {
                    amount: formatBytes(Math.max(0, usage.data.max_memory_bytes - usage.data.used_memory_bytes)),
                  })}
                </Badge>
              </div>
            ) : null}

            {capacity ? (
              <div className="flex flex-wrap items-center gap-2 rounded-lg border bg-muted/20 px-3 py-2 text-xs text-muted-foreground">
                <span>{t("vmOps.createVm.hostHeadroom")}</span>
                {capacity.nodes.map((node) => (
                  <Badge key={node.id} variant={node.online && !node.maintenance ? "outline" : "secondary"}>
                    {node.name}: {node.available_vcpus} / {node.logical_cpus} {t("units.vcpu")} ·{" "}
                    {t("vmOps.createVm.ramAmount", { amount: formatBytes(node.available_memory_bytes) })}
                    {!node.online
                      ? t("vmOps.createVm.nodeOfflineSuffix")
                      : node.maintenance
                        ? t("vmOps.createVm.nodeMaintenanceSuffix")
                        : ""}
                  </Badge>
                ))}
              </div>
            ) : null}

            {hostStep1Error || quotaExceeded || userComputeQuotaExceeded || sizingError ? (
              <Alert variant="destructive">
                <AlertTriangle className="size-4" aria-hidden="true" />
                <AlertTitle className="text-xs font-semibold">{t("vmOps.createVm.cannotContinueSizing")}</AlertTitle>
                <AlertDescription className="space-y-1 text-xs">
                  {hostStep1Error ? <p>{hostStep1Error}</p> : null}
                  {quotaExceeded ? <p>{t("vmOps.createVm.projectQuotaExceeded")}</p> : null}
                  {userComputeQuotaExceeded ? <p>{t("vmOps.createVm.userQuotaExceeded")}</p> : null}
                  {sizingError ? <p>{sizingError}</p> : null}
                </AlertDescription>
              </Alert>
            ) : null}
          </div>
        ) : null}

        {step === 2 ? (
          <div className="max-w-2xl space-y-6">
            <div className="space-y-2.5">
              <Field
                label={t("vmOps.createVm.rootDiskLabel")}
                htmlFor="vm-disk"
                hint={
                  minImageDiskBytes != null
                    ? t("vmOps.createVm.rootDiskMinHint", {
                        gib: Math.ceil(minImageDiskBytes / GIB),
                        bytes: formatBytes(minImageDiskBytes),
                      })
                    : t("vmOps.createVm.rootDiskHint")
                }
                error={
                  imageDiskTooSmall && minImageDiskBytes != null
                    ? t("vmOps.createVm.rootDiskTooSmallError", { bytes: formatBytes(minImageDiskBytes) })
                    : undefined
                }
              >
                <SliderInput
                  id="vm-disk"
                  value={diskGiB}
                  onChange={setDiskGiB}
                  min={1}
                  max={1024}
                  unit={t("units.gib")}
                  ariaLabel={t("vmOps.createVm.rootDiskLabel")}
                  format={(v) => formatGiB(v)}
                />
              </Field>
              <PresetChips options={DISK_PRESETS} value={diskGiB} onChange={setDiskGiB} format={(v) => `${v} ${t("units.gib")}`} />
              {bootKind !== "blank" &&
              (bootKind === "template" ||
                (selectedImage?.source_format === "qcow2" && selectedImage?.storage_kind === "libvirt_pool")) ? (
                <div className="space-y-1 rounded-lg border bg-muted/20 px-3 py-2.5">
                  <label className="flex cursor-pointer items-center gap-2 text-xs font-medium">
                    <Checkbox
                      id="vm-linked-clone"
                      checked={linkedClone}
                      onCheckedChange={(checked) => setLinkedClone(Boolean(checked))}
                    />
                    <span>{t("vmOps.createVm.linkedCloneLabel")}</span>
                  </label>
                  <p className="pl-6 text-[11px] text-muted-foreground">{t("vmOps.createVm.linkedCloneHint")}</p>
                </div>
              ) : null}
            </div>

            <div className="space-y-3 rounded-xl border bg-muted/20 p-4">
              <div className="flex items-center justify-between gap-3">
                <div>
                  <p className="text-sm font-medium">{t("vmOps.createVm.extraDisksTitle")}</p>
                  <p className="text-xs text-muted-foreground">
                    {t("vmOps.createVm.extraDisksDesc", { max: MAX_DATA_DISKS })}
                  </p>
                </div>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={dataDisks.length + attachedDiskIds.length >= MAX_DATA_DISKS}
                  onClick={() => setDataDisks([...dataDisks, 10])}
                >
                  <Plus className="size-3.5" aria-hidden="true" />
                  {t("vmOps.createVm.addDisk")}
                </Button>
              </div>
              {dataDisks.length > 0 ? (
                <div className="grid gap-2 sm:grid-cols-2">
                  {dataDisks.map((size, index) => (
                    <div key={index} className="flex items-center gap-2 rounded-lg border bg-card px-3 py-2">
                      <span className="shrink-0 text-xs font-medium text-muted-foreground">
                        {t("vmOps.createVm.diskNumber", { index: index + 1 })}
                      </span>
                      <UnitInput
                        type="number"
                        min={1}
                        max={1024}
                        unit={t("units.gib")}
                        value={size}
                        aria-label={t("vmOps.createVm.diskSizeAria", { index: index + 1 })}
                        onChange={(e) => setDataDisks(dataDisks.with(index, Math.max(1, Number(e.target.value) || 1)))}
                        className="w-28"
                        inputClassName="h-8 pr-10"
                      />
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        className="ml-auto size-7"
                        aria-label={t("vmOps.createVm.removeDiskAria", { index: index + 1 })}
                        onClick={() => setDataDisks(dataDisks.toSpliced(index, 1))}
                      >
                        <Trash2 className="size-3.5 text-muted-foreground" aria-hidden="true" />
                      </Button>
                    </div>
                  ))}
                </div>
              ) : null}
            </div>

            <div className="space-y-3 rounded-xl border bg-muted/20 p-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <p className="text-sm font-medium">{t("vmOps.createVm.attachRetainedTitle")}</p>
                  <p className="text-xs text-muted-foreground">{t("vmOps.createVm.attachRetainedDesc")}</p>
                </div>
                <Badge variant="outline" className="rounded-full">
                  {t("vmOps.createVm.attachedCount", { count: attachedDiskIds.length })}
                </Badge>
              </div>
              <Input
                value={diskSearch}
                onChange={(e) => setDiskSearch(e.target.value)}
                placeholder={t("vmOps.createVm.filterRetainedPlaceholder")}
                className="h-8 text-xs"
              />
              {attachableList.length === 0 ? (
                <p className="text-xs text-muted-foreground">{t("vmOps.createVm.noRetainedDisks")}</p>
              ) : (
                <div className="max-h-48 space-y-2 overflow-y-auto pr-1">
                  {attachableList.map((disk) => {
                    const checked = attachedDiskIds.includes(disk.id);
                    const disabled = !checked && dataDisks.length + attachedDiskIds.length >= MAX_DATA_DISKS;
                    return (
                      <label
                        key={disk.id}
                        className={cn(
                          "flex cursor-pointer items-center justify-between gap-3 rounded-lg border bg-card px-3 py-2 text-xs",
                          disabled && "cursor-not-allowed opacity-60"
                        )}
                      >
                        <div className="flex min-w-0 items-center gap-2.5">
                          <Checkbox
                            checked={checked}
                            disabled={disabled}
                            onCheckedChange={(val) => {
                              if (val === true) {
                                setAttachedDiskIds([...attachedDiskIds, disk.id]);
                                setAttachedPoolById((prev) => ({ ...prev, [disk.id]: disk.pool_id }));
                              } else {
                                setAttachedDiskIds(attachedDiskIds.filter((id) => id !== disk.id));
                              }
                            }}
                          />
                          <div className="min-w-0">
                            <p className="truncate font-mono font-medium text-foreground">{disk.volume_name}</p>
                            <p className="truncate text-[11px] text-muted-foreground">
                              {t("vmOps.createVm.fromVm", { name: disk.vm_name })} ·{" "}
                              {poolLabelById.get(disk.pool_id) ?? disk.pool_id.slice(0, 8)} · {disk.role}
                            </p>
                          </div>
                        </div>
                        <span className="shrink-0 font-medium tabular-nums text-foreground">
                          {formatBytes(disk.capacity_bytes)}
                        </span>
                      </label>
                    );
                  })}
                </div>
              )}
            </div>

            <div className="space-y-4 rounded-xl border p-4">
              <div className="flex items-start gap-2.5">
                <Checkbox
                  id="auto-placement"
                  checked={autoPlacement}
                  onCheckedChange={(checked) => setAutoPlacement(checked === true)}
                  className="mt-0.5"
                />
                <div>
                  <Label htmlFor="auto-placement" className="cursor-pointer text-sm font-medium">
                    {t("vmOps.createVm.autoPlacementLabel")}
                  </Label>
                  <p className="text-xs text-muted-foreground">
                    {capacity
                      ? t(
                          byNode.size === 1
                            ? "vmOps.createVm.autoPlacementDescCapOne"
                            : "vmOps.createVm.autoPlacementDescCapMany",
                          {
                            candidates: Math.min(fitPairs.length, MAX_CANDIDATES),
                            nodes: byNode.size,
                            fit: fitPairs.length,
                            total: pairs.length,
                          }
                        )
                      : t(
                          byNode.size === 1
                            ? "vmOps.createVm.autoPlacementDescOne"
                            : "vmOps.createVm.autoPlacementDescMany",
                          {
                            candidates: Math.min(fitPairs.length, MAX_CANDIDATES),
                            nodes: byNode.size,
                          }
                        )}
                  </p>
                </div>
              </div>

              {!autoPlacement ? (
                <Field
                  label={t("vmOps.createVm.placementPairLabel")}
                  error={
                    pools.isError
                      ? t("vmOps.createVm.poolsLoadError", { error: pools.error.message })
                      : networks.isError
                        ? t("vmOps.createVm.networksLoadError", { error: networks.error.message })
                        : undefined
                  }
                  hint={
                    !pools.isError && !networks.isError && pairs.length === 0
                      ? pools.isPending || networks.isPending
                        ? t("vmOps.createVm.loadingPoolsNetworks")
                        : t("vmOps.createVm.noPairsYet")
                      : undefined
                  }
                >
                  <ResourceSelect
                    value={selectedPairKey}
                    onValueChange={setSelectedPairKey}
                    disabled={pairs.length === 0}
                    className="w-full"
                    placeholder={t("vmOps.createVm.choosePairPlaceholder")}
                    title={t("vmOps.createVm.placementPairLabel")}
                    options={[...byNode.entries()].flatMap(([nodeName, nodePairs]) => nodePairs.map((pair) => {
                      const ev = pairEvaluations.get(pair.key);
                      const freePool = ev?.pool ? ev.pool.free_bytes : pair.availableBytes;
                      const suffix = ev && !ev.fit && ev.reason
                        ? t("vmOps.createVm.pairUnavailable", { reason: ev.reason })
                        : ev?.node
                          ? t("vmOps.createVm.pairFreeHeadroom", {
                            vcpus: ev.node.available_vcpus,
                            memory: formatBytes(ev.node.available_memory_bytes),
                          })
                          : "";
                      return ({
                        value: pair.key,
                        label: `${t("vmOps.createVm.pairLabel", {
                          pool: pair.poolName,
                          free: formatBytes(freePool),
                          network: pair.networkName,
                        })}${suffix}`,
                        disabled: ev ? !ev.fit : false,
                        filters: { [t("workloads.colNode")]: nodeName },
                      });
                    }))}
                  />
                </Field>
              ) : null}

              {placementStep2Error ? (
                <Alert variant="destructive">
                  <AlertTriangle className="size-4" aria-hidden="true" />
                  <AlertTitle className="text-xs font-semibold">{t("vmOps.createVm.placementBlockedTitle")}</AlertTitle>
                  <AlertDescription className="text-xs">{placementStep2Error}</AlertDescription>
                </Alert>
              ) : null}
            </div>
          </div>
        ) : null}

        {step === 3 ? (
          <div className="space-y-4">
            <VmHardwareStep
              hardware={hardware}
              onHardwareChange={(next) => {
                setHardware(next);
                setOverrideTemplateHardware(true);
              }}
              cloudInit={cloudInit}
              onCloudInitChange={setCloudInit}
              customizationSpecs={customizationSpecs.data ?? []}
              customizationSpecId={customizationSpecId}
              onCustomizationSpecIdChange={setCustomizationSpecId}
              vmName={name}
              blankDisk={bootKind === "blank"}
              vcpus={vcpus}
              memoryMiB={memoryMiB}
            />
            {placementStep2Error ? (
              <Alert variant="destructive">
                <AlertTriangle className="size-4" aria-hidden="true" />
                <AlertTitle className="text-xs font-semibold">{t("vmOps.createVm.placementHardwareBlockedTitle")}</AlertTitle>
                <AlertDescription className="text-xs">{placementStep2Error}</AlertDescription>
              </Alert>
            ) : null}
          </div>
        ) : null}

        {step === 4 ? (
          <div className="space-y-5">
            <div>
              <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-primary">
                {t("vmOps.createVm.reviewEyebrow")}
              </p>
              <h3 className="mt-1 text-lg font-semibold tracking-tight">{t("vmOps.createVm.reviewTitle")}</h3>
              <p className="mt-1 text-sm leading-relaxed text-muted-foreground">{t("vmOps.createVm.reviewSubtitle")}</p>
            </div>

            <div className="grid gap-4 lg:grid-cols-2">
              <ReviewGroup title={t("vmOps.createVm.reviewIdentityCompute")}>
                <ReviewRow label={t("vmOps.createVm.vmNameLabel")} value={name} highlight />
                <ReviewRow
                  label={t("vmOps.createVm.bootSourceLabel")}
                  value={
                    bootKind === "blank"
                      ? t("vmOps.createVm.bootBlank")
                      : bootKind === "image"
                        ? imageList.find((i) => i.id === sourceId)?.name ?? t("vmOps.createVm.imageFallback")
                        : templateList.find((tpl) => tpl.id === sourceId)?.name ?? t("vmOps.createVm.bootTemplate")
                  }
                />
                <ReviewRow
                  label={t("vmOps.createVm.reviewCpuMemory")}
                  value={`${vcpus} ${t("units.vcpu")} · ${formatMemory(memoryMiB)}`}
                  highlight={vcpus !== 2 || memoryMiB !== 2048}
                />
                <ReviewRow
                  label={t("vmOps.createVm.reviewCloudInit")}
                  value={
                    customizationSpecId
                      ? t("vmOps.createVm.cloudInitSpec", {
                          name:
                            (customizationSpecs.data ?? []).find((s) => s.id === customizationSpecId)?.name ??
                            customizationSpecId.slice(0, 8),
                        })
                      : cloudInit.enabled
                        ? `${cloudInit.hostname} (${cloudInit.username})`
                        : t("common.disabled")
                  }
                  highlight={Boolean(customizationSpecId) || cloudInit.enabled}
                />
              </ReviewGroup>

              <ReviewGroup title={t("vmOps.createVm.reviewStoragePlacement")}>
                <ReviewRow label={t("vmOps.createVm.reviewRootDisk")} value={formatGiB(diskGiB)} highlight={diskGiB !== 20} />
                <ReviewRow
                  label={t("vmOps.createVm.reviewDataDisks")}
                  value={
                    dataDisks.length === 0
                      ? t("common.none")
                      : t("vmOps.createVm.reviewDataDisksValue", {
                          count: dataDisks.length,
                          sizes: dataDisks.join(" + "),
                        })
                  }
                  highlight={dataDisks.length > 0}
                />
                <ReviewRow
                  label={t("vmOps.createVm.reviewRetained")}
                  value={
                    attachedDiskIds.length === 0
                      ? t("common.none")
                      : t("vmOps.createVm.reviewRetainedCount", { count: attachedDiskIds.length })
                  }
                  highlight={attachedDiskIds.length > 0}
                />
                <ReviewRow
                  label={t("vmOps.createVm.reviewPlacement")}
                  value={
                    autoPlacement
                      ? t("vmOps.createVm.automaticScheduler")
                      : chosenPair
                        ? `${chosenPair.nodeName} · ${chosenPair.poolName} / ${chosenPair.networkName}`
                        : "—"
                  }
                  highlight
                />
                <ReviewRow
                  label={t("vmOps.createVm.reviewHardwareOverrides")}
                  value={overrides.length === 0 ? t("vmOps.createVm.allDefaults") : overrides.join(", ")}
                  highlight={overrides.length > 0}
                />
              </ReviewGroup>
            </div>

            {preflightQuery.isFetching ? (
              <div className="flex items-center gap-2 rounded-lg border bg-muted/20 px-3 py-2 text-xs text-muted-foreground">
                <Loader2 className="size-3.5 animate-spin" aria-hidden="true" />
                {t("workloads.preflightChecking")}
              </div>
            ) : preflightBlocked && preflightQuery.data ? (
              <Alert variant="destructive">
                <AlertTriangle className="size-4" aria-hidden="true" />
                <AlertTitle className="text-xs font-semibold">{t("workloads.preflightBlocked")}</AlertTitle>
                <AlertDescription className="space-y-1 text-xs">
                  {preflightQuery.data.global_errors.map((err) => (
                    <p key={err}>{err}</p>
                  ))}
                  {preflightQuery.data.candidates
                    .filter((c) => !c.fit && c.reason)
                    .map((c) => (
                      <p key={`${c.storage_pool_id}:${c.network_id}`}>
                        {c.node_name}: {c.reason}
                      </p>
                    ))}
                </AlertDescription>
              </Alert>
            ) : null}

            <div className="flex items-start gap-3 rounded-xl border border-primary/25 bg-primary/[0.04] p-4">
              <Info className="mt-0.5 size-4 shrink-0 text-primary" aria-hidden="true" />
              <p className="text-sm leading-relaxed text-foreground">
                {t("vmOps.createVm.reviewFooterPrefix")}
                <button type="button" className="font-medium text-primary underline-offset-4 hover:underline" onClick={() => onNavigate("tasks")}>
                  {t("nav.sections.tasks")}
                </button>
                {t("vmOps.createVm.reviewFooterSuffix")}
              </p>
            </div>
          </div>
        ) : null}
      </CardContent>

      <CardFooter className="flex-col gap-3 border-t bg-muted/20 px-6 py-4 sm:flex-row sm:items-center sm:justify-between">
        <p className="text-xs text-muted-foreground">
          {step} / {STEPS.length} · {t(STEPS[step - 1].descKey)}
        </p>
        <div className="flex w-full items-center gap-2 sm:w-auto">
          {step > 1 ? (
            <Button type="button" variant="outline" onClick={() => setStep(step - 1)} className="flex-1 sm:flex-none">
              <ChevronLeft className="size-4" aria-hidden="true" />
              {t("common.back")}
            </Button>
          ) : null}
          {step < STEPS.length ? (
            <Button type="button" onClick={() => goToStep(step + 1)} disabled={!canContinue} className="flex-1 sm:flex-none">
              {t("workloads.continue")}
              <ChevronRight className="size-4" aria-hidden="true" />
            </Button>
          ) : (
            <>
              {bootKind === "image" && sourceId ? (
                <Button type="button" variant="outline" onClick={submitTemplate} disabled={createTemplate.isPending || createVm.isPending || imageDiskTooSmall || Boolean(sizingError)} className="flex-1 sm:flex-none">
                  {createTemplate.isPending ? <Loader2 className="size-4 animate-spin" aria-hidden="true" /> : <Save className="size-4" aria-hidden="true" />}
                  {t("nav.sections.templates")}
                </Button>
              ) : null}
              <Button type="button" onClick={submitCreate} disabled={createVm.isPending || preflightQuery.isFetching || preflightBlocked || !step1Valid || !step2Valid || !step3Valid} className="flex-1 sm:flex-none">
                {createVm.isPending ? <Loader2 className="size-4 animate-spin" aria-hidden="true" /> : <CloudUpload className="size-4" aria-hidden="true" />}
                {createVm.isPending ? t("workloads.launchingVm") : t("workloads.launchVm")}
              </Button>
            </>
          )}
        </div>
      </CardFooter>
    </Card>
  );
}

function groupByNode(pairs: PlacementPair[]): Map<string, PlacementPair[]> {
  const groups = new Map<string, PlacementPair[]>();
  for (const pair of pairs) {
    const bucket = groups.get(pair.nodeName);
    if (bucket) bucket.push(pair);
    else groups.set(pair.nodeName, [pair]);
  }
  return groups;
}
