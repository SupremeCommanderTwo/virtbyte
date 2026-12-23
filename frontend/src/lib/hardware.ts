import type { HardwareProfile } from "../api/types";
import { translate, type Locale } from "./i18n";

/** The hardware a new VM gets unless the template or form changes it. */
export const DEFAULT_HARDWARE: HardwareProfile = {
  firmware: "bios",
  cpu_mode: "default",
  cpu_model_name: null,
  cpu_sockets: null,
  cpu_cores: null,
  cpu_threads: null,
  cpu_features: [],
  cpuset: null,
  numa_nodes: null,
  memory_backing: "default",
  memory_access: "default",
  memory_allocation: "default",
  memory_nosharepages: false,
  memory_discard: false,
  memory_hard_limit_mib: null,
  memory_soft_limit_mib: null,
  memory_swap_hard_limit_mib: null,
  nic_model: "virtio",
  nic_queues: null,
  nic_mtu: null,
  extra_nics: [],
  disk_bus: "virtio",
  disk_cache: "default",
  disk_io: "default",
  disk_discard: "default",
  boot_order: [],
  boot_menu: false,
  video: "default",
  video_heads: 1,
  video_vram_kib: null,
  graphics: "vnc",
  balloon: true,
  rng: false,
  rng_rate_bytes: null,
  rng_rate_period_ms: null,
  sound: "none",
  input_devices: [],
  tpm: "none",
  watchdog: "none",
  watchdog_action: "reset",
  panic: "none",
  serial_console: false,
  spice_clipboard: false,
  spice_filetransfer: false,
  usb_redirect: false,
};

/** Merge partial hardware JSON returned by the backend with full defaults. */
export function normalizeHardware(raw?: Partial<HardwareProfile> | null): HardwareProfile {
  return {
    ...DEFAULT_HARDWARE,
    ...(raw ?? {}),
    cpu_features: raw?.cpu_features ?? [],
    extra_nics: raw?.extra_nics ?? [],
    boot_order: raw?.boot_order ?? [],
    input_devices: raw?.input_devices ?? [],
  };
}

export const HARDWARE_CHOICES = {
  firmware: ["bios", "efi"],
  cpu_mode: ["default", "host-model", "host-passthrough", "custom"],
  memory_backing: ["default", "anonymous", "memfd", "hugepages"],
  memory_access: ["default", "private", "shared"],
  memory_allocation: ["default", "immediate", "ondemand"],
  nic_model: ["virtio", "e1000e", "rtl8139"],
  disk_bus: ["virtio", "sata", "scsi"],
  disk_cache: ["default", "none", "writeback", "writethrough", "directsync"],
  disk_io: ["default", "threads", "native", "io_uring"],
  disk_discard: ["default", "unmap", "ignore"],
  boot_devices: ["hd", "cdrom", "network"],
  video: ["default", "virtio", "vga", "qxl", "none"],
  graphics: ["vnc", "none"],
  sound: ["none", "ich6", "ich9", "ac97", "usb", "virtio"],
  input_devices: ["usb-tablet", "usb-mouse", "usb-keyboard", "virtio-tablet", "virtio-keyboard"],
  tpm: ["none", "emulator-2.0"],
  watchdog: ["none", "i6300esb", "itco"],
  watchdog_action: ["reset", "shutdown", "poweroff", "pause", "none"],
  panic: ["none", "isa"],
} as const;

/** Validate cross-field sizing rules for Slice 11 hardware profiles. */
export function hardwareSizingError(
  vcpus: number,
  memoryMib: number,
  raw: HardwareProfile,
  locale: Locale = "en"
): string | null {
  const p = normalizeHardware(raw);
  if (p.cpu_mode === "custom" && !p.cpu_model_name?.trim()) {
    return translate(locale, "coreUi.hardware.customCpuNeedsModel");
  }
  const hasAnyTopo = p.cpu_sockets != null || p.cpu_cores != null || p.cpu_threads != null;
  if (hasAnyTopo) {
    if (p.cpu_sockets == null || p.cpu_cores == null || p.cpu_threads == null) {
      return translate(locale, "coreUi.hardware.topologyIncomplete");
    }
    const product = p.cpu_sockets * p.cpu_cores * p.cpu_threads;
    if (product !== vcpus) {
      return translate(locale, "coreUi.hardware.topologyMismatch", {
        sockets: p.cpu_sockets,
        cores: p.cpu_cores,
        threads: p.cpu_threads,
        product,
        vcpus,
      });
    }
  }
  if (p.numa_nodes != null) {
    if (vcpus < p.numa_nodes) {
      return translate(locale, "coreUi.hardware.numaVcpus", { vcpus, numa: p.numa_nodes });
    }
    if (memoryMib < p.numa_nodes) {
      return translate(locale, "coreUi.hardware.numaMemory", { memory: memoryMib, numa: p.numa_nodes });
    }
  }
  if (p.nic_queues != null && p.nic_model !== "virtio") {
    return translate(locale, "coreUi.hardware.nicQueuesNeedVirtio");
  }
  if (p.rng_rate_bytes != null && !p.rng) {
    return translate(locale, "coreUi.hardware.rngRateNeedsRng");
  }
  return null;
}

/** List human-readable names of hardware fields changed from `DEFAULT_HARDWARE`. */
export function hardwareOverrideNames(raw: HardwareProfile, locale: Locale = "en"): string[] {
  const p = normalizeHardware(raw);
  const out: string[] = [];
  if (p.firmware !== DEFAULT_HARDWARE.firmware) {
    out.push(translate(locale, "coreUi.hardware.ovFirmware", { value: p.firmware }));
  }
  if (p.cpu_mode !== DEFAULT_HARDWARE.cpu_mode) {
    out.push(
      translate(locale, "coreUi.hardware.ovCpu", {
        value: p.cpu_mode === "custom" && p.cpu_model_name ? p.cpu_model_name : p.cpu_mode,
      })
    );
  }
  if (p.cpu_sockets != null && p.cpu_cores != null && p.cpu_threads != null) {
    out.push(
      translate(locale, "coreUi.hardware.ovTopology", {
        sockets: p.cpu_sockets,
        cores: p.cpu_cores,
        threads: p.cpu_threads,
      })
    );
  }
  if (p.cpuset) out.push(translate(locale, "coreUi.hardware.ovPinning", { value: p.cpuset }));
  if (p.numa_nodes != null) out.push(translate(locale, "coreUi.hardware.ovNuma", { count: p.numa_nodes }));
  if ((p.cpu_features?.length ?? 0) > 0) {
    out.push(translate(locale, "coreUi.hardware.ovCpuFeatures", { count: p.cpu_features?.length ?? 0 }));
  }
  if (p.memory_backing !== "default") {
    out.push(translate(locale, "coreUi.hardware.ovMemBacking", { value: p.memory_backing }));
  }
  if (p.memory_access !== "default") {
    out.push(translate(locale, "coreUi.hardware.ovMemAccess", { value: p.memory_access }));
  }
  if (p.memory_allocation !== "default") {
    out.push(translate(locale, "coreUi.hardware.ovMemAlloc", { value: p.memory_allocation }));
  }
  if (p.memory_nosharepages) out.push(translate(locale, "coreUi.hardware.ovNoKsm"));
  if (p.memory_discard) out.push(translate(locale, "coreUi.hardware.ovMemDiscard"));
  if (p.memory_hard_limit_mib != null) {
    out.push(translate(locale, "coreUi.hardware.ovMemHardLimit", { value: p.memory_hard_limit_mib }));
  }
  if (p.nic_model !== DEFAULT_HARDWARE.nic_model) {
    out.push(translate(locale, "coreUi.hardware.ovNic", { value: p.nic_model }));
  }
  if (p.nic_queues != null) out.push(translate(locale, "coreUi.hardware.ovNicQueues", { value: p.nic_queues }));
  if (p.nic_mtu != null) out.push(translate(locale, "coreUi.hardware.ovNicMtu", { value: p.nic_mtu }));
  if ((p.extra_nics?.length ?? 0) > 0) {
    out.push(translate(locale, "coreUi.hardware.ovExtraNics", { count: p.extra_nics?.length ?? 0 }));
  }
  if (p.disk_bus !== DEFAULT_HARDWARE.disk_bus) {
    out.push(translate(locale, "coreUi.hardware.ovDiskBus", { value: p.disk_bus }));
  }
  if (p.disk_cache !== DEFAULT_HARDWARE.disk_cache) {
    out.push(translate(locale, "coreUi.hardware.ovDiskCache", { value: p.disk_cache }));
  }
  if (p.disk_io !== "default") out.push(translate(locale, "coreUi.hardware.ovDiskIo", { value: p.disk_io }));
  if (p.disk_discard !== "default") out.push(translate(locale, "coreUi.hardware.ovDiscard", { value: p.disk_discard }));
  if ((p.boot_order?.length ?? 0) > 0) {
    out.push(translate(locale, "coreUi.hardware.ovBoot", { value: p.boot_order?.join(" → ") ?? "" }));
  }
  if (p.boot_menu) out.push(translate(locale, "coreUi.hardware.ovBootMenu"));
  if (p.video !== DEFAULT_HARDWARE.video) out.push(translate(locale, "coreUi.hardware.ovVideo", { value: p.video }));
  if ((p.video_heads ?? 1) > 1) {
    out.push(translate(locale, "coreUi.hardware.ovDisplays", { count: p.video_heads ?? 1 }));
  }
  if (p.graphics !== DEFAULT_HARDWARE.graphics) {
    out.push(translate(locale, "coreUi.hardware.ovGraphics", { value: p.graphics }));
  }
  if (!p.balloon) out.push(translate(locale, "coreUi.hardware.ovBalloonOff"));
  if (p.rng) out.push(translate(locale, "coreUi.hardware.ovRngEnabled"));
  if (p.sound !== "none") out.push(translate(locale, "coreUi.hardware.ovSound", { value: p.sound }));
  if ((p.input_devices?.length ?? 0) > 0) {
    out.push(translate(locale, "coreUi.hardware.ovInputDevs", { count: p.input_devices?.length ?? 0 }));
  }
  if (p.tpm !== "none") out.push(translate(locale, "coreUi.hardware.ovTpm"));
  if (p.watchdog !== "none") out.push(translate(locale, "coreUi.hardware.ovWatchdog", { value: p.watchdog }));
  if (p.panic !== "none") out.push(translate(locale, "coreUi.hardware.ovPanic", { value: p.panic }));
  return out;
}
