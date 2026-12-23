"use client";

import * as React from "react";
import "@xterm/xterm/css/xterm.css";

export interface SerialTerminalHandle {
  write: (data: Uint8Array | string) => void;
  writeln: (line: string) => void;
  clear: () => void;
  focus: () => void;
  getSelection: () => string;
}

export function VmSerialTerminal({
  onData,
  placeholder,
  terminalRef,
}: {
  onData: (chunk: string) => void;
  placeholder?: string;
  terminalRef: React.RefObject<SerialTerminalHandle | null>;
}) {
  const hostRef = React.useRef<HTMLDivElement>(null);
  const onDataRef = React.useRef(onData);
  const placeholderRef = React.useRef(placeholder);

  React.useEffect(() => {
    onDataRef.current = onData;
  }, [onData]);

  React.useEffect(() => {
    let disposed = false;
    let observer: ResizeObserver | null = null;
    let termInstance: import("@xterm/xterm").Terminal | null = null;
    const pendingWrites: Array<Uint8Array | string> = [];

    terminalRef.current = {
      write: (data) => {
        if (termInstance && !disposed) {
          termInstance.write(data);
        } else {
          pendingWrites.push(data);
        }
      },
      writeln: (line) => {
        if (termInstance && !disposed) {
          termInstance.writeln(line);
        } else {
          pendingWrites.push(`${line}\r\n`);
        }
      },
      clear: () => {
        pendingWrites.length = 0;
        termInstance?.clear();
      },
      focus: () => termInstance?.focus(),
      getSelection: () => termInstance?.getSelection() ?? "",
    };

    const mount = async () => {
      if (!hostRef.current) return;
      const [{ Terminal }, { FitAddon }] = await Promise.all([
        import("@xterm/xterm"),
        import("@xterm/addon-fit"),
      ]);
      if (disposed || !hostRef.current) return;

      const term = new Terminal({
        cursorBlink: true,
        convertEol: false,
        fontFamily: "ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace",
        fontSize: 13,
        lineHeight: 1.3,
        scrollback: 5000,
        theme: {
          background: "#090d16",
          foreground: "#e2e8f0",
          cursor: "#34d399",
          selectionBackground: "#334155",
        },
      });
      const fitAddon = new FitAddon();
      term.loadAddon(fitAddon);
      term.open(hostRef.current);
      fitAddon.fit();

      if (placeholderRef.current) {
        term.writeln(`\x1b[2m${placeholderRef.current}\x1b[0m`);
      }
      for (const chunk of pendingWrites) {
        term.write(chunk);
      }
      pendingWrites.length = 0;

      term.onData((data) => onDataRef.current(data));
      termInstance = term;

      observer = new ResizeObserver(() => {
        window.requestAnimationFrame(() => {
          if (!disposed) fitAddon.fit();
        });
      });
      observer.observe(hostRef.current);
    };

    void mount();

    return () => {
      disposed = true;
      observer?.disconnect();
      termInstance?.dispose();
      terminalRef.current = null;
    };
  }, [terminalRef]);

  return (
    <div
      ref={hostRef}
      className="h-full min-h-[460px] w-full flex-1 overflow-hidden bg-[#090d16] p-2"
      onClick={() => terminalRef.current?.focus()}
    />
  );
}
