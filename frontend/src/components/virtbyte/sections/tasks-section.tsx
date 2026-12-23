"use client";

import * as React from "react";
import { ListChecks, Loader2, RotateCcw } from "lucide-react";
import type { ManagedVm, Task } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/hooks/use-toast";
import { useInfiniteTasks, useManagedVms, useRetryTask, useTask } from "@/queries/compute";
import { CopyButton } from "../copy-button";
import { QueryErrorState } from "@/components/virtbyte/query-error-state";
import { EmptyState } from "../empty-state";
import { Field, ReviewGroup, ReviewRow } from "../form-bits";
import { useI18n } from "../i18n-provider";
import { SectionHeader } from "../section-header";
import { StatusBadge } from "../status-badge";

export function TasksSection({ projectId, admin }: { projectId: string; admin: boolean }) {
  const { t, formatAge, formatAbsolute } = useI18n();
  const tasksQuery = useInfiniteTasks(projectId);
  const vmsQuery = useManagedVms(projectId, { includeDeleted: true });

  const [onlyAttention, setOnlyAttention] = React.useState(false);
  const [selectedTaskId, setSelectedTaskId] = React.useState<string | null>(null);
  const [retryState, setRetryState] = React.useState<{ task: Task; vm: ManagedVm } | null>(null);

  const tasks = React.useMemo(
    () => tasksQuery.data?.pages.flatMap((page) => page.items) ?? [],
    [tasksQuery.data]
  );
  const vmById = React.useMemo(
    () => new Map((vmsQuery.data ?? []).map((vm) => [vm.id, vm])),
    [vmsQuery.data]
  );

  const visibleTasks = React.useMemo(
    () => (onlyAttention ? tasks.filter((t) => t.requires_operator || t.status === "FAILED") : tasks),
    [onlyAttention, tasks]
  );

  const attentionCount = tasks.filter((t) => t.requires_operator || t.status === "FAILED").length;

  return (
    <div className="space-y-5">
      <SectionHeader
        eyebrow={t("sections.eyebrows.operations")}
        title={t("nav.sections.tasks")}
        description={t("sections.descriptions.tasks")}
        actions={
          <Button
            variant={onlyAttention ? "default" : "outline"}
            size="sm"
            onClick={() => setOnlyAttention((prev) => !prev)}
          >
            {t("workloads.attentionNeeded")} ({attentionCount})
          </Button>
        }
      />

      <Card>
        <CardHeader className="border-b pb-4">
          <CardTitle>{t("opsSecurity.tasks.ledgerTitle")}</CardTitle>
          <CardDescription>
            {visibleTasks.length === 1
              ? t("opsSecurity.tasks.countSingular", { count: visibleTasks.length })
              : t("opsSecurity.tasks.countPlural", { count: visibleTasks.length })}
          </CardDescription>
        </CardHeader>
        <CardContent className="p-0">
          {tasksQuery.isError && <QueryErrorState query={tasksQuery} />}
          {tasksQuery.isError && tasksQuery.data === undefined ? null : tasksQuery.isLoading ? (
            <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" aria-hidden="true" />
              {t("opsSecurity.tasks.loading")}
            </div>
          ) : visibleTasks.length === 0 ? (
            <EmptyState
              icon={ListChecks}
              title={onlyAttention ? t("opsSecurity.tasks.emptyAttentionTitle") : t("opsSecurity.tasks.emptyTitle")}
              description={t("opsSecurity.tasks.emptyDesc")}
            />
          ) : (
            <>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="pl-6">{t("opsSecurity.tasks.colOperation")}</TableHead>
                    <TableHead>{t("opsSecurity.tasks.colGuest")}</TableHead>
                    <TableHead>{t("opsSecurity.tasks.colStatusStage")}</TableHead>
                    <TableHead>{t("opsSecurity.tasks.colAttempts")}</TableHead>
                    <TableHead>{t("opsSecurity.tasks.colUpdated")}</TableHead>
                    <TableHead className="pr-6 text-right">{t("common.actions")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {visibleTasks.map((task) => {
                    const vm = vmById.get(task.vm_id);
                    const canRetry = admin && task.requires_operator && Boolean(vm);

                    return (
                      <TableRow key={task.id}>
                        <TableCell className="pl-6">
                          <div className="space-y-1">
                            <div className="flex items-center gap-1.5">
                              <button
                                type="button"
                                onClick={() => setSelectedTaskId(task.id)}
                                className="cursor-pointer font-medium capitalize text-foreground hover:text-primary hover:underline underline-offset-4"
                              >
                                {task.kind.replace(/_/g, " ")}
                              </button>
                              <CopyButton value={task.id} label={t("opsSecurity.tasks.copyTaskId", { id: task.id })} />
                            </div>
                            {task.last_error ? (
                              <p className="max-w-md truncate text-xs text-destructive">{task.last_error}</p>
                            ) : task.recovery_reason ? (
                              <p className="max-w-md truncate text-xs text-muted-foreground">
                                {t("opsSecurity.tasks.reasonPrefix", { reason: task.recovery_reason })}
                              </p>
                            ) : null}
                          </div>
                        </TableCell>
                        <TableCell>
                          <div className="space-y-0.5">
                            <span className="text-sm text-foreground">{vm?.display_name ?? task.vm_id.slice(0, 8)}</span>
                            <p className="font-mono text-[11px] text-muted-foreground">g{task.generation}</p>
                          </div>
                        </TableCell>
                        <TableCell>
                          <div className="flex flex-wrap items-center gap-1.5">
                            <StatusBadge status={task.requires_operator ? "recovery_required" : task.status} />
                            <Badge variant="outline" className="font-mono text-[10px]">
                              {task.stage}
                            </Badge>
                          </div>
                        </TableCell>
                        <TableCell className="tabular-nums text-muted-foreground">{task.attempts}</TableCell>
                        <TableCell
                          className="text-xs text-muted-foreground"
                          title={formatAbsolute(task.updated_at_unix_ms)}
                        >
                          {formatAge(task.updated_at_unix_ms)}
                        </TableCell>
                        <TableCell className="pr-6 text-right">
                          <div className="inline-flex items-center gap-1.5">
                            <Button variant="ghost" size="sm" onClick={() => setSelectedTaskId(task.id)}>
                              {t("opsSecurity.tasks.inspect")}
                            </Button>
                            {canRetry && vm ? (
                              <Button
                                variant="outline"
                                size="sm"
                                onClick={() => setRetryState({ task, vm })}
                                className="gap-1.5"
                              >
                                <RotateCcw className="size-3.5" aria-hidden="true" />
                                {t("common.retry")}
                              </Button>
                            ) : null}
                          </div>
                        </TableCell>
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>

              {tasksQuery.hasNextPage ? (
                <div className="flex justify-center border-t py-4">
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => tasksQuery.fetchNextPage()}
                    disabled={tasksQuery.isFetchingNextPage}
                  >
                    {tasksQuery.isFetchingNextPage
                      ? t("opsSecurity.tasks.loadingMore")
                      : t("opsSecurity.tasks.loadOlder")}
                  </Button>
                </div>
              ) : null}
            </>
          )}
        </CardContent>
      </Card>

      <TaskDetailSheet
        key={`detail-${selectedTaskId ?? "closed"}`}
        projectId={projectId}
        taskId={selectedTaskId}
        admin={admin}
        vmById={vmById}
        onRetry={(task, vm) => {
          setSelectedTaskId(null);
          setRetryState({ task, vm });
        }}
        onClose={() => setSelectedTaskId(null)}
      />

      <RetryTaskDialog
        key={`retry-${retryState?.task.id ?? "closed"}`}
        projectId={projectId}
        state={retryState}
        onClose={() => setRetryState(null)}
      />
    </div>
  );
}

function TaskDetailSheet({
  projectId,
  taskId,
  admin,
  vmById,
  onRetry,
  onClose,
}: {
  projectId: string;
  taskId: string | null;
  admin: boolean;
  vmById: Map<string, ManagedVm>;
  onRetry: (task: Task, vm: ManagedVm) => void;
  onClose: () => void;
}) {
  const { t, formatAbsolute } = useI18n();
  const query = useTask(projectId, taskId ?? "");
  const task = query.data;
  const vm = task ? vmById.get(task.vm_id) : undefined;

  return (
    <Sheet open={Boolean(taskId)} onOpenChange={(open) => !open && onClose()}>
      <SheetContent side="right" className="w-full overflow-y-auto sm:max-w-lg">
        <SheetHeader>
          <div className="flex flex-wrap items-center gap-2">
            <SheetTitle className="capitalize">
              {task ? task.kind.replace(/_/g, " ") : t("opsSecurity.tasks.detailTitle")}
            </SheetTitle>
            {task ? <StatusBadge status={task.requires_operator ? "recovery_required" : task.status} /> : null}
          </div>
          <SheetDescription className="font-mono text-xs">{taskId ?? ""}</SheetDescription>
        </SheetHeader>

        {query.isLoading || !task ? (
          <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" aria-hidden="true" />
            {t("opsSecurity.tasks.loadingDetails")}
          </div>
        ) : (
          <div className="space-y-5 p-6">
            {task.last_error ? (
              <div className="rounded-lg border border-destructive/30 bg-destructive/5 p-3.5 text-xs text-destructive">
                {task.last_error}
              </div>
            ) : null}

            <ReviewGroup title={t("opsSecurity.tasks.executionState")}>
              <ReviewRow
                label={t("opsSecurity.tasks.taskId")}
                value={
                  <span className="inline-flex items-center gap-1 font-mono text-xs">
                    {task.id}
                    <CopyButton value={task.id} label={t("opsSecurity.tasks.copyTaskUuid")} />
                  </span>
                }
              />
              <ReviewRow label={t("opsSecurity.tasks.vmLabel")} value={vm?.display_name ?? task.vm_id} />
              <ReviewRow label={t("opsSecurity.tasks.generation")} value={`g${task.generation}`} />
              <ReviewRow label={t("opsSecurity.tasks.stage")} value={<span className="font-mono">{task.stage}</span>} />
              <ReviewRow label={t("opsSecurity.tasks.colAttempts")} value={String(task.attempts)} />
              <ReviewRow
                label={t("opsSecurity.tasks.observedState")}
                value={task.observed_state ? <StatusBadge status={task.observed_state} /> : "—"}
              />
              {task.retry_of ? (
                <ReviewRow
                  label={t("opsSecurity.tasks.retryOf")}
                  value={<span className="font-mono text-xs">{task.retry_of}</span>}
                />
              ) : null}
              {task.recovery_reason ? (
                <ReviewRow label={t("opsSecurity.tasks.recoveryReason")} value={task.recovery_reason} />
              ) : null}
            </ReviewGroup>

            <ReviewGroup title={t("opsSecurity.tasks.timeline")}>
              <ReviewRow label={t("opsSecurity.tasks.created")} value={formatAbsolute(task.created_at_unix_ms)} />
              <ReviewRow label={t("opsSecurity.tasks.lastUpdated")} value={formatAbsolute(task.updated_at_unix_ms)} />
              <ReviewRow label={t("opsSecurity.tasks.deadline")} value={formatAbsolute(task.deadline_unix_ms)} />
            </ReviewGroup>

            {admin && task.requires_operator && vm ? (
              <Button onClick={() => onRetry(task, vm)} className="w-full gap-1.5">
                <RotateCcw className="size-4" aria-hidden="true" />
                {t("opsSecurity.tasks.retryHeld")}
              </Button>
            ) : null}
          </div>
        )}
      </SheetContent>
    </Sheet>
  );
}

function RetryTaskDialog({
  projectId,
  state,
  onClose,
}: {
  projectId: string;
  state: { task: Task; vm: ManagedVm } | null;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const retry = useRetryTask(projectId);
  const [reason, setReason] = React.useState("");

  if (!state) return null;
  const { task, vm } = state;

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!reason.trim() || retry.isPending) return;
    retry.mutate(
      { task, vm, reason: reason.trim() },
      {
        onSuccess: () => {
          toast({
            title: t("opsSecurity.tasks.retryQueuedTitle"),
            description: t("opsSecurity.tasks.retryQueuedDesc", {
              kind: task.kind.replace(/_/g, " "),
              vm: vm.display_name,
            }),
          });
          onClose();
        },
        onError: (error) => {
          toast({
            variant: "destructive",
            title: t("opsSecurity.tasks.retryRefusedTitle"),
            description: error instanceof Error ? error.message : t("opsSecurity.tasks.retryRefusedFallback"),
          });
        },
      }
    );
  };

  return (
    <Dialog open={Boolean(state)} onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>
            {t("opsSecurity.tasks.retryDialogTitle", {
              kind: task.kind.replace(/_/g, " "),
              vm: vm.display_name,
            })}
          </DialogTitle>
          <DialogDescription>
            {t("opsSecurity.tasks.retryDialogDesc")}
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="space-y-4">
          <Field label={t("opsSecurity.tasks.operatorReasonLabel")} htmlFor="retry-reason" required>
            <Input
              id="retry-reason"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              placeholder={t("opsSecurity.tasks.operatorReasonPlaceholder")}
            />
          </Field>
          <DialogFooter className="pt-2">
            <Button type="button" variant="outline" onClick={onClose}>
              {t("common.cancel")}
            </Button>
            <Button type="submit" disabled={!reason.trim() || retry.isPending}>
              {retry.isPending ? t("opsSecurity.tasks.queuingRetry") : t("opsSecurity.tasks.retrySubmit")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
