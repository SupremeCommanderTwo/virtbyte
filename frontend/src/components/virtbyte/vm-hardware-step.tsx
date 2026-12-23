"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { Cpu, HardDrive, Monitor } from "lucide-react";
import type { CustomizationSpecView, HardwareProfile } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { HARDWARE_CHOICES, hardwareOverrideNames } from "@/lib/hardware";
import { Field, SegmentedControl, SwitchRow } from "./form-bits";
import { HardwareAdvancedSections } from "./hardware-advanced-sections";
import { useI18n } from "./i18n-provider";

export interface CloudInitDraft {
  enabled: boolean;
  hostname: string;
  username: string;
  keys: string;
  staticCidr: string;
  gateway4: string;
  nameservers: string;
}

const MAX_SSH_KEYS = 8;
const HOSTNAME_RE = /^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$/;
const USERNAME_RE = /^[a-z][a-z0-9_-]{0,31}$/;

function NumberedCard({
  number,
  icon: Icon,
  title,
  description,
  children,
}: {
  number: string;
  icon: React.ComponentType<{ className?: string }>;
  title: string;
  description: string;
  children: React.ReactNode;
}) {
  return (
    <div className="rounded-xl border bg-card p-5">
      <div className="mb-4 flex items-start gap-3">
        <span className="mt-0.5 flex size-9 shrink-0 items-center justify-center rounded-lg border bg-accent/60 text-primary">
          <Icon className="size-4" />
        </span>
        <div className="min-w-0">
          <p className="flex items-baseline gap-2 text-[15px] font-semibold leading-tight">
            <span className="font-mono text-[11px] font-medium text-primary/70">{number}</span>
            {title}
          </p>
          <p className="mt-0.5 text-xs leading-relaxed text-muted-foreground">{description}</p>
        </div>
      </div>
      <div className="space-y-4">{children}</div>
    </div>
  );
}

export function VmHardwareStep({
  hardware,
  onHardwareChange,
  cloudInit,
  onCloudInitChange,
  customizationSpecs = [],
  customizationSpecId = "",
  onCustomizationSpecIdChange,
  vmName,
  blankDisk,
  vcpus,
  memoryMiB,
}: {
  hardware: HardwareProfile;
  onHardwareChange: (next: HardwareProfile) => void;
  cloudInit: CloudInitDraft;
  onCloudInitChange: (next: CloudInitDraft) => void;
  customizationSpecs?: CustomizationSpecView[];
  customizationSpecId?: string;
  onCustomizationSpecIdChange?: (id: string) => void;
  vmName: string;
  blankDisk: boolean;
  vcpus: number;
  memoryMiB: number;
}) {
  const { t, locale } = useI18n();
  const overrides = hardwareOverrideNames(hardware, locale).length;
  const keyLines = cloudInit.keys
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
  const nonEd25519 = keyLines.some((line) => !line.startsWith("ssh-ed25519 "));
  const suggestedHost = vmName
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 63);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-primary">
            {t("vmOps.hardware.eyebrow")}
          </p>
          <h3 className="mt-1 text-lg font-semibold tracking-tight">{t("vmOps.hardware.title")}</h3>
          <p className="mt-1 text-sm leading-relaxed text-muted-foreground">{t("vmOps.hardware.subtitle")}</p>
        </div>
        <Badge variant="outline" className="rounded-full">
          {overrides === 0 ? t("vmOps.hardware.allDefaults") : t("vmOps.hardware.customizedCount", { count: overrides })}
        </Badge>
      </div>

      <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
        <NumberedCard
          number="01"
          icon={Cpu}
          title={t("vmOps.hardware.cpuFirmwareTitle")}
          description={t("vmOps.hardware.cpuFirmwareDesc")}
        >
          <Field label={t("vmOps.hardware.firmwareLabel")}>
            <SegmentedControl
              options={[
                { value: "bios", label: t("vmOps.hardware.firmwareBios") },
                { value: "efi", label: t("vmOps.hardware.firmwareEfi") },
              ]}
              value={hardware.firmware}
              onChange={(firmware) => onHardwareChange({ ...hardware, firmware })}
              ariaLabel={t("vmOps.hardware.firmwareLabel")}
            />
          </Field>
          <Field label={t("vmOps.hardware.cpuModeLabel")}>
            <Select
              value={hardware.cpu_mode}
              onValueChange={(cpu_mode) =>
                onHardwareChange({ ...hardware, cpu_mode: cpu_mode as HardwareProfile["cpu_mode"] })
              }
            >
              <SelectTrigger className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {(HARDWARE_CHOICES.cpu_mode ?? []).map((mode) => (
                  <SelectItem key={mode} value={mode}>
                    {mode}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
        </NumberedCard>

        <NumberedCard
          number="02"
          icon={HardDrive}
          title={t("vmOps.hardware.diskNetworkTitle")}
          description={t("vmOps.hardware.diskNetworkDesc")}
        >
          <Field label={t("vmOps.hardware.diskBusLabel")}>
            <SegmentedControl
              options={(HARDWARE_CHOICES.disk_bus ?? []).map((bus) => ({ value: bus, label: bus }))}
              value={hardware.disk_bus}
              onChange={(disk_bus) => onHardwareChange({ ...hardware, disk_bus })}
              ariaLabel={t("vmOps.hardware.diskBusLabel")}
            />
          </Field>
          <Field label={t("vmOps.hardware.diskCacheLabel")}>
            <Select
              value={hardware.disk_cache}
              onValueChange={(disk_cache) =>
                onHardwareChange({ ...hardware, disk_cache: disk_cache as HardwareProfile["disk_cache"] })
              }
            >
              <SelectTrigger className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {(HARDWARE_CHOICES.disk_cache ?? []).map((cache) => (
                  <SelectItem key={cache} value={cache}>
                    {cache}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          <Field label={t("vmOps.hardware.nicModelLabel")}>
            <SegmentedControl
              options={(HARDWARE_CHOICES.nic_model ?? []).map((nic) => ({ value: nic, label: nic }))}
              value={hardware.nic_model}
              onChange={(nic_model) => onHardwareChange({ ...hardware, nic_model })}
              ariaLabel={t("vmOps.hardware.nicModelLabel")}
            />
          </Field>
        </NumberedCard>

        <NumberedCard
          number="03"
          icon={Monitor}
          title={t("vmOps.hardware.displayDevicesTitle")}
          description={t("vmOps.hardware.displayDevicesDesc")}
        >
          <Field label={t("vmOps.hardware.graphicsLabel")}>
            <SegmentedControl
              options={(HARDWARE_CHOICES.graphics ?? []).map((g) => ({ value: g, label: g.toUpperCase() }))}
              value={hardware.graphics}
              onChange={(graphics) => onHardwareChange({ ...hardware, graphics })}
              ariaLabel={t("vmOps.hardware.graphicsLabel")}
            />
          </Field>
          <Field label={t("vmOps.hardware.videoLabel")}>
            <Select
              value={hardware.video}
              onValueChange={(video) =>
                onHardwareChange({ ...hardware, video: video as HardwareProfile["video"] })
              }
            >
              <SelectTrigger className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {(HARDWARE_CHOICES.video ?? []).map((video) => (
                  <SelectItem key={video} value={video}>
                    {video}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          <SwitchRow
            id="hw-serial-console"
            label={t("coreUi.console.protoSerial")}
            checked={hardware.serial_console}
            onCheckedChange={(serial_console) => onHardwareChange({ ...hardware, serial_console })}
          />
          <SwitchRow
            id="hw-balloon"
            label={t("vmOps.hardware.balloonLabel")}
            checked={hardware.balloon}
            onCheckedChange={(balloon) => onHardwareChange({ ...hardware, balloon })}
          />
          <SwitchRow
            id="hw-rng"
            label={t("vmOps.hardware.rngLabel")}
            checked={hardware.rng}
            onCheckedChange={(rng) => onHardwareChange({ ...hardware, rng })}
          />
        </NumberedCard>
      </div>

      <HardwareAdvancedSections
        hardware={hardware}
        onHardwareChange={onHardwareChange}
        vcpus={vcpus}
        memoryMib={memoryMiB}
      />

      {customizationSpecs.length > 0 && onCustomizationSpecIdChange ? (
        <div className="space-y-3 rounded-xl border bg-card p-4">
          <Field
            label={t("vmOps.hardware.customSpecLabel")}
            hint={t("vmOps.hardware.customSpecHint")}
            error={blankDisk && customizationSpecId ? t("vmOps.hardware.customSpecBlankError") : undefined}
          >
            <ResourceSelect
              value={customizationSpecId || "none"}
              disabled={blankDisk}
              onValueChange={(value) => {
                const next = value === "none" ? "" : value;
                onCustomizationSpecIdChange(next);
                if (next && cloudInit.enabled) {
                  onCloudInitChange({ ...cloudInit, enabled: false });
                }
              }}
              className="w-full"
              placeholder={t("vmOps.hardware.customSpecPlaceholder")}
              title={t("vmOps.hardware.customSpecLabel")}
              options={[
                { value: "none", label: t("vmOps.hardware.customSpecNone") },
                ...customizationSpecs.map((spec) => ({
                  value: spec.id,
                  label: `${spec.name} · ${spec.hostname_pattern} · ${spec.dhcp4 ? t("vmOps.hardware.dhcpv4") : spec.ipv4_cidr}`,
                })),
              ]}
            />
          </Field>
        </div>
      ) : null}

      <div className="space-y-4 rounded-xl border border-primary/25 bg-primary/[0.04] p-4">
        <div className="flex items-start gap-2.5">
          <Checkbox
            id="cloud-init-toggle"
            checked={cloudInit.enabled}
            disabled={Boolean(customizationSpecId)}
            onCheckedChange={(checked) => onCloudInitChange({ ...cloudInit, enabled: checked === true })}
            className="mt-0.5"
          />
          <div>
            <Label htmlFor="cloud-init-toggle" className="cursor-pointer text-sm font-medium text-foreground">
              {t("vmOps.hardware.cloudInitToggle")}
            </Label>
            <p className="mt-0.5 text-xs leading-relaxed text-muted-foreground">
              {t("vmOps.hardware.cloudInitDesc", { max: MAX_SSH_KEYS })}
            </p>
          </div>
        </div>

        {cloudInit.enabled ? (
          <div className="grid gap-4 sm:grid-cols-2">
            <Field
              label={t("vmOps.hardware.hostnameLabel")}
              htmlFor="ci-hostname"
              required
              action={
                suggestedHost && HOSTNAME_RE.test(suggestedHost) && cloudInit.hostname !== suggestedHost ? (
                  <button
                    type="button"
                    onClick={() => onCloudInitChange({ ...cloudInit, hostname: suggestedHost })}
                    className="cursor-pointer text-xs font-medium text-primary hover:underline"
                  >
                    {t("vmOps.hardware.useSuggestedHost", { host: suggestedHost })}
                  </button>
                ) : null
              }
              error={
                cloudInit.hostname && !HOSTNAME_RE.test(cloudInit.hostname)
                  ? t("vmOps.hardware.hostnameError")
                  : undefined
              }
            >
              <Input
                id="ci-hostname"
                value={cloudInit.hostname}
                maxLength={63}
                aria-invalid={cloudInit.hostname && !HOSTNAME_RE.test(cloudInit.hostname) ? true : undefined}
                placeholder="web-01"
                onChange={(e) => onCloudInitChange({ ...cloudInit, hostname: e.target.value })}
              />
            </Field>
            <Field
              label={t("vmOps.hardware.usernameLabel")}
              htmlFor="ci-username"
              required
              error={
                cloudInit.username && !USERNAME_RE.test(cloudInit.username)
                  ? t("vmOps.hardware.usernameError")
                  : undefined
              }
            >
              <Input
                id="ci-username"
                value={cloudInit.username}
                maxLength={32}
                aria-invalid={cloudInit.username && !USERNAME_RE.test(cloudInit.username) ? true : undefined}
                placeholder="ubuntu"
                onChange={(e) => onCloudInitChange({ ...cloudInit, username: e.target.value })}
              />
            </Field>
            <Field
              label={t("vmOps.hardware.sshKeysLabel", { count: keyLines.length, max: MAX_SSH_KEYS })}
              htmlFor="ci-keys"
              required
              className="sm:col-span-2"
              error={
                keyLines.length > MAX_SSH_KEYS
                  ? t("vmOps.hardware.sshKeysMaxError", { max: MAX_SSH_KEYS })
                  : nonEd25519
                    ? t("vmOps.hardware.sshKeysFormatError")
                    : undefined
              }
            >
              <Textarea
                id="ci-keys"
                rows={3}
                aria-invalid={keyLines.length > MAX_SSH_KEYS || nonEd25519 ? true : undefined}
                className="font-mono text-xs"
                placeholder={t("vmOps.hardware.sshKeysPlaceholder")}
                value={cloudInit.keys}
                onChange={(e) => onCloudInitChange({ ...cloudInit, keys: e.target.value })}
              />
            </Field>
            <Field
              label={t("vmOps.hardware.staticCidrLabel")}
              htmlFor="ci-cidr"
              hint={t("vmOps.hardware.staticCidrHint")}
            >
              <Input
                id="ci-cidr"
                value={cloudInit.staticCidr}
                placeholder="10.20.0.15/24"
                onChange={(e) => onCloudInitChange({ ...cloudInit, staticCidr: e.target.value })}
              />
            </Field>
            <Field label={t("vmOps.hardware.gateway4Label")} htmlFor="ci-gw">
              <Input
                id="ci-gw"
                value={cloudInit.gateway4}
                placeholder="10.20.0.1"
                onChange={(e) => onCloudInitChange({ ...cloudInit, gateway4: e.target.value })}
              />
            </Field>
            <Field label={t("vmOps.hardware.nameserversLabel")} htmlFor="ci-dns" className="sm:col-span-2">
              <Input
                id="ci-dns"
                value={cloudInit.nameservers}
                placeholder="1.1.1.1, 8.8.8.8"
                onChange={(e) => onCloudInitChange({ ...cloudInit, nameservers: e.target.value })}
              />
            </Field>
            {blankDisk ? (
              <p className="text-xs font-medium text-status-warning sm:col-span-2">
                {t("vmOps.hardware.cloudInitBlankWarning")}
              </p>
            ) : null}
          </div>
        ) : null}
      </div>
    </div>
  );
}
