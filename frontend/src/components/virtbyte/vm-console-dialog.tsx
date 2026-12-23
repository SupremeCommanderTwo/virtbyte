"use client";

import * as React from "react";
import type RFB from "@novnc/novnc";
import { ClipboardPaste, Copy, Eraser, Maximize2, Minimize2, Monitor, PowerOff, Terminal } from "lucide-react";
import type { ConsoleProtocol, ManagedVm } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useToast } from "@/hooks/use-toast";
import { isReachable } from "@/lib/vm";
import { useConsoleGrant } from "@/queries/console";
import type { MessageKey } from "@/lib/i18n";
import { BrowserIsoControl } from "./browser-iso";
import { VmIsoPicker } from "./vm-iso-picker";
import { VmPowerControls } from "./vm-power-controls";
import { VmVirtualKeyboard } from "./vm-virtual-keyboard";
import { useI18n } from "./i18n-provider";
import { StatusBadge } from "./status-badge";
import { VmSerialTerminal, type SerialTerminalHandle } from "./vm-serial-terminal";

type Phase = "idle" | "asking" | "connecting" | "connected" | "closed";

const PHASE_LABEL_KEY: Record<Phase, MessageKey> = {
  idle: "coreUi.console.phaseIdle",
  asking: "coreUi.console.phaseAsking",
  connecting: "coreUi.console.phaseConnecting",
  connected: "coreUi.console.phaseConnected",
  closed: "coreUi.console.phaseClosed",
};

export function VmConsoleDialog({
  projectId,
  vm,
  admin,
  canOperate,
  canForce,
  open,
  onOpenChange,
}: {
  projectId: string;
  vm: ManagedVm | null;
  admin: boolean;
  canOperate: boolean;
  canForce: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const frameRef = React.useRef<HTMLDivElement>(null);
  const screenRef = React.useRef<HTMLDivElement>(null);
  const serialTermRef = React.useRef<SerialTerminalHandle | null>(null);
  const rfbRef = React.useRef<RFB | null>(null);
  const wsRef = React.useRef<WebSocket | null>(null);
  const connectionAttempt = React.useRef(0);
  const reachable = Boolean(vm && isReachable(vm));
  const [phase, setPhase] = React.useState<Phase>("idle");
  const [problem, setProblem] = React.useState<string | null>(null);
  const [protocol, setProtocol] = React.useState<ConsoleProtocol>("vnc");
  const [scaleToFit, setScaleToFit] = React.useState(true);
  const [fullscreen, setFullscreen] = React.useState(false);
  const [clipboardText, setClipboardText] = React.useState("");
  const [serialCmd, setSerialCmd] = React.useState("");
  const scaleToFitRef = React.useRef(scaleToFit);
  const grant = useConsoleGrant(projectId, vm?.id ?? "");

  React.useEffect(() => {
    scaleToFitRef.current = scaleToFit;
  }, [scaleToFit]);

  React.useEffect(() => {
    return () => {
      connectionAttempt.current += 1;
      rfbRef.current?.disconnect();
      rfbRef.current = null;
      wsRef.current?.close();
      wsRef.current = null;
    };
  }, []);

  const handleOpenChange = (nextOpen: boolean) => {
    if (!nextOpen) {
      connectionAttempt.current += 1;
      rfbRef.current?.disconnect();
      rfbRef.current = null;
      wsRef.current?.close();
      wsRef.current = null;
      setPhase("idle");
      setProblem(null);
    }
    onOpenChange(nextOpen);
  };

  React.useEffect(() => {
    if (rfbRef.current) rfbRef.current.scaleViewport = scaleToFit;
  }, [scaleToFit]);

  React.useEffect(() => {
    const sync = () => setFullscreen(document.fullscreenElement === frameRef.current);
    document.addEventListener("fullscreenchange", sync);
    return () => document.removeEventListener("fullscreenchange", sync);
  }, []);

  const connect = () => {
    if (!vm || !reachable) return;
    const attempt = ++connectionAttempt.current;
    rfbRef.current?.disconnect();
    rfbRef.current = null;
    wsRef.current?.close();
    wsRef.current = null;
    setProblem(null);
    setPhase("asking");
    grant.mutate(protocol, {
      onSuccess: async ({ stream_path, protocol: grantedProto }) => {
        if (attempt !== connectionAttempt.current) return;
        setPhase("connecting");
        const scheme = window.location.protocol === "https:" ? "wss" : "ws";
        const url = `${scheme}://${window.location.host}${stream_path}`;

        if (grantedProto === "serial") {
          serialTermRef.current?.clear();
          const ws = new WebSocket(url, ["binary"]);
          ws.binaryType = "arraybuffer";
          ws.onopen = () => {
            if (attempt !== connectionAttempt.current) return;
            setPhase("connected");
            serialTermRef.current?.focus();
          };
          ws.onmessage = (ev) => {
            if (attempt !== connectionAttempt.current) return;
            const data =
              typeof ev.data === "string" ? ev.data : new Uint8Array(ev.data as ArrayBuffer);
            serialTermRef.current?.write(data);
          };
          ws.onclose = () => { if (attempt === connectionAttempt.current) setPhase("closed"); };
          ws.onerror = () => {
            if (attempt !== connectionAttempt.current) return;
            setProblem(t("coreUi.console.serialFailed"));
            setPhase("closed");
          };
          wsRef.current = ws;
          return;
        }

        let rfb: RFB;
        try {
          const { default: RfbClient } = await import("@novnc/novnc");
          if (!screenRef.current || attempt !== connectionAttempt.current) return;
          screenRef.current.replaceChildren();
          rfb = new RfbClient(screenRef.current, url, { wsProtocols: ["binary"] });
        } catch (error) {
          if (attempt !== connectionAttempt.current) return;
          setProblem(error instanceof Error ? error.message : t("coreUi.console.unexpectedDisconnect"));
          setPhase("closed");
          return;
        }
        rfb.scaleViewport = scaleToFitRef.current;
        rfb.resizeSession = false;
        const syncScale = () => {
          window.requestAnimationFrame(() => {
            if (rfbRef.current === rfb) {
              rfb.scaleViewport = scaleToFitRef.current;
            }
          });
        };
        rfb.addEventListener("connect", () => {
          if (attempt !== connectionAttempt.current) return;
          setPhase("connected");
          syncScale();
        });
        rfb.addEventListener("desktopname", syncScale);
        rfb.addEventListener("disconnect", (event) => {
          if (attempt !== connectionAttempt.current) return;
          setPhase("closed");
          if (!event.detail.clean) setProblem(t("coreUi.console.unexpectedDisconnect"));
        });
        rfb.addEventListener("securityfailure", (event) => {
          if (attempt === connectionAttempt.current) setProblem(event.detail.reason);
        });
        rfbRef.current = rfb;
      },
      onError: (error) => {
        if (attempt !== connectionAttempt.current) return;
        setProblem(error.message);
        setPhase("closed");
      },
    });
  };

  const disconnect = React.useCallback(() => {
    connectionAttempt.current += 1;
    rfbRef.current?.disconnect();
    rfbRef.current = null;
    wsRef.current?.close();
    wsRef.current = null;
    setPhase("closed");
  }, []);

  const toggleFullscreen = async () => {
    if (!frameRef.current) return;
    if (document.fullscreenElement === frameRef.current) {
      await document.exitFullscreen();
    } else {
      await frameRef.current.requestFullscreen();
    }
  };

  const sendClipboard = (event: React.FormEvent) => {
    event.preventDefault();
    if (phase !== "connected" || !clipboardText) return;
    rfbRef.current?.clipboardPasteFrom(clipboardText);
    setClipboardText("");
  };

  const sendSerialBytes = React.useCallback((text: string) => {
    if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) return;
    wsRef.current.send(new TextEncoder().encode(text));
  }, []);

  const sendSerial = (event: React.FormEvent) => {
    event.preventDefault();
    if (!wsRef.current || phase !== "connected") return;
    sendSerialBytes(serialCmd + "\n");
    setSerialCmd("");
    serialTermRef.current?.focus();
  };

  const copySerialSelection = async () => {
    const selected = serialTermRef.current?.getSelection() ?? "";
    if (!selected) return;
    await navigator.clipboard.writeText(selected);
    toast({ title: t("coreUi.console.serialCopied") });
  };

  const pasteToSerial = async () => {
    if (phase !== "connected") return;
    const text = await navigator.clipboard.readText();
    if (text) {
      sendSerialBytes(text);
      serialTermRef.current?.focus();
    }
  };

  const live = phase === "connecting" || phase === "connected";

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent expandable className="sm:max-w-5xl flex flex-col gap-3">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            {protocol === "serial" ? (
              <Terminal className="size-4 text-primary" aria-hidden="true" />
            ) : (
              <Monitor className="size-4 text-primary" aria-hidden="true" />
            )}
            {t("coreUi.console.title", { protocol: protocol.toUpperCase(), name: vm?.display_name ?? "" })}
          </DialogTitle>
          <DialogDescription>
            {t("coreUi.console.description", { host: vm?.node_name ?? "" })}
          </DialogDescription>
        </DialogHeader>

        {vm && <div className="flex flex-wrap items-center gap-2">
          <StatusBadge status={vm.observed_state ?? "unknown"} />
          <VmPowerControls projectId={projectId} vm={vm} canOperate={canOperate} canForce={canForce} showStart />
        </div>}
        {vm && admin && <div className="space-y-2 rounded-md border p-3">
          <div className="text-sm font-medium">{t("vmOps.storage.cdromTitle")}</div>
          <VmIsoPicker key={vm.id} projectId={projectId} vm={vm} />
          <BrowserIsoControl projectId={projectId} vm={vm} admin={admin} />
        </div>}

        {problem ? (
          <p className="rounded-lg border border-destructive/30 bg-destructive/10 px-3 py-2 text-sm text-destructive" role="alert">
            {problem}
          </p>
        ) : null}

        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <StatusBadge status={phase === "connected" ? "running" : phase === "connecting" || phase === "asking" ? "paused" : "stopped"} />
            <span className="text-sm text-muted-foreground">{t(PHASE_LABEL_KEY[phase])}</span>
            <Select value={protocol} onValueChange={(v) => setProtocol(v as ConsoleProtocol)} disabled={live || !reachable}>
              <SelectTrigger aria-label={t("coreUi.console.protocolLabel")} className="h-8 w-32 text-xs">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="vnc">{t("coreUi.console.protoVnc")}</SelectItem>
                <SelectItem value="spice" disabled>{t("coreUi.console.protoSpice")}</SelectItem>
                <SelectItem value="serial">{t("coreUi.console.protoSerial")}</SelectItem>
              </SelectContent>
            </Select>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {!live ? (
              <Button size="sm" onClick={connect} disabled={phase === "asking" || !reachable}>
                {t("coreUi.console.connect", { protocol: protocol.toUpperCase() })}
              </Button>
            ) : (
              <Button size="sm" variant="destructive" onClick={disconnect}>
                <PowerOff className="size-3.5" aria-hidden="true" />
                {t("coreUi.console.disconnect")}
              </Button>
            )}
            {protocol === "vnc" && <>
              <Button size="sm" variant="outline" disabled={phase !== "connected"} onClick={() => rfbRef.current?.sendCtrlAltDel()}>{t("coreUi.console.sendCtrlAltDel")}</Button>
              <VmVirtualKeyboard client={rfbRef} enabled={phase === "connected"} />
            </>}
            {protocol !== "serial" ? (
              <Button size="sm" variant="outline" onClick={() => setScaleToFit((value) => !value)}>
                {scaleToFit ? t("coreUi.console.actualSize") : t("coreUi.console.fitScreen")}
              </Button>
            ) : (
              <>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={phase !== "connected"}
                  onClick={() => sendSerialBytes("\x03")}
                >
                  {t("coreUi.console.sendCtrlC")}
                </Button>
                <Button size="sm" variant="outline" onClick={() => void copySerialSelection()}>
                  <Copy className="size-3.5" aria-hidden="true" />
                  {t("coreUi.console.copySelection")}
                </Button>
                <Button size="sm" variant="outline" disabled={phase !== "connected"} onClick={() => void pasteToSerial()}>
                  <ClipboardPaste className="size-3.5" aria-hidden="true" />
                  {t("coreUi.console.pasteSerial")}
                </Button>
                <Button size="sm" variant="outline" onClick={() => serialTermRef.current?.clear()}>
                  <Eraser className="size-3.5" aria-hidden="true" />
                  {t("coreUi.console.clearSerial")}
                </Button>
              </>
            )}
            <Button size="sm" variant="outline" onClick={toggleFullscreen}>
              {fullscreen ? <Minimize2 className="size-3.5" aria-hidden="true" /> : <Maximize2 className="size-3.5" aria-hidden="true" />}
              {fullscreen ? t("coreUi.console.exitFullscreen") : t("coreUi.console.fullscreen")}
            </Button>
          </div>
        </div>

        <div ref={frameRef} className="relative flex min-h-[min(480px,62dvh)] w-full flex-1 flex-col overflow-hidden rounded-md border border-sidebar-border bg-black">
          {!reachable && !live && phase !== "asking" ? <div className="flex flex-1 items-center justify-center p-8 text-center text-sm text-white/70">{t("coreUi.console.guestUnavailable")}</div> : protocol === "serial" ? (
            <VmSerialTerminal
              terminalRef={serialTermRef}
              onData={sendSerialBytes}
              placeholder={t("coreUi.console.serialPlaceholder")}
            />
          ) : (
            <div ref={screenRef} className="absolute inset-0" />
          )}
        </div>

        {protocol === "serial" ? (
          <form onSubmit={sendSerial} className="flex items-center gap-2">
            <Input
              value={serialCmd}
              onChange={(e) => setSerialCmd(e.target.value)}
              placeholder={t("coreUi.console.serialCmdPlaceholder")}
              disabled={phase !== "connected"}
              className="font-mono text-xs"
            />
            <Button type="submit" size="sm" variant="outline" disabled={phase !== "connected"}>
              {t("coreUi.console.sendLine")}
            </Button>
          </form>
        ) : (
          <form onSubmit={sendClipboard} className="flex items-center gap-2">
            <Input
              value={clipboardText}
              onChange={(event) => setClipboardText(event.target.value)}
              placeholder={t("coreUi.console.clipboardPlaceholder")}
              disabled={phase !== "connected"}
            />
            <Button type="submit" size="sm" variant="outline" disabled={phase !== "connected" || !clipboardText}>
              <ClipboardPaste className="size-3.5" aria-hidden="true" />
              {t("coreUi.console.sendClipboard")}
            </Button>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}
