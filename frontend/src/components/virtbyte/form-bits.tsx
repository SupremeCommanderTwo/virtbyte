"use client";

import * as React from "react";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { cn } from "@/lib/utils";

interface FieldProps {
  label: string;
  hint?: string;
  error?: string;
  htmlFor?: string;
  required?: boolean;
  action?: React.ReactNode;
  className?: string;
  children: React.ReactNode;
}

/** Consistent labeled form control wrapper */
export function Field({
  label,
  hint,
  error,
  htmlFor,
  required,
  action,
  className,
  children,
}: FieldProps) {
  return (
    <div className={cn("space-y-1.5", className)}>
      <div className="flex items-center justify-between gap-2">
        <Label htmlFor={htmlFor} className="text-[13px] font-medium text-foreground/85">
          <span>
            {label}
            {required ? (
              <span className="ml-0.5 text-destructive" aria-hidden="true">
                *
              </span>
            ) : null}
          </span>
        </Label>
        {action ? <div className="shrink-0">{action}</div> : null}
      </div>
      {children}
      {error ? (
        <p
          id={htmlFor ? `${htmlFor}-error` : undefined}
          role="alert"
          className="text-xs leading-relaxed text-destructive"
        >
          {error}
        </p>
      ) : hint ? (
        <p className="text-xs leading-relaxed text-muted-foreground">{hint}</p>
      ) : null}
    </div>
  );
}

interface UnitInputProps extends Omit<React.ComponentProps<typeof Input>, "className"> {
  unit: string;
  className?: string;
  inputClassName?: string;
}

/** Numeric input with the unit rendered as an inline suffix, aligned with the text */
export function UnitInput({ unit, className, inputClassName, ...props }: UnitInputProps) {
  return (
    <div data-slot="unit-input" className={cn("relative", className)}>
      <Input
        {...props}
        className={cn(
          "appearance-none pr-14 tabular-nums",
          "[&::-webkit-inner-spin-button]:hidden [&::-webkit-outer-spin-button]:hidden",
          inputClassName
        )}
      />
      <span
        aria-hidden="true"
        className="pointer-events-none absolute inset-y-0 right-3 flex items-center text-xs font-medium text-muted-foreground"
      >
        {unit}
      </span>
    </div>
  );
}

interface SliderInputProps {
  id?: string;
  value: number;
  onChange: (value: number) => void;
  min: number;
  max: number;
  step?: number;
  unit?: string;
  /** "log" spreads small values across the track — use for wide ranges like 32 MiB–256 GiB */
  scale?: "linear" | "log";
  /** Formats the min/max hints rendered under the track */
  format?: (value: number) => string;
  ariaLabel: string;
  className?: string;
}

const SLIDER_LOG_STEPS = 1000;

/** A numeric input with a range slider underneath — quick dragging plus precise typing */
export function SliderInput({
  id,
  value,
  onChange,
  min,
  max,
  step = 1,
  unit,
  scale = "linear",
  format,
  ariaLabel,
  className,
}: SliderInputProps) {
  const isLog = scale === "log";
  const clamp = (v: number) => Math.min(max, Math.max(min, v));
  const snap = (v: number) => Math.max(min, Math.round(v / step) * step);
  const toSlider = (v: number) => {
    if (!isLog) return clamp(v);
    const lo = Math.log(min);
    const hi = Math.log(max);
    return Math.round(((Math.log(clamp(v)) - lo) / (hi - lo)) * SLIDER_LOG_STEPS);
  };
  const fromSlider = (sliderValue: number) => {
    if (!isLog) return clamp(sliderValue);
    const lo = Math.log(min);
    const hi = Math.log(max);
    return clamp(snap(Math.exp((sliderValue / SLIDER_LOG_STEPS) * (hi - lo) + lo)));
  };

  const handleType = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (e.target.value === "") {
      onChange(min);
      return;
    }
    const n = Number(e.target.value);
    if (Number.isFinite(n)) onChange(n);
  };

  const numberControl = unit ? (
    <UnitInput
      id={id}
      type="number"
      min={min}
      max={max}
      step={step}
      value={value}
      onChange={handleType}
      unit={unit}
    />
  ) : (
    <Input
      id={id}
      type="number"
      min={min}
      max={max}
      step={step}
      value={value}
      onChange={handleType}
      className="tabular-nums"
    />
  );

  return (
    <div className={cn("flex flex-col gap-2", className)}>
      {numberControl}
      <div className="flex flex-col gap-1.5">
        <Slider
          min={isLog ? 0 : min}
          max={isLog ? SLIDER_LOG_STEPS : max}
          step={isLog ? 1 : step}
          value={[isLog ? toSlider(value) : clamp(value)]}
          onValueChange={(values) => {
            const next = values[0];
            if (next !== undefined) onChange(isLog ? fromSlider(next) : clamp(next));
          }}
          thumbAriaLabel={ariaLabel}
          className="w-full"
        />
        <div className="flex justify-between text-[11px] font-medium leading-none tabular-nums text-muted-foreground/80">
          <span>{format ? format(min) : min}</span>
          <span>{format ? format(max) : max}</span>
        </div>
      </div>
    </div>
  );
}

interface SegmentedControlProps<T extends string> {
  options: { value: T; label: string; disabled?: boolean }[];
  value: T;
  onChange: (value: T) => void;
  ariaLabel: string;
  className?: string;
}

/** Single-choice segmented control — all options visible, one tap to switch */
export function SegmentedControl<T extends string>({
  options,
  value,
  onChange,
  ariaLabel,
  className,
}: SegmentedControlProps<T>) {
  return (
    <ToggleGroup
      type="single"
      value={value}
      onValueChange={(next) => {
        if (next) onChange(next as T);
      }}
      aria-label={ariaLabel}
      className={cn(
        "flex w-full items-center gap-0.5 rounded-lg border border-input bg-muted/40 p-0.5 shadow-xs",
        className
      )}
    >
      {options.map((option) => (
        <ToggleGroupItem
          key={option.value}
          value={option.value}
          disabled={option.disabled}
          className="h-8 min-w-0 flex-1 rounded-md border-0 px-2.5 text-[13px] font-medium whitespace-nowrap text-muted-foreground shadow-none first:rounded-l-md last:rounded-r-md hover:bg-transparent hover:text-foreground data-[state=on]:bg-background data-[state=on]:font-semibold data-[state=on]:text-primary data-[state=on]:shadow-xs dark:data-[state=on]:bg-card"
        >
          {option.label}
        </ToggleGroupItem>
      ))}
    </ToggleGroup>
  );
}

interface PresetChipsProps {
  options: number[];
  value: number;
  onChange: (value: number) => void;
  format?: (value: number) => string;
}

/** Quick-select chips rendered directly under a numeric input */
export function PresetChips({ options, value, onChange, format }: PresetChipsProps) {
  return (
    <div className="flex flex-wrap gap-1.5" role="group">
      {options.map((option) => {
        const active = option === value;
        return (
          <button
            key={option}
            type="button"
            aria-pressed={active}
            onClick={() => onChange(option)}
            className={cn(
              "inline-flex h-7 cursor-pointer items-center rounded-full border px-2.5 text-xs font-medium leading-none transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring",
              active
                ? "border-primary/40 bg-primary/10 text-primary"
                : "border-border bg-card text-muted-foreground hover:bg-accent hover:text-foreground"
            )}
          >
            {format ? format(option) : option}
          </button>
        );
      })}
    </div>
  );
}

interface SwitchRowProps {
  id: string;
  label: string;
  description?: string;
  checked: boolean;
  onCheckedChange: (checked: boolean) => void;
  className?: string;
}

/** A labeled switch on a bordered row — the shared pattern for hardware options */
export function SwitchRow({
  id,
  label,
  description,
  checked,
  onCheckedChange,
  className,
}: SwitchRowProps) {
  return (
    <div
      className={cn(
        "flex items-center justify-between gap-4 rounded-lg border bg-muted/30 px-3.5 py-3",
        className
      )}
    >
      <div className="min-w-0">
        <Label htmlFor={id} className="text-sm font-normal leading-snug text-foreground">
          {label}
        </Label>
        {description ? (
          <p className="mt-0.5 text-xs leading-relaxed text-muted-foreground">{description}</p>
        ) : null}
      </div>
      <Switch id={id} checked={checked} onCheckedChange={onCheckedChange} />
    </div>
  );
}

interface CheckboxRowProps {
  id: string;
  label: string;
  checked: boolean;
  onCheckedChange: (checked: boolean) => void;
  className?: string;
}

/** An inline checkbox aligned with its label — the shared pattern for option rows */
export function CheckboxRow({
  id,
  label,
  checked,
  onCheckedChange,
  className,
}: CheckboxRowProps) {
  return (
    <div className={cn("flex items-center gap-2.5", className)}>
      <Checkbox id={id} checked={checked} onCheckedChange={(c) => onCheckedChange(c === true)} />
      <Label htmlFor={id} className="cursor-pointer text-sm font-normal text-foreground">
        {label}
      </Label>
    </div>
  );
}

interface ReviewRowProps {
  label: string;
  value: React.ReactNode;
  highlight?: boolean;
}

/** A label/value row inside the review summary */
export function ReviewRow({ label, value, highlight }: ReviewRowProps) {
  return (
    <div className="flex items-baseline justify-between gap-4 border-b border-border/60 py-2 last:border-b-0">
      <dt className="shrink-0 text-[13px] text-muted-foreground">{label}</dt>
      <dd
        className={cn(
          "text-right text-sm font-medium",
          highlight ? "text-primary" : "text-foreground"
        )}
      >
        {value}
      </dd>
    </div>
  );
}

interface ReviewGroupProps {
  title: string;
  children: React.ReactNode;
}

export function ReviewGroup({ title, children }: ReviewGroupProps) {
  return (
    <div className="rounded-lg border bg-muted/20 p-4">
      <p className="mb-1 text-[11px] font-semibold uppercase tracking-[0.1em] text-muted-foreground">
        {title}
      </p>
      <dl>{children}</dl>
    </div>
  );
}
