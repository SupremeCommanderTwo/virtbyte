"use client"

import * as React from "react"
import * as DialogPrimitive from "@radix-ui/react-dialog"
import { Maximize2, Minimize2, XIcon } from "lucide-react"

import { cn } from "@/lib/utils"
import { useWorkspaceLayout } from "@/components/virtbyte/workspace-layout"

function Dialog({
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Root>) {
  return <DialogPrimitive.Root data-slot="dialog" {...props} />
}

function DialogTrigger({
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Trigger>) {
  return <DialogPrimitive.Trigger data-slot="dialog-trigger" {...props} />
}

function DialogPortal({
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Portal>) {
  return <DialogPrimitive.Portal data-slot="dialog-portal" {...props} />
}

function DialogOverlay({
  className,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Overlay>) {
  return (
    <DialogPrimitive.Overlay
      data-slot="dialog-overlay"
      className={cn(
        "data-[state=open]:animate-in data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:fade-in-0 fixed inset-0 z-50 bg-[#0d171c]/65",
        className
      )}
      {...props}
    />
  )
}

function DialogContent({
  className,
  children,
  showCloseButton = true,
  expandable = false,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Content> & {
  showCloseButton?: boolean
  expandable?: boolean
}) {
  const [maximized, setMaximized] = React.useState(false)
  const { maximizedLeftClass } = useWorkspaceLayout()

  return (
    <DialogPortal data-slot="dialog-portal">
      <DialogOverlay className={expandable && maximized ? cn("top-14 left-0", maximizedLeftClass) : undefined} />
      <DialogPrimitive.Content
        data-slot="dialog-content"
        data-window-expandable={expandable ? "" : undefined}
        className={cn(
          "bg-popover text-popover-foreground data-[state=open]:animate-in data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:fade-in-0 data-[state=closed]:slide-out-to-top-2 data-[state=open]:slide-in-from-top-2 vb-window-frame scrollbar-slim fixed top-[50%] left-[50%] z-50 grid max-h-[calc(100dvh-1rem)] w-full max-w-[calc(100%-1rem)] translate-x-[-50%] translate-y-[-50%] grid-cols-[minmax(0,1fr)] gap-5 overflow-y-auto rounded-sm border border-sidebar-border p-5 duration-150 sm:max-h-[calc(100dvh-2rem)] sm:max-w-lg",
          className,
          expandable &&
            maximized &&
            cn(
              "top-14 right-0 bottom-0 left-0 h-[calc(100dvh-3.5rem)] max-h-none w-auto max-w-none translate-x-0 translate-y-0 rounded-none border-0 border-t border-l sm:max-w-none sm:max-h-none",
              maximizedLeftClass
            )
        )}
        {...props}
      >
        {children}
        {expandable ? (
          <button
            type="button"
            onClick={() => setMaximized((prev) => !prev)}
            aria-label={maximized ? "Restore dialog size" : "Expand dialog up to sidebar"}
            title={maximized ? "Restore window" : "Maximize to workspace"}
            className="vb-window-control absolute top-3 right-12 z-10 disabled:pointer-events-none"
          >
            {maximized ? <Minimize2 className="size-4" /> : <Maximize2 className="size-4" />}
          </button>
        ) : null}
        {showCloseButton && (
          <DialogPrimitive.Close
            data-slot="dialog-close"
            className="vb-window-control absolute top-3 right-3 z-10 disabled:pointer-events-none [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4"
          >
            <XIcon />
            <span className="sr-only">Close</span>
          </DialogPrimitive.Close>
        )}
      </DialogPrimitive.Content>
    </DialogPortal>
  )
}

function DialogHeader({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="dialog-header"
      data-vb-shell=""
      className={cn("vb-window-header flex min-w-0 flex-col gap-1 px-5 py-4 pr-16 text-left", className)}
      {...props}
    />
  )
}

function DialogFooter({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="dialog-footer"
      className={cn(
        "vb-window-footer flex flex-col-reverse gap-2 border-t border-border pt-3 sm:flex-row sm:justify-end",
        className
      )}
      {...props}
    />
  )
}

function DialogTitle({
  className,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Title>) {
  return (
    <DialogPrimitive.Title
      data-slot="dialog-title"
      className={cn("text-base leading-snug font-semibold tracking-tight", className)}
      {...props}
    />
  )
}

function DialogDescription({
  className,
  ...props
}: React.ComponentProps<typeof DialogPrimitive.Description>) {
  return (
    <DialogPrimitive.Description
      data-slot="dialog-description"
      className={cn("text-muted-foreground text-xs leading-relaxed", className)}
      {...props}
    />
  )
}

export {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
}
