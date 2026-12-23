"use client"

import * as React from "react"
import * as SheetPrimitive from "@radix-ui/react-dialog"
import { Maximize2, Minimize2, XIcon } from "lucide-react"

import { cn } from "@/lib/utils"
import { useWorkspaceLayout } from "@/components/virtbyte/workspace-layout"

function Sheet({ ...props }: React.ComponentProps<typeof SheetPrimitive.Root>) {
  return <SheetPrimitive.Root data-slot="sheet" {...props} />
}

function SheetPortal({
  ...props
}: React.ComponentProps<typeof SheetPrimitive.Portal>) {
  return <SheetPrimitive.Portal data-slot="sheet-portal" {...props} />
}

function SheetOverlay({
  className,
  ...props
}: React.ComponentProps<typeof SheetPrimitive.Overlay>) {
  return (
    <SheetPrimitive.Overlay
      data-slot="sheet-overlay"
      className={cn(
        "data-[state=open]:animate-in data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:fade-in-0 fixed inset-0 z-50 bg-[#0d171c]/65",
        className
      )}
      {...props}
    />
  )
}

function SheetContent({
  className,
  children,
  side = "right",
  expandable,
  ...props
}: React.ComponentProps<typeof SheetPrimitive.Content> & {
  side?: "top" | "right" | "bottom" | "left"
  expandable?: boolean
}) {
  const canExpand = expandable ?? side === "right"
  const [maximized, setMaximized] = React.useState(false)
  const { maximizedLeftClass } = useWorkspaceLayout()

  return (
    <SheetPortal>
      <SheetOverlay className={maximized ? cn("top-14 left-0", maximizedLeftClass) : undefined} />
      <SheetPrimitive.Content
        data-slot="sheet-content"
        data-window-expandable={canExpand ? "" : undefined}
        className={cn(
          "bg-background data-[state=open]:animate-in data-[state=closed]:animate-out vb-window-frame fixed z-50 flex flex-col gap-2 transition ease-in-out data-[state=closed]:duration-200 data-[state=open]:duration-250",
          side === "right" &&
            "data-[state=closed]:slide-out-to-right data-[state=open]:slide-in-from-right inset-y-0 right-0 h-full w-3/4 border-l sm:max-w-sm",
          side === "left" &&
            "data-[state=closed]:slide-out-to-left data-[state=open]:slide-in-from-left inset-y-0 left-0 h-full w-3/4 border-r sm:max-w-sm",
          side === "top" &&
            "data-[state=closed]:slide-out-to-top data-[state=open]:slide-in-from-top inset-x-0 top-0 h-auto border-b",
          side === "bottom" &&
            "data-[state=closed]:slide-out-to-bottom data-[state=open]:slide-in-from-bottom inset-x-0 bottom-0 h-auto border-t",
          className,
          canExpand &&
            maximized &&
            cn(
              "inset-y-auto top-14 right-0 bottom-0 left-0 h-[calc(100dvh-3.5rem)] w-auto max-w-none sm:max-w-none border-t",
              maximizedLeftClass
            )
        )}
        {...props}
      >
        {children}
        {canExpand ? (
          <button
            type="button"
            onClick={() => setMaximized((prev) => !prev)}
            aria-label={maximized ? "Restore panel width" : "Expand panel up to sidebar"}
            title={maximized ? "Restore panel" : "Maximize to workspace"}
            className="vb-window-control absolute top-3 right-12 z-10"
          >
            {maximized ? <Minimize2 className="size-4" /> : <Maximize2 className="size-4" />}
          </button>
        ) : null}
        <SheetPrimitive.Close className="vb-window-control absolute top-3 right-3 z-10 disabled:pointer-events-none">
          <XIcon className="size-4" />
          <span className="sr-only">Close</span>
        </SheetPrimitive.Close>
      </SheetPrimitive.Content>
    </SheetPortal>
  )
}

function SheetHeader({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="sheet-header"
      data-vb-shell=""
      className={cn("vb-window-header flex shrink-0 flex-col gap-1 px-5 py-4 pr-16 text-left", className)}
      {...props}
    />
  )
}

function SheetTitle({
  className,
  ...props
}: React.ComponentProps<typeof SheetPrimitive.Title>) {
  return (
    <SheetPrimitive.Title
      data-slot="sheet-title"
      className={cn("text-foreground text-base font-semibold leading-snug tracking-tight", className)}
      {...props}
    />
  )
}

function SheetDescription({
  className,
  ...props
}: React.ComponentProps<typeof SheetPrimitive.Description>) {
  return (
    <SheetPrimitive.Description
      data-slot="sheet-description"
      className={cn("text-muted-foreground text-xs leading-relaxed", className)}
      {...props}
    />
  )
}

export {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
  SheetDescription,
}
