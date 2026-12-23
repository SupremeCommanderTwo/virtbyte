"use client";

import * as React from "react";
import { Check, ChevronDown } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Command, CommandInput, CommandItem, CommandList } from "@/components/ui/command";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { cn } from "@/lib/utils";
import { useI18n } from "./i18n-provider";

const RESULT_PAGE_SIZE = 100;

interface ResourceOption {
  value: string;
  label: string;
  disabled?: boolean;
  filters?: Record<string, string>;
  keywords?: string[];
}

interface ResourceSelectProps {
  value: string;
  onValueChange: (value: string) => void;
  options: readonly (ResourceOption | null)[];
  title?: string;
  placeholder?: string;
  disabled?: boolean;
  id?: string;
  className?: string;
  "aria-label"?: string;
}

export function ResourceSelect({
  value,
  onValueChange,
  options,
  title,
  placeholder,
  disabled,
  id,
  className,
  "aria-label": ariaLabel,
}: ResourceSelectProps) {
  const { t } = useI18n();
  const dialogId = React.useId();
  const [open, setOpen] = React.useState(false);
  const choices = options.filter((option): option is ResourceOption => option !== null);
  const selected = choices.find((option) => option.value === value);
  const heading = title ?? ariaLabel ?? placeholder ?? t("common.selectResource");

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <button
          type="button"
          role="combobox"
          aria-label={ariaLabel ?? title ?? placeholder}
          aria-haspopup="dialog"
          aria-expanded={open}
          aria-controls={dialogId}
          id={id}
          disabled={disabled}
          data-slot="select-trigger"
          data-placeholder={selected == null ? "" : undefined}
          className={cn(
            "border-input bg-background hover:border-foreground/25 dark:bg-input/30 dark:hover:bg-input/50 focus-visible:border-ring focus-visible:ring-ring/70 flex h-9 w-full min-w-0 items-center justify-between gap-2 rounded-md border px-3 py-2 text-sm outline-none focus-visible:ring-[3px] disabled:cursor-not-allowed disabled:opacity-50 data-[placeholder]:text-muted-foreground",
            className,
          )}
        >
          <span className="min-w-0 truncate">{selected?.label ?? placeholder ?? t("common.selectResource")}</span>
          <ChevronDown className="size-4 shrink-0 text-muted-foreground opacity-70" aria-hidden="true" />
        </button>
      </DialogTrigger>
      <DialogContent id={dialogId} className="gap-3 sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{heading}</DialogTitle>
          <DialogDescription className="sr-only">{t("common.searchResources")}</DialogDescription>
        </DialogHeader>
        <ResourcePickerContent
          choices={choices}
          value={value}
          onSelect={(next) => {
            setOpen(false);
            onValueChange(next);
          }}
        />
      </DialogContent>
    </Dialog>
  );
}

function ResourcePickerContent({
  choices,
  value,
  onSelect,
}: {
  choices: ResourceOption[];
  value: string;
  onSelect: (value: string) => void;
}) {
  const { t } = useI18n();
  const [search, setSearch] = React.useState("");
  const [filters, setFilters] = React.useState<Record<string, string>>({});
  const [availableOnly, setAvailableOnly] = React.useState(false);
  const [limit, setLimit] = React.useState(RESULT_PAGE_SIZE);
  const hasUnavailable = choices.some((option) => option.disabled);
  const facets = new Map<string, Set<string>>();
  for (const option of choices) {
    for (const [name, item] of Object.entries(option.filters ?? {})) {
      if (!item) continue;
      const items = facets.get(name) ?? new Set<string>();
      items.add(item);
      facets.set(name, items);
    }
  }
  const terms = search.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
  const visible = choices.filter((option) => {
    if (availableOnly && option.disabled) return false;
    if (Object.entries(filters).some(([name, item]) => item && option.filters?.[name] !== item)) return false;
    const text = [option.label, option.value, ...Object.values(option.filters ?? {}), ...(option.keywords ?? [])]
      .join(" ")
      .toLocaleLowerCase();
    return terms.every((term) => text.includes(term));
  });

  return (
    <>
      {(facets.size > 0 || hasUnavailable) && (
        <div className="flex flex-wrap items-end gap-3">
          {[...facets].map(([name, items]) => (
            <label key={name} className="flex min-w-32 flex-1 flex-col gap-1 text-xs font-medium text-muted-foreground">
              {name}
              <select
                className="border-input bg-background text-foreground h-9 rounded-md border px-2 text-sm"
                aria-label={name}
                value={filters[name] ?? ""}
                onChange={(event) => {
                  setFilters((current) => ({ ...current, [name]: event.target.value }));
                  setLimit(RESULT_PAGE_SIZE);
                }}
              >
                <option value="">{t("common.all")}</option>
                {[...items].sort((a, b) => a.localeCompare(b)).map((item) => (
                  <option key={item} value={item}>{item}</option>
                ))}
              </select>
            </label>
          ))}
          {hasUnavailable && (
            <label className="flex h-9 items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={availableOnly}
                onChange={(event) => {
                  setAvailableOnly(event.target.checked);
                  setLimit(RESULT_PAGE_SIZE);
                }}
              />
              {t("common.availableOnly")}
            </label>
          )}
        </div>
      )}
      <Command shouldFilter={false} className="rounded-md border bg-card">
        <CommandInput
          autoFocus
          aria-label={t("common.searchResources")}
          value={search}
          onValueChange={(next) => {
            setSearch(next);
            setLimit(RESULT_PAGE_SIZE);
          }}
          placeholder={t("common.searchResources")}
        />
        <CommandList className="scrollbar-slim max-h-[min(50dvh,26rem)] p-0">
          {visible.length === 0 && (
            <p className="py-8 text-center text-sm text-muted-foreground" role="status">{t("common.noResults")}</p>
          )}
          {visible.slice(0, limit).map((option) => (
            <CommandItem
              key={option.value}
              value={option.value}
              aria-label={option.label}
              aria-description={[option.value, ...Object.values(option.filters ?? {})].join(" · ")}
              disabled={option.disabled}
              className="items-start gap-3 rounded-none border-b border-border/70 px-3 py-2.5 last:border-0 data-[selected=true]:bg-accent"
              onSelect={() => onSelect(option.value)}
            >
              <Check className={cn("mt-0.5 size-4 shrink-0", value !== option.value && "invisible")} aria-hidden="true" />
              <span className="min-w-0 flex-1">
                <span className="block break-words font-medium">{option.label}</span>
                {option.filters && (
                  <span className="mt-0.5 block text-xs text-muted-foreground">{Object.values(option.filters).join(" · ")}</span>
                )}
                {/^[0-9a-f]{8}-[0-9a-f-]{27}$/i.test(option.value) && (
                  <span className="mt-0.5 block break-all font-mono text-[11px] text-muted-foreground">{option.value}</span>
                )}
              </span>
            </CommandItem>
          ))}
        </CommandList>
      </Command>
      <div className="vb-window-footer flex items-center justify-between gap-2 border-t border-border pt-3">
        <span className="text-xs tabular-nums text-muted-foreground" aria-live="polite">
          {visible.length} / {choices.length}
        </span>
        {visible.length > limit && (
          <Button type="button" size="sm" variant="outline" onClick={() => setLimit((current) => current + RESULT_PAGE_SIZE)}>
            {t("common.loadMore")}
          </Button>
        )}
      </div>
    </>
  );
}
