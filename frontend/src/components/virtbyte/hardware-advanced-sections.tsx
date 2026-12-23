"use client";

import * as React from "react";
import { ChevronDown, ChevronRight, Plus, Trash2 } from "lucide-react";
import type { CpuFeatureSpec, ExtraNicProfile, HardwareProfile } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { HARDWARE_CHOICES, normalizeHardware } from "@/lib/hardware";
import { Field, SegmentedControl, SwitchRow, UnitInput } from "./form-bits";
import { useI18n } from "./i18n-provider";

const MAX_EXTRA_NICS = 7;

function AccordionPanel({
  title,
  summary,
  children,
}: {
  title: string;
  summary?: string;
  children: React.ReactNode;
}) {
  const [open, setOpen] = React.useState(false);

  return (
    <div className="rounded-xl border bg-card">
      <button
        type="button"
        onClick={() => setOpen((was) => !was)}
        className="flex w-full cursor-pointer items-center justify-between gap-3 px-4 py-3 text-left transition-colors hover:bg-muted/30"
        aria-expanded={open}
      >
        <div className="flex items-center gap-2">
          {open ? (
            <ChevronDown className="size-4 text-muted-foreground" aria-hidden="true" />
          ) : (
            <ChevronRight className="size-4 text-muted-foreground" aria-hidden="true" />
          )}
          <span className="text-sm font-medium text-foreground">{title}</span>
        </div>
        {summary ? (
          <Badge variant="outline" className="text-[11px]">
            {summary}
          </Badge>
        ) : null}
      </button>
      {open ? <div className="space-y-4 border-t px-4 py-4">{children}</div> : null}
    </div>
  );
}

function optionalInt(raw: string): number | null {
  if (!raw.trim()) return null;
  const parsed = Number(raw);
  return Number.isFinite(parsed) ? Math.trunc(parsed) : null;
}

export function HardwareAdvancedSections({
  hardware,
  onHardwareChange,
  vcpus,
  memoryMib,
}: {
  hardware: HardwareProfile;
  onHardwareChange: (next: HardwareProfile) => void;
  vcpus: number;
  memoryMib: number;
}) {
  const { t } = useI18n();
  const hw = normalizeHardware(hardware);

  const sizingError = (() => {
    if (hw.cpu_mode === "custom" && !hw.cpu_model_name?.trim()) {
      return t("opsSecurity.hardware.errCustomCpuModel");
    }
    const hasAnyTopo = hw.cpu_sockets != null || hw.cpu_cores != null || hw.cpu_threads != null;
    if (hasAnyTopo) {
      if (hw.cpu_sockets == null || hw.cpu_cores == null || hw.cpu_threads == null) {
        return t("opsSecurity.hardware.errTopoIncomplete");
      }
      const product = hw.cpu_sockets * hw.cpu_cores * hw.cpu_threads;
      if (product !== vcpus) {
        return t("opsSecurity.hardware.errTopoMismatch", {
          sockets: hw.cpu_sockets,
          cores: hw.cpu_cores,
          threads: hw.cpu_threads,
          product,
          vcpus,
        });
      }
    }
    if (hw.numa_nodes != null) {
      if (vcpus < hw.numa_nodes) {
        return t("opsSecurity.hardware.errNumaVcpus", { vcpus, numa: hw.numa_nodes });
      }
      if (memoryMib < hw.numa_nodes) {
        return t("opsSecurity.hardware.errNumaMemory", { memoryMib, numa: hw.numa_nodes });
      }
    }
    if (hw.nic_queues != null && hw.nic_model !== "virtio") {
      return t("opsSecurity.hardware.errNicQueues");
    }
    if (hw.rng_rate_bytes != null && !hw.rng) {
      return t("opsSecurity.hardware.errRngRate");
    }
    return null;
  })();
  const [featureName, setFeatureName] = React.useState("");
  const [featurePolicy, setFeaturePolicy] = React.useState<CpuFeatureSpec["policy"]>("require");

  const extraNics = hw.extra_nics ?? [];
  const cpuFeatures = hw.cpu_features ?? [];
  const bootOrder = hw.boot_order ?? [];
  const inputs = hw.input_devices ?? [];

  const toggleInput = (kind: (typeof HARDWARE_CHOICES.input_devices)[number], enabled: boolean) => {
    const next = enabled ? [...inputs, kind] : inputs.filter((item) => item !== kind);
    onHardwareChange({ ...hw, input_devices: next });
  };

  const toggleBoot = (dev: (typeof HARDWARE_CHOICES.boot_devices)[number]) => {
    const next = bootOrder.includes(dev) ? bootOrder.filter((item) => item !== dev) : [...bootOrder, dev];
    onHardwareChange({ ...hw, boot_order: next });
  };

  const updateExtraNic = (index: number, patch: Partial<ExtraNicProfile>) => {
    onHardwareChange({ ...hw, extra_nics: extraNics.with(index, { ...extraNics[index], ...patch }) });
  };

  return (
    <div className="space-y-3">
      {sizingError ? (
        <p className="rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
          {sizingError}
        </p>
      ) : null}

      <AccordionPanel
        title={t("opsSecurity.hardware.cpuPanelTitle")}
        summary={
          hw.cpu_mode === "custom"
            ? hw.cpu_model_name ?? t("opsSecurity.hardware.summaryCustom")
            : hw.numa_nodes
              ? t("opsSecurity.hardware.summaryNuma", { count: hw.numa_nodes })
              : cpuFeatures.length > 0
                ? t("opsSecurity.hardware.summaryFeatures", { count: cpuFeatures.length })
                : t("opsSecurity.hardware.summaryDefault")
        }
      >
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {hw.cpu_mode === "custom" ? (
            <Field label={t("opsSecurity.hardware.customCpuModel")} htmlFor="hw-cpu-model" required>
              <Input
                id="hw-cpu-model"
                value={hw.cpu_model_name ?? ""}
                placeholder="Skylake-Server"
                onChange={(e) => onHardwareChange({ ...hw, cpu_model_name: e.target.value.trim() || null })}
              />
            </Field>
          ) : null}
          <Field
            label={t("opsSecurity.hardware.cpusetLabel")}
            htmlFor="hw-cpuset"
            hint={t("opsSecurity.hardware.cpusetHint")}
          >
            <Input
              id="hw-cpuset"
              value={hw.cpuset ?? ""}
              placeholder={t("opsSecurity.hardware.cpusetPlaceholder")}
              onChange={(e) => onHardwareChange({ ...hw, cpuset: e.target.value.trim() || null })}
            />
          </Field>
          <Field
            label={t("opsSecurity.hardware.numaLabel")}
            htmlFor="hw-numa"
            hint={t("opsSecurity.hardware.numaHint", { max: vcpus })}
          >
            <Input
              id="hw-numa"
              type="number"
              min={1}
              max={8}
              value={hw.numa_nodes ?? ""}
              placeholder={t("common.none")}
              onChange={(e) => onHardwareChange({ ...hw, numa_nodes: optionalInt(e.target.value) })}
            />
          </Field>
        </div>

        <div className="grid gap-4 sm:grid-cols-3">
          <Field label={t("opsSecurity.hardware.sockets")} htmlFor="hw-sockets">
            <Input
              id="hw-sockets"
              type="number"
              min={1}
              max={64}
              value={hw.cpu_sockets ?? ""}
              placeholder={t("opsSecurity.hardware.autoPlaceholder")}
              onChange={(e) => onHardwareChange({ ...hw, cpu_sockets: optionalInt(e.target.value) })}
            />
          </Field>
          <Field label={t("opsSecurity.hardware.coresPerSocket")} htmlFor="hw-cores">
            <Input
              id="hw-cores"
              type="number"
              min={1}
              max={64}
              value={hw.cpu_cores ?? ""}
              placeholder={t("opsSecurity.hardware.autoPlaceholder")}
              onChange={(e) => onHardwareChange({ ...hw, cpu_cores: optionalInt(e.target.value) })}
            />
          </Field>
          <Field label={t("opsSecurity.hardware.threadsPerCore")} htmlFor="hw-threads">
            <Input
              id="hw-threads"
              type="number"
              min={1}
              max={64}
              value={hw.cpu_threads ?? ""}
              placeholder={t("opsSecurity.hardware.autoPlaceholder")}
              onChange={(e) => onHardwareChange({ ...hw, cpu_threads: optionalInt(e.target.value) })}
            />
          </Field>
        </div>

        <div className="space-y-2 border-t pt-3">
          <p className="text-xs font-medium text-foreground">
            {t("opsSecurity.hardware.cpuFeaturePolicies", { count: cpuFeatures.length })}
          </p>
          <div className="flex flex-wrap gap-2">
            <Select value={featurePolicy} onValueChange={(v) => setFeaturePolicy(v as CpuFeatureSpec["policy"])}>
              <SelectTrigger className="w-32">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {(["require", "force", "optional", "disable", "forbid"] as const).map((policy) => (
                  <SelectItem key={policy} value={policy}>
                    {policy}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Input
              className="w-44"
              value={featureName}
              placeholder={t("opsSecurity.hardware.featurePlaceholder")}
              onChange={(e) => setFeatureName(e.target.value)}
            />
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={!featureName.trim() || cpuFeatures.length >= 32}
              onClick={() => {
                onHardwareChange({
                  ...hw,
                  cpu_features: [...cpuFeatures, { policy: featurePolicy, name: featureName.trim() }],
                });
                setFeatureName("");
              }}
            >
              <Plus className="size-3.5" aria-hidden="true" />
              {t("opsSecurity.hardware.addFeature")}
            </Button>
          </div>
          {cpuFeatures.length > 0 ? (
            <div className="flex flex-wrap gap-1.5 pt-1">
              {cpuFeatures.map((feat, idx) => (
                <Badge key={`${feat.name}-${idx}`} variant="secondary" className="gap-1.5 pr-1">
                  <span className="font-mono text-[11px]">
                    {feat.policy}:{feat.name}
                  </span>
                  <button
                    type="button"
                    aria-label={t("opsSecurity.hardware.removeFeatureAria", { name: feat.name })}
                    onClick={() => onHardwareChange({ ...hw, cpu_features: cpuFeatures.toSpliced(idx, 1) })}
                    className="cursor-pointer rounded p-0.5 hover:bg-background/60"
                  >
                    <Trash2 className="size-3" aria-hidden="true" />
                  </button>
                </Badge>
              ))}
            </div>
          ) : null}
        </div>
      </AccordionPanel>

      <AccordionPanel
        title={t("opsSecurity.hardware.memoryPanelTitle")}
        summary={
          hw.memory_backing !== "default"
            ? hw.memory_backing
            : hw.memory_hard_limit_mib
              ? t("opsSecurity.hardware.summaryLimited")
              : t("opsSecurity.hardware.summaryDefault")
        }
      >
        <div className="grid gap-4 sm:grid-cols-3">
          <Field label={t("opsSecurity.hardware.memoryBacking")}>
            <Select
              value={hw.memory_backing}
              onValueChange={(val) =>
                onHardwareChange({ ...hw, memory_backing: val as HardwareProfile["memory_backing"] })
              }
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {HARDWARE_CHOICES.memory_backing.map((v) => (
                  <SelectItem key={v} value={v}>
                    {v}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          <Field label={t("opsSecurity.hardware.memoryAccess")}>
            <Select
              value={hw.memory_access}
              onValueChange={(val) =>
                onHardwareChange({ ...hw, memory_access: val as HardwareProfile["memory_access"] })
              }
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {HARDWARE_CHOICES.memory_access.map((v) => (
                  <SelectItem key={v} value={v}>
                    {v}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          <Field label={t("opsSecurity.hardware.memoryAllocation")}>
            <Select
              value={hw.memory_allocation}
              onValueChange={(val) =>
                onHardwareChange({ ...hw, memory_allocation: val as HardwareProfile["memory_allocation"] })
              }
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {HARDWARE_CHOICES.memory_allocation.map((v) => (
                  <SelectItem key={v} value={v}>
                    {v}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
        </div>

        <div className="flex flex-wrap gap-6">
          <SwitchRow
            id="hw-nosharepages"
            label={t("opsSecurity.hardware.disableKsm")}
            checked={Boolean(hw.memory_nosharepages)}
            onCheckedChange={(memory_nosharepages) => onHardwareChange({ ...hw, memory_nosharepages })}
          />
          <SwitchRow
            id="hw-memdiscard"
            label={t("opsSecurity.hardware.memoryDiscard")}
            checked={Boolean(hw.memory_discard)}
            onCheckedChange={(memory_discard) => onHardwareChange({ ...hw, memory_discard })}
          />
        </div>

        <div className="grid gap-4 sm:grid-cols-3">
          <Field label={t("opsSecurity.hardware.hardLimit")} htmlFor="hw-mem-hard">
            <UnitInput
              id="hw-mem-hard"
              type="number"
              min={64}
              unit={t("units.mib")}
              value={hw.memory_hard_limit_mib ?? ""}
              placeholder={t("common.none")}
              onChange={(e) => onHardwareChange({ ...hw, memory_hard_limit_mib: optionalInt(e.target.value) })}
            />
          </Field>
          <Field label={t("opsSecurity.hardware.softLimit")} htmlFor="hw-mem-soft">
            <UnitInput
              id="hw-mem-soft"
              type="number"
              min={64}
              unit={t("units.mib")}
              value={hw.memory_soft_limit_mib ?? ""}
              placeholder={t("common.none")}
              onChange={(e) => onHardwareChange({ ...hw, memory_soft_limit_mib: optionalInt(e.target.value) })}
            />
          </Field>
          <Field label={t("opsSecurity.hardware.swapHardLimit")} htmlFor="hw-mem-swap">
            <UnitInput
              id="hw-mem-swap"
              type="number"
              min={64}
              unit={t("units.mib")}
              value={hw.memory_swap_hard_limit_mib ?? ""}
              placeholder={t("common.none")}
              onChange={(e) => onHardwareChange({ ...hw, memory_swap_hard_limit_mib: optionalInt(e.target.value) })}
            />
          </Field>
        </div>
      </AccordionPanel>

      <AccordionPanel
        title={t("opsSecurity.hardware.bootPanelTitle")}
        summary={
          bootOrder.length > 0
            ? bootOrder.join(" → ")
            : hw.disk_io !== "default"
              ? hw.disk_io
              : t("opsSecurity.hardware.summaryDefault")
        }
      >
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="space-y-2">
            <p className="text-xs font-medium text-foreground">{t("opsSecurity.hardware.bootDevicePriority")}</p>
            <div className="flex flex-wrap gap-3">
              {HARDWARE_CHOICES.boot_devices.map((dev) => {
                const orderIdx = bootOrder.indexOf(dev);
                return (
                  <div key={dev} className="flex items-center gap-1.5">
                    <Checkbox
                      id={`boot-${dev}`}
                      checked={orderIdx >= 0}
                      onCheckedChange={() => toggleBoot(dev)}
                    />
                    <Label htmlFor={`boot-${dev}`} className="cursor-pointer text-xs">
                      {dev} {orderIdx >= 0 ? `#${orderIdx + 1}` : ""}
                    </Label>
                  </div>
                );
              })}
            </div>
            <SwitchRow
              id="hw-bootmenu"
              label={t("opsSecurity.hardware.enableBootMenu")}
              checked={Boolean(hw.boot_menu)}
              onCheckedChange={(boot_menu) => onHardwareChange({ ...hw, boot_menu })}
            />
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <Field label={t("opsSecurity.hardware.diskIoBackend")}>
              <Select
                value={hw.disk_io}
                onValueChange={(val) => onHardwareChange({ ...hw, disk_io: val as HardwareProfile["disk_io"] })}
              >
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {HARDWARE_CHOICES.disk_io.map((v) => (
                    <SelectItem key={v} value={v}>
                      {v}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Field>
            <Field label={t("opsSecurity.hardware.diskDiscard")}>
              <Select
                value={hw.disk_discard}
                onValueChange={(val) =>
                  onHardwareChange({ ...hw, disk_discard: val as HardwareProfile["disk_discard"] })
                }
              >
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {HARDWARE_CHOICES.disk_discard.map((v) => (
                    <SelectItem key={v} value={v}>
                      {v}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Field>
          </div>
        </div>
      </AccordionPanel>

      <AccordionPanel
        title={t("opsSecurity.hardware.networkPanelTitle")}
        summary={
          extraNics.length > 0
            ? t("opsSecurity.hardware.summaryExtraNics", { count: extraNics.length })
            : hw.tpm !== "none"
              ? t("opsSecurity.hardware.summaryTpm")
              : hw.sound !== "none"
                ? hw.sound
                : t("opsSecurity.hardware.summaryDefault")
        }
      >
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <Field label={t("opsSecurity.hardware.primaryNicQueues")} htmlFor="hw-nic-queues">
            <Input
              id="hw-nic-queues"
              type="number"
              min={1}
              max={256}
              disabled={hw.nic_model !== "virtio"}
              value={hw.nic_queues ?? ""}
              placeholder={t("opsSecurity.hardware.autoPlaceholder")}
              onChange={(e) => onHardwareChange({ ...hw, nic_queues: optionalInt(e.target.value) })}
            />
          </Field>
          <Field label={t("opsSecurity.hardware.primaryNicMtu")} htmlFor="hw-nic-mtu">
            <Input
              id="hw-nic-mtu"
              type="number"
              min={576}
              max={65535}
              value={hw.nic_mtu ?? ""}
              placeholder={t("opsSecurity.hardware.summaryDefault")}
              onChange={(e) => onHardwareChange({ ...hw, nic_mtu: optionalInt(e.target.value) })}
            />
          </Field>
          <Field label={t("opsSecurity.hardware.videoHeads")} htmlFor="hw-video-heads">
            <Input
              id="hw-video-heads"
              type="number"
              min={1}
              max={4}
              value={hw.video_heads ?? 1}
              onChange={(e) => onHardwareChange({ ...hw, video_heads: Math.max(1, Math.min(4, Number(e.target.value) || 1)) })}
            />
          </Field>
          <Field label={t("opsSecurity.hardware.videoVram")} htmlFor="hw-video-vram">
            <UnitInput
              id="hw-video-vram"
              type="number"
              min={4096}
              max={262144}
              unit={t("units.kib")}
              value={hw.video_vram_kib ?? ""}
              placeholder={t("opsSecurity.hardware.autoPlaceholder")}
              onChange={(e) => onHardwareChange({ ...hw, video_vram_kib: optionalInt(e.target.value) })}
            />
          </Field>
        </div>

        <div className="space-y-2 border-t pt-3">
          <div className="flex items-center justify-between">
            <p className="text-xs font-medium text-foreground">
              {t("opsSecurity.hardware.extraNicsHeader", { count: extraNics.length, max: MAX_EXTRA_NICS })}
            </p>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={extraNics.length >= MAX_EXTRA_NICS}
              onClick={() =>
                onHardwareChange({
                  ...hw,
                  extra_nics: [...extraNics, { model: "virtio", queues: null, mtu: null, link_state: "up" }],
                })
              }
            >
              <Plus className="size-3.5" aria-hidden="true" />
              {t("opsSecurity.hardware.addNic")}
            </Button>
          </div>
          {extraNics.map((nic, idx) => (
            <div key={idx} className="grid grid-cols-2 items-end gap-2 rounded-lg border bg-muted/20 p-3 sm:grid-cols-7">
              <Field label={t("opsSecurity.hardware.nicModelLabel", { index: idx + 2 })}>
                <Select
                  value={nic.model}
                  onValueChange={(model) =>
                    updateExtraNic(idx, {
                      model: model as ExtraNicProfile["model"],
                      queues: model === "virtio" ? nic.queues : null,
                    })
                  }
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {HARDWARE_CHOICES.nic_model.map((m) => (
                      <SelectItem key={m} value={m}>
                        {m}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
              <Field label={t("opsSecurity.hardware.queues")}>
                <Input
                  type="number"
                  min={1}
                  max={256}
                  disabled={nic.model !== "virtio"}
                  value={nic.queues ?? ""}
                  placeholder={t("opsSecurity.hardware.autoPlaceholder")}
                  onChange={(e) => updateExtraNic(idx, { queues: optionalInt(e.target.value) })}
                />
              </Field>
              <Field label={t("opsSecurity.hardware.mtu")}>
                <Input
                  type="number"
                  min={576}
                  max={65535}
                  value={nic.mtu ?? ""}
                  placeholder={t("opsSecurity.hardware.summaryDefault")}
                  onChange={(e) => updateExtraNic(idx, { mtu: optionalInt(e.target.value) })}
                />
              </Field>
              <Field label={t("opsSecurity.hardware.vlan")}>
                <Input
                  type="number"
                  min={1}
                  max={4094}
                  value={nic.vlan_id ?? ""}
                  placeholder={t("common.none")}
                  onChange={(e) => updateExtraNic(idx, { vlan_id: optionalInt(e.target.value) })}
                />
              </Field>
              <Field label={t("opsSecurity.hardware.securityGroup")}>
                <Input
                  value={nic.security_group ?? ""}
                  placeholder="nwfilter"
                  onChange={(e) => updateExtraNic(idx, { security_group: e.target.value.trim() || null })}
                />
              </Field>
              <Field label={t("opsSecurity.hardware.link")}>
                <SegmentedControl
                  options={[
                    { value: "up", label: t("opsSecurity.hardware.linkUp") },
                    { value: "down", label: t("opsSecurity.hardware.linkDown") },
                  ]}
                  value={nic.link_state ?? "up"}
                  onChange={(link_state) => updateExtraNic(idx, { link_state })}
                  ariaLabel={t("opsSecurity.hardware.nicLinkAria", { index: idx + 2 })}
                />
              </Field>
              <Button
                type="button"
                variant="ghost"
                size="icon"
                className="justify-self-end"
                aria-label={t("opsSecurity.hardware.removeNicAria", { index: idx + 2 })}
                onClick={() => onHardwareChange({ ...hw, extra_nics: extraNics.toSpliced(idx, 1) })}
              >
                <Trash2 className="size-4 text-muted-foreground" aria-hidden="true" />
              </Button>
            </div>
          ))}
        </div>

        <div className="grid gap-4 border-t pt-3 sm:grid-cols-2 lg:grid-cols-4">
          <Field label={t("opsSecurity.hardware.audioDevice")}>
            <Select
              value={hw.sound}
              onValueChange={(val) => onHardwareChange({ ...hw, sound: val as HardwareProfile["sound"] })}
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {HARDWARE_CHOICES.sound.map((v) => (
                  <SelectItem key={v} value={v}>
                    {v}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          <Field label={t("opsSecurity.hardware.vtpm")}>
            <Select
              value={hw.tpm}
              onValueChange={(val) => onHardwareChange({ ...hw, tpm: val as HardwareProfile["tpm"] })}
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {HARDWARE_CHOICES.tpm.map((v) => (
                  <SelectItem key={v} value={v}>
                    {v}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          <Field label={t("opsSecurity.hardware.watchdog")}>
            <Select
              value={hw.watchdog}
              onValueChange={(val) => onHardwareChange({ ...hw, watchdog: val as HardwareProfile["watchdog"] })}
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {HARDWARE_CHOICES.watchdog.map((v) => (
                  <SelectItem key={v} value={v}>
                    {v}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          <Field label={t("opsSecurity.hardware.watchdogAction")}>
            <Select
              disabled={hw.watchdog === "none"}
              value={hw.watchdog_action}
              onValueChange={(val) =>
                onHardwareChange({ ...hw, watchdog_action: val as HardwareProfile["watchdog_action"] })
              }
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {HARDWARE_CHOICES.watchdog_action.map((v) => (
                  <SelectItem key={v} value={v}>
                    {v}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
        </div>

        <div className="grid gap-4 sm:grid-cols-3">
          <Field label={t("opsSecurity.hardware.panicDevice")}>
            <Select
              value={hw.panic}
              onValueChange={(val) => onHardwareChange({ ...hw, panic: val as HardwareProfile["panic"] })}
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {HARDWARE_CHOICES.panic.map((v) => (
                  <SelectItem key={v} value={v}>
                    {v}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          <Field label={t("opsSecurity.hardware.rngRateBytes")} htmlFor="hw-rng-bytes">
            <Input
              id="hw-rng-bytes"
              type="number"
              min={1}
              max={1048576}
              disabled={!hw.rng}
              value={hw.rng_rate_bytes ?? ""}
              placeholder={t("opsSecurity.hardware.unlimitedPlaceholder")}
              onChange={(e) => onHardwareChange({ ...hw, rng_rate_bytes: optionalInt(e.target.value) })}
            />
          </Field>
          <Field label={t("opsSecurity.hardware.rngPeriodMs")} htmlFor="hw-rng-period">
            <Input
              id="hw-rng-period"
              type="number"
              min={1}
              max={60000}
              disabled={!hw.rng || hw.rng_rate_bytes == null}
              value={hw.rng_rate_period_ms ?? ""}
              placeholder={t("opsSecurity.hardware.summaryDefault")}
              onChange={(e) => onHardwareChange({ ...hw, rng_rate_period_ms: optionalInt(e.target.value) })}
            />
          </Field>
        </div>

        <div className="space-y-2 border-t pt-3">
          <p className="text-xs font-medium text-foreground">{t("opsSecurity.hardware.inputDevices")}</p>
          <div className="flex flex-wrap gap-4">
            {HARDWARE_CHOICES.input_devices.map((kind) => (
              <div key={kind} className="flex items-center gap-1.5">
                <Checkbox
                  id={`input-${kind}`}
                  checked={inputs.includes(kind)}
                  onCheckedChange={(checked) => toggleInput(kind, checked === true)}
                />
                <Label htmlFor={`input-${kind}`} className="cursor-pointer font-mono text-xs">
                  {kind}
                </Label>
              </div>
            ))}
          </div>
        </div>
      </AccordionPanel>
    </div>
  );
}
