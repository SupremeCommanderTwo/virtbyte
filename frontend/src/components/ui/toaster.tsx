"use client"

import * as React from "react"
import { AlertCircle, AlertTriangle, Check, CheckCircle2, Copy, Info } from "lucide-react"
import { useToast } from "@/hooks/use-toast"
import { copyText } from "@/lib/clipboard"
import {
  Toast,
  ToastClose,
  ToastDescription,
  ToastProvider,
  ToastTitle,
  ToastViewport,
} from "@/components/ui/toast"

const VARIANT_ICONS = {
  default: CheckCircle2,
  success: CheckCircle2,
  info: Info,
  warning: AlertTriangle,
  destructive: AlertCircle,
}

function VariantIcon({ variant }: { variant?: keyof typeof VARIANT_ICONS | null }) {
  const Icon = VARIANT_ICONS[variant ?? "default"]
  return (
    <span className="vb-toast-icon flex size-7 shrink-0 items-center justify-center rounded-sm">
      <Icon className="size-4" aria-hidden="true" />
    </span>
  )
}

function ToastCopyButton({ getText }: { getText: () => string }) {
  const [copied, setCopied] = React.useState(false)

  const handleCopy = async (e: React.MouseEvent<HTMLButtonElement>) => {
    e.stopPropagation()
    const ok = await copyText(getText())
    if (!ok) return
    setCopied(true)
    window.setTimeout(() => setCopied(false), 1500)
  }

  return (
    <button
      type="button"
      onPointerDown={(e) => e.stopPropagation()}
      onClick={handleCopy}
      aria-label={copied ? "Error copied" : "Copy error message"}
      title={copied ? "Copied" : "Copy error"}
      className="vb-toast-control inline-flex size-7 shrink-0 items-center justify-center transition-colors"
    >
      {copied ? (
        <Check className="size-3.5 text-[#79d6a0]" aria-hidden="true" />
      ) : (
        <Copy className="size-3.5" aria-hidden="true" />
      )}
    </button>
  )
}

function ToastEntry({
  title,
  description,
  action,
  variant,
  duration,
  ...props
}: React.ComponentPropsWithoutRef<typeof Toast> & {
  title?: React.ReactNode
  description?: React.ReactNode
  action?: React.ReactNode
}) {
  const contentRef = React.useRef<HTMLDivElement>(null)
  const isError = variant === "destructive"

  const readToastText = () => {
    const titleText = typeof title === "string" || typeof title === "number" ? String(title) : ""
    const descText =
      typeof description === "string" || typeof description === "number" ? String(description) : ""
    if (titleText || descText) {
      return [titleText, descText].filter(Boolean).join(": ")
    }
    return contentRef.current?.innerText?.trim() ?? ""
  }

  return (
    <Toast
      variant={variant}
      duration={duration ?? (isError ? 12000 : 4500)}
      {...props}
    >
      <div ref={contentRef}>
        <div className="vb-toast-header flex items-center gap-2.5 px-3 py-2.5">
          <VariantIcon variant={variant} />
          {title && <ToastTitle>{title}</ToastTitle>}
          <div className="ml-auto flex shrink-0 items-center gap-1.5">
            {isError && <ToastCopyButton getText={readToastText} />}
            <ToastClose />
          </div>
        </div>
        {(description || action) && (
          <div className="vb-toast-body space-y-3 px-3.5 py-3">
            {description && (
              <ToastDescription className="scrollbar-slim max-h-[min(36dvh,12rem)] overflow-y-auto">
                {description}
              </ToastDescription>
            )}
            {action && <div className="flex justify-end">{action}</div>}
          </div>
        )}
      </div>
    </Toast>
  )
}

export function Toaster() {
  const { toasts } = useToast()

  return (
    <ToastProvider duration={4500}>
      {toasts.map(({ id, ...toastProps }) => (
        <ToastEntry key={id} {...toastProps} />
      ))}
      <ToastViewport />
    </ToastProvider>
  )
}
