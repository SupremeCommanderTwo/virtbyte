"use client";

import * as React from "react";
import { Disc3, Upload } from "lucide-react";
import type { ManagedVm } from "@/api/types";
import { csrfHeaders, onAuthenticationRequired } from "@/api/client";
import { Button } from "@/components/ui/button";
import { useI18n } from "./i18n-provider";

const MAX_MEDIA_BYTES = 64 * 1024 ** 3;
const MAX_CHUNK = 1024 ** 2;

type MediaPhase = "connecting" | "staged" | "mounted" | "ejecting" | "error";
type MediaView = { name: string; phase: MediaPhase; detail?: string; sessionId?: string };
type MediaContextValue = {
  sessions: Record<string, MediaView>;
  mount: (projectId: string, vm: ManagedVm, file: File) => void;
  eject: (key: string) => void;
};

const MediaContext = React.createContext<MediaContextValue | null>(null);

function mediaKey(projectId: string, vmId: string): string {
  return `${projectId}/${vmId}`;
}

function socketUrl(projectId: string, vm: ManagedVm, file: File): string {
  const scheme = window.location.protocol === "https:" ? "wss" : "ws";
  const params = new URLSearchParams({ size_bytes: String(file.size), generation: String(vm.generation) });
  return `${scheme}://${window.location.host}/api/v1/projects/${encodeURIComponent(projectId)}/vms/${encodeURIComponent(vm.id)}/browser-iso?${params}`;
}

async function readRange(file: File, frame: ArrayBuffer): Promise<ArrayBuffer> {
  if (frame.byteLength !== 12) throw new Error("Invalid ISO range request");
  const view = new DataView(frame);
  const offset = Number(view.getBigUint64(0));
  const length = view.getUint32(8);
  if (!Number.isSafeInteger(offset) || offset < 0 || length < 1 || length > MAX_CHUNK || offset + length > file.size) {
    throw new Error("ISO range is outside the selected file");
  }
  return file.slice(offset, offset + length).arrayBuffer();
}

export function BrowserMediaProvider({ children }: { children: React.ReactNode }) {
  const sockets = React.useRef(new Map<string, { socket: WebSocket; ejecting: boolean }>());
  const [sessions, setSessions] = React.useState<Record<string, MediaView>>({});

  const closeAll = React.useCallback(() => {
    for (const session of sockets.current.values()) session.socket.close();
    sockets.current.clear();
    setSessions({});
  }, []);
  React.useEffect(() => {
    const unsubscribe = onAuthenticationRequired(closeAll);
    window.addEventListener("pagehide", closeAll);
    return () => {
      unsubscribe();
      window.removeEventListener("pagehide", closeAll);
      closeAll();
    };
  }, [closeAll]);

  function update(key: string, name: string, phase: MediaPhase, detail?: string, sessionId?: string) {
    setSessions((current) => ({ ...current, [key]: { name, phase, detail, sessionId } }));
  }

  function mount(projectId: string, vm: ManagedVm, file: File) {
    const key = mediaKey(projectId, vm.id);
    if (sockets.current.has(key)) return;
    if (file.size < 512 || file.size > MAX_MEDIA_BYTES || file.size % 512 !== 0) {
      update(key, file.name, "error", "Invalid ISO size");
      return;
    }

    const ws = new WebSocket(socketUrl(projectId, vm, file), ["binary"]);
    ws.binaryType = "arraybuffer";
    const connection = { socket: ws, ejecting: false };
    sockets.current.set(key, connection);
    update(key, file.name, "connecting");
    let reading = false;
    let failed = false;
    const fail = (detail?: string) => {
      if (sockets.current.get(key) !== connection) return;
      failed = true;
      update(key, file.name, "error", detail);
      ws.close();
    };
    ws.onopen = () => {
      const proof = csrfHeaders()["x-csrf-token"];
      if (proof) ws.send(proof);
      else fail();
    };
    ws.onmessage = async (event: MessageEvent<string | ArrayBuffer>) => {
      if (sockets.current.get(key) !== connection) return;
      try {
        if (typeof event.data === "string") {
          const status: unknown = JSON.parse(event.data);
          if (typeof status !== "object" || status === null || !("state" in status)) throw new Error("Invalid media status");
          if (status.state === "error") {
            fail("detail" in status && typeof status.detail === "string" ? status.detail : undefined);
          } else if (status.state === "staged" && "session_id" in status && typeof status.session_id === "string") {
            update(key, file.name, "staged", undefined, status.session_id);
          } else if (status.state === "mounted") {
            update(key, file.name, "mounted");
          } else {
            throw new Error("Invalid media status");
          }
          return;
        }
        if (!(event.data instanceof ArrayBuffer) || reading) throw new Error("Unexpected ISO read request");
        reading = true;
        const bytes = await readRange(file, event.data);
        if (ws.readyState === WebSocket.OPEN) {
          if (ws.bufferedAmount > MAX_CHUNK) throw new Error("ISO transfer buffer exceeded");
          ws.send(bytes);
        }
        reading = false;
      } catch (error) {
        fail(error instanceof Error ? error.message : undefined);
      }
    };
    ws.onerror = () => fail();
    ws.onclose = () => {
      if (sockets.current.get(key) !== connection) return;
      sockets.current.delete(key);
      if (connection.ejecting) {
        setSessions((current) => {
          const next = { ...current };
          delete next[key];
          return next;
        });
      } else if (!failed) {
        update(key, file.name, "error");
      }
    };
  }

  function eject(key: string) {
    const connection = sockets.current.get(key);
    if (connection) {
      connection.ejecting = true;
      setSessions((current) => ({ ...current, [key]: { ...current[key], phase: "ejecting" } }));
      connection.socket.close(1000);
    } else {
      setSessions((current) => {
        const next = { ...current };
        delete next[key];
        return next;
      });
    }
  }

  return <MediaContext.Provider value={{ sessions, mount, eject }}>{children}</MediaContext.Provider>;
}

export function useBrowserIsoActive(projectId: string, vmId: string): boolean {
  const media = React.useContext(MediaContext);
  const phase = media?.sessions[mediaKey(projectId, vmId)]?.phase;
  return phase !== undefined && phase !== "error";
}

export function useBrowserIsoSession(projectId: string) {
  const media = React.useContext(MediaContext);
  return (vmId: string) => media?.sessions[mediaKey(projectId, vmId)];
}

function mountUnavailableReason(vm: ManagedVm) {
  if (vm.origin !== "provisioned" || !vm.adopted) return "vmOps.storage.browserIsoNeedsManagedVm";
  if (vm.active_task_id) return "vmOps.storage.browserIsoTaskPending";
  if (vm.iso_image_id) return "vmOps.storage.browserIsoDiscInserted";
  if (vm.observed_state !== "running" && vm.observed_state !== "paused" && vm.observed_state !== "stopped") return "vmOps.storage.browserIsoNeedsRunningVm";
  return null;
}

export function BrowserIsoControl({ projectId, vm, admin }: { projectId: string; vm: ManagedVm; admin: boolean }) {
  const { t } = useI18n();
  const media = React.useContext(MediaContext);
  const fileInput = React.useRef<HTMLInputElement>(null);
  const key = mediaKey(projectId, vm.id);
  const current = media?.sessions[key];
  const hintId = React.useId();
  if (!admin || !media) return null;

  const active = current && current.phase !== "error";
  const unavailable = mountUnavailableReason(vm);
  return (
    <div className="space-y-2 border-t border-border pt-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2 text-sm font-medium">
          <Disc3 className="size-4 shrink-0 text-primary" aria-hidden="true" />
          <span>{t("vmOps.storage.browserIso")}</span>
        </div>
        <input ref={fileInput} type="file" accept=".iso,application/x-iso9660-image" className="sr-only" aria-label={t("vmOps.storage.mountBrowserIso")} tabIndex={-1} disabled={Boolean(unavailable) || Boolean(active)}
          onChange={(event) => {
            const file = event.target.files?.[0];
            if (file) media.mount(projectId, vm, file);
            event.target.value = "";
          }} />
        {active ? (
          <Button type="button" size="sm" variant="outline" disabled={current.phase === "ejecting"} onClick={() => media.eject(key)}>{t("vmOps.storage.ejectBrowserIso")}</Button>
        ) : (
          <Button type="button" size="sm" variant="outline" disabled={Boolean(unavailable)} aria-describedby={hintId} onClick={() => fileInput.current?.click()}>
            <Upload className="size-3.5" aria-hidden="true" />{t("vmOps.storage.mountBrowserIso")}
          </Button>
        )}
      </div>
      <p id={hintId} className="text-xs text-muted-foreground">{!active && unavailable ? t(unavailable) : t("vmOps.storage.browserIsoHint")}</p>
      {current ? <p className={current.phase === "error" ? "break-all text-xs text-destructive" : "break-all text-xs text-muted-foreground"} role={current.phase === "error" ? "alert" : "status"}>
        {current.name} · {current.phase === "staged" ? t("vmOps.storage.browserIsoStaged") : current.phase === "mounted" ? t("vmOps.storage.browserIsoMounted") : current.phase === "error" ? current.detail || t("vmOps.storage.browserIsoFailed") : t("common.loading")}
      </p> : null}
    </div>
  );
}
