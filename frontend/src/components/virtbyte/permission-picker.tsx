"use client";

import * as React from "react";
import { Search } from "lucide-react";
import type { PermissionDescriptorView, RolePresetView } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { translate, type Locale, type MessageKey } from "@/lib/i18n";
import { useI18n } from "./i18n-provider";

const PERM_KEYS = [
  "vm.view",
  "vm.provision",
  "vm.adopt",
  "vm.operate",
  "vm.force_stop",
  "vm.configure",
  "vm.console",
  "vm.snapshot",
  "vm.backup",
  "vm.migrate",
  "vm.guest_agent",
  "vm.delete",
  "disk.view",
  "disk.manage",
  "storage.view",
  "storage.manage",
  "image.manage",
  "template.manage",
  "iso.manage",
  "network.view",
  "network.manage",
  "security_group.manage",
  "host_network.manage",
  "acl.share",
  "ownership.transfer",
  "member.manage",
  "monitoring.view",
  "monitoring.manage",
  "automation.view",
  "automation.manage",
  "cluster.manage",
  "identity.manage",
  "audit.export",
  "tenancy.view",
  "tenancy.manage",
] as const;

type KnownPermKey = (typeof PERM_KEYS)[number];
type PermId =
  | "vm_view"
  | "vm_provision"
  | "vm_adopt"
  | "vm_operate"
  | "vm_force_stop"
  | "vm_configure"
  | "vm_console"
  | "vm_snapshot"
  | "vm_backup"
  | "vm_migrate"
  | "vm_guest_agent"
  | "vm_delete"
  | "disk_view"
  | "disk_manage"
  | "storage_view"
  | "storage_manage"
  | "image_manage"
  | "template_manage"
  | "iso_manage"
  | "network_view"
  | "network_manage"
  | "security_group_manage"
  | "host_network_manage"
  | "acl_share"
  | "ownership_transfer"
  | "member_manage"
  | "monitoring_view"
  | "monitoring_manage"
  | "automation_view"
  | "automation_manage"
  | "cluster_manage"
  | "identity_manage"
  | "audit_export"
  | "tenancy_view"
  | "tenancy_manage";

const PERM_CATEGORY_BY_KEY: Record<KnownPermKey, MessageKey> = {
  "vm.view": "coreUi.permCategories.compute",
  "vm.provision": "coreUi.permCategories.compute",
  "vm.adopt": "coreUi.permCategories.compute",
  "vm.operate": "coreUi.permCategories.compute",
  "vm.force_stop": "coreUi.permCategories.compute",
  "vm.configure": "coreUi.permCategories.compute",
  "vm.console": "coreUi.permCategories.compute",
  "vm.snapshot": "coreUi.permCategories.compute",
  "vm.backup": "coreUi.permCategories.compute",
  "vm.migrate": "coreUi.permCategories.compute",
  "vm.guest_agent": "coreUi.permCategories.compute",
  "vm.delete": "coreUi.permCategories.compute",
  "disk.view": "coreUi.permCategories.storageMedia",
  "disk.manage": "coreUi.permCategories.storageMedia",
  "storage.view": "coreUi.permCategories.storageMedia",
  "storage.manage": "coreUi.permCategories.storageMedia",
  "image.manage": "coreUi.permCategories.storageMedia",
  "template.manage": "coreUi.permCategories.storageMedia",
  "iso.manage": "coreUi.permCategories.storageMedia",
  "network.view": "coreUi.permCategories.networking",
  "network.manage": "coreUi.permCategories.networking",
  "security_group.manage": "coreUi.permCategories.networking",
  "host_network.manage": "coreUi.permCategories.networking",
  "acl.share": "coreUi.permCategories.accessGovernance",
  "ownership.transfer": "coreUi.permCategories.accessGovernance",
  "member.manage": "coreUi.permCategories.accessGovernance",
  "monitoring.view": "coreUi.permCategories.monitoringAutomation",
  "monitoring.manage": "coreUi.permCategories.monitoringAutomation",
  "automation.view": "coreUi.permCategories.monitoringAutomation",
  "automation.manage": "coreUi.permCategories.monitoringAutomation",
  "cluster.manage": "coreUi.permCategories.platformTenancy",
  "identity.manage": "coreUi.permCategories.platformTenancy",
  "audit.export": "coreUi.permCategories.platformTenancy",
  "tenancy.view": "coreUi.permCategories.platformTenancy",
  "tenancy.manage": "coreUi.permCategories.platformTenancy",
};

const CATEGORY_KEY_BY_NAME: Record<string, MessageKey> = {
  Compute: "coreUi.permCategories.compute",
  "Storage & Media": "coreUi.permCategories.storageMedia",
  Networking: "coreUi.permCategories.networking",
  "Access & Governance": "coreUi.permCategories.accessGovernance",
  "Monitoring & Automation": "coreUi.permCategories.monitoringAutomation",
  "Platform & Tenancy": "coreUi.permCategories.platformTenancy",
};

const PERM_ID_BY_KEY: Record<KnownPermKey, PermId> = {
  "vm.view": "vm_view",
  "vm.provision": "vm_provision",
  "vm.adopt": "vm_adopt",
  "vm.operate": "vm_operate",
  "vm.force_stop": "vm_force_stop",
  "vm.configure": "vm_configure",
  "vm.console": "vm_console",
  "vm.snapshot": "vm_snapshot",
  "vm.backup": "vm_backup",
  "vm.migrate": "vm_migrate",
  "vm.guest_agent": "vm_guest_agent",
  "vm.delete": "vm_delete",
  "disk.view": "disk_view",
  "disk.manage": "disk_manage",
  "storage.view": "storage_view",
  "storage.manage": "storage_manage",
  "image.manage": "image_manage",
  "template.manage": "template_manage",
  "iso.manage": "iso_manage",
  "network.view": "network_view",
  "network.manage": "network_manage",
  "security_group.manage": "security_group_manage",
  "host_network.manage": "host_network_manage",
  "acl.share": "acl_share",
  "ownership.transfer": "ownership_transfer",
  "member.manage": "member_manage",
  "monitoring.view": "monitoring_view",
  "monitoring.manage": "monitoring_manage",
  "automation.view": "automation_view",
  "automation.manage": "automation_manage",
  "cluster.manage": "cluster_manage",
  "identity.manage": "identity_manage",
  "audit.export": "audit_export",
  "tenancy.view": "tenancy_view",
  "tenancy.manage": "tenancy_manage",
};

export function getFallbackPermissions(locale: Locale = "en"): PermissionDescriptorView[] {
  return PERM_KEYS.map((key) => {
    const id = PERM_ID_BY_KEY[key];
    return {
      key,
      label: translate(locale, `coreUi.permLabels.${id}`),
      category: translate(locale, PERM_CATEGORY_BY_KEY[key]),
      description: translate(locale, `coreUi.permDescs.${id}`),
    };
  });
}

export function getFallbackPresets(locale: Locale = "en"): RolePresetView[] {
  return [
    {
      key: "console-support",
      label: translate(locale, "coreUi.permPresets.consoleSupportLabel"),
      description: translate(locale, "coreUi.permPresets.consoleSupportDesc"),
      permissions: ["vm.view", "vm.operate", "vm.console", "vm.guest_agent", "disk.view"],
    },
    {
      key: "backup-dr",
      label: translate(locale, "coreUi.permPresets.backupDrLabel"),
      description: translate(locale, "coreUi.permPresets.backupDrDesc"),
      permissions: ["vm.view", "vm.snapshot", "vm.backup", "disk.view", "automation.manage"],
    },
  ];
}

function localizeDescriptor(
  item: PermissionDescriptorView,
  t: (key: MessageKey) => string
): PermissionDescriptorView {
  const knownId = (PERM_ID_BY_KEY as Record<string, PermId | undefined>)[item.key];
  const categoryKey =
    (PERM_CATEGORY_BY_KEY as Record<string, MessageKey | undefined>)[item.key] ??
    CATEGORY_KEY_BY_NAME[item.category];
  return {
    key: item.key,
    label: knownId ? t(`coreUi.permLabels.${knownId}`) : item.label,
    description: knownId ? t(`coreUi.permDescs.${knownId}`) : item.description,
    category: categoryKey ? t(categoryKey) : item.category,
  };
}

export function PermissionChecklist({
  catalog,
  selected,
  inherited = [],
  onChange,
  maxHeightClass = "max-h-[420px]",
}: {
  catalog: readonly PermissionDescriptorView[];
  selected: readonly string[];
  inherited?: readonly string[];
  onChange: (next: string[]) => void;
  maxHeightClass?: string;
}) {
  const { t } = useI18n();
  const [search, setSearch] = React.useState("");
  const inheritedSet = React.useMemo(() => new Set(inherited), [inherited]);

  const localizedCatalog = React.useMemo(
    () => catalog.map((item) => localizeDescriptor(item, t)),
    [catalog, t]
  );

  const grouped = React.useMemo(() => {
    const needle = search.trim().toLowerCase();
    const groups = new Map<string, PermissionDescriptorView[]>();
    for (const item of localizedCatalog) {
      if (
        needle &&
        !item.key.toLowerCase().includes(needle) &&
        !item.label.toLowerCase().includes(needle) &&
        !item.description.toLowerCase().includes(needle) &&
        !item.category.toLowerCase().includes(needle)
      ) {
        continue;
      }
      const list = groups.get(item.category) ?? [];
      list.push(item);
      groups.set(item.category, list);
    }
    return Array.from(groups.entries());
  }, [localizedCatalog, search]);

  const togglePerm = (perm: string) => {
    if (inheritedSet.has(perm)) return;
    onChange(selected.includes(perm) ? selected.filter((item) => item !== perm) : [...selected, perm]);
  };

  const toggleCategory = (items: PermissionDescriptorView[]) => {
    const selectableKeys = items.filter((item) => !inheritedSet.has(item.key)).map((item) => item.key);
    if (selectableKeys.length === 0) return;
    const allSelected = selectableKeys.every((k) => selected.includes(k));
    onChange(
      allSelected
        ? selected.filter((k) => !selectableKeys.includes(k))
        : Array.from(new Set([...selected, ...selectableKeys]))
    );
  };

  return (
    <div className="space-y-3">
      <div className="relative">
        <Search
          className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground"
          aria-hidden="true"
        />
        <Input
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder={t("coreUi.permissions.filterPlaceholder")}
          className="h-8 pl-8 text-xs"
        />
      </div>

      <div className={`${maxHeightClass} space-y-3 overflow-y-auto pr-1`}>
        {grouped.map(([category, items]) => {
          const selectable = items.filter((item) => !inheritedSet.has(item.key));
          const selectedCount = items.filter((i) => selected.includes(i.key) || inheritedSet.has(i.key)).length;
          const allSelectableChecked = selectable.length > 0 && selectable.every((i) => selected.includes(i.key));
          return (
            <div key={category} className="rounded-lg border bg-muted/15 p-3">
              <div className="mb-2 flex items-center justify-between gap-2 border-b pb-1.5">
                <span className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
                  {category} ({selectedCount}/{items.length})
                </span>
                {selectable.length > 0 ? (
                  <button
                    type="button"
                    onClick={() => toggleCategory(items)}
                    className="cursor-pointer text-[11px] font-medium text-primary hover:underline"
                  >
                    {allSelectableChecked
                      ? t("coreUi.permissions.deselectCategory")
                      : t("coreUi.permissions.selectCategory")}
                  </button>
                ) : (
                  <span className="text-[11px] text-muted-foreground">{t("coreUi.permissions.allViaRole")}</span>
                )}
              </div>
              <div className="grid gap-1.5 sm:grid-cols-2">
                {items.map((perm) => {
                  const viaRole = inheritedSet.has(perm.key);
                  const checked = viaRole || selected.includes(perm.key);
                  return (
                    <label
                      key={perm.key}
                      title={perm.description}
                      className="flex cursor-pointer items-start gap-2 rounded-md border border-transparent px-2 py-1.5 text-xs transition-colors hover:border-border/60 hover:bg-background"
                    >
                      <Checkbox
                        checked={checked}
                        disabled={viaRole}
                        onCheckedChange={() => togglePerm(perm.key)}
                        className="mt-0.5"
                      />
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-1.5">
                          <p className="truncate font-medium text-foreground">{perm.label}</p>
                          {viaRole ? (
                            <Badge variant="outline" className="h-4 px-1 text-[9px]">
                              {t("coreUi.permissions.roleBadge")}
                            </Badge>
                          ) : null}
                        </div>
                        <p className="truncate font-mono text-[10px] text-muted-foreground">{perm.key}</p>
                      </div>
                    </label>
                  );
                })}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
