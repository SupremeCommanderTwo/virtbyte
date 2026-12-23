"use client";

import * as React from "react";
import type RFB from "@novnc/novnc";
import { Keyboard } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { useI18n } from "./i18n-provider";

type Key = { label: string; symbol: number; code: string };
const key = (label: string, symbol: number, code = label): Key => ({ label, symbol, code });
const MODIFIERS = [key("Ctrl", 0xffe3, "ControlLeft"), key("Alt", 0xffe9, "AltLeft"), key("Shift", 0xffe1, "ShiftLeft"), key("Meta", 0xffeb, "MetaLeft")];
const ROWS: Key[][] = [
  [key("Esc", 0xff1b, "Escape"), ...Array.from({ length: 12 }, (_, i) => key(`F${i + 1}`, 0xffbe + i))],
  [..."1234567890".split("").map((value) => key(value, value.charCodeAt(0), `Digit${value}`)), key("-", 45, "Minus"), key("=", 61, "Equal"), key("Backspace", 0xff08)],
  [key("Tab", 0xff09), ..."qwertyuiop".split("").map((value) => key(value.toUpperCase(), value.charCodeAt(0), `Key${value.toUpperCase()}`)), key("[", 91, "BracketLeft"), key("]", 93, "BracketRight")],
  [..."asdfghjkl".split("").map((value) => key(value.toUpperCase(), value.charCodeAt(0), `Key${value.toUpperCase()}`)), key(";", 59, "Semicolon"), key("'", 39, "Quote"), key("Enter", 0xff0d)],
  [..."zxcvbnm".split("").map((value) => key(value.toUpperCase(), value.charCodeAt(0), `Key${value.toUpperCase()}`)), key(",", 44, "Comma"), key(".", 46, "Period"), key("/", 47, "Slash"), key("\\", 92, "Backslash"), key("`", 96, "Backquote"), key("Space", 32)],
  [key("Insert", 0xff63), key("Delete", 0xffff), key("Home", 0xff50), key("End", 0xff57), key("PgUp", 0xff55, "PageUp"), key("PgDn", 0xff56, "PageDown"), key("←", 0xff51, "ArrowLeft"), key("↑", 0xff52, "ArrowUp"), key("↓", 0xff54, "ArrowDown"), key("→", 0xff53, "ArrowRight")],
];

export function VmVirtualKeyboard({ client, enabled }: { client: React.RefObject<RFB | null>; enabled: boolean }) {
  const { t } = useI18n();
  const [modifiers, setModifiers] = React.useState<string[]>([]);

  function send(selected: Key) {
    const rfb = client.current;
    if (!enabled || !rfb) return;
    const pressed = MODIFIERS.filter((modifier) => modifiers.includes(modifier.code));
    try {
      for (const modifier of pressed) rfb.sendKey(modifier.symbol, modifier.code, true);
      rfb.sendKey(selected.symbol, selected.code);
    } finally {
      for (const modifier of pressed.reverse()) rfb.sendKey(modifier.symbol, modifier.code, false);
      setModifiers([]);
    }
  }

  return <Dialog onOpenChange={(open) => { if (!open) setModifiers([]); }}>
    <DialogTrigger asChild>
      <Button size="sm" variant="outline" disabled={!enabled}><Keyboard className="size-3.5" aria-hidden="true" />{t("coreUi.console.virtualKeyboard")}</Button>
    </DialogTrigger>
    <DialogContent className="sm:max-w-3xl">
      <DialogHeader>
        <DialogTitle>{t("coreUi.console.virtualKeyboard")}</DialogTitle>
        <DialogDescription>{t("coreUi.console.keyboardHint")}</DialogDescription>
      </DialogHeader>
      <div className="space-y-2">
        <div className="flex flex-wrap gap-1.5">
          {MODIFIERS.map((modifier) => <Button key={modifier.code} size="sm" variant={modifiers.includes(modifier.code) ? "default" : "outline"} aria-pressed={modifiers.includes(modifier.code)} disabled={!enabled} onClick={() => setModifiers((current) => current.includes(modifier.code) ? current.filter((value) => value !== modifier.code) : [...current, modifier.code])}>{modifier.label}</Button>)}
        </div>
        {ROWS.map((row, index) => <div key={index} className="flex flex-wrap gap-1">{row.map((item) => <Button key={item.code} size="sm" variant="outline" disabled={!enabled} className="min-w-9 px-2 font-mono" onClick={() => send(item)}>{item.label}</Button>)}</div>)}
      </div>
    </DialogContent>
  </Dialog>;
}
