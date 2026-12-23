import * as React from "react";
import { useQueryClient } from "@tanstack/react-query";
import type { LiveEventNotice } from "../api/types";
import { computeKeys } from "./compute";
import { projectKeys } from "./projects";

type LiveStreamStatus = "idle" | "connecting" | "live" | "offline";

const MAX_RECENT_ITEMS = 25;
const INVALIDATE_DEBOUNCE_MS = 250;

export function useLiveEvents({
  projectId,
  admin,
  enabled = true,
  replay = 15,
}: {
  projectId?: string;
  admin: boolean;
  enabled?: boolean;
  replay?: number;
}) {
  const queryClient = useQueryClient();
  const [streamState, setStreamState] = React.useState<"connecting" | "live" | "offline">("connecting");
  const [events, setEvents] = React.useState<LiveEventNotice[]>([]);
  const canStream = enabled && (admin || Boolean(projectId)) && typeof EventSource !== "undefined";

  React.useEffect(() => {
    if (!canStream) {
      return;
    }

    const base = admin
      ? "/api/v1/events/stream"
      : `/api/v1/projects/${encodeURIComponent(projectId ?? "")}/events/stream`;
    const params = new URLSearchParams({ replay: String(replay) });
    if (admin && projectId) {
      params.set("project_id", projectId);
    }

    const source = new EventSource(`${base}?${params.toString()}`, { withCredentials: true });
    let debounceTimer: ReturnType<typeof setTimeout> | null = null;
    const pendingProjects = new Set<string>();

    const scheduleInvalidate = (event: LiveEventNotice) => {
      if (event.project_id) pendingProjects.add(event.project_id);
      if (debounceTimer !== null) {
        return;
      }
      debounceTimer = setTimeout(() => {
        debounceTimer = null;
        for (const id of pendingProjects) {
          void queryClient.invalidateQueries({ queryKey: projectKeys.scope(id) });
        }
        pendingProjects.clear();
        void queryClient.invalidateQueries({ queryKey: ["inventory"] });
        void queryClient.invalidateQueries({ queryKey: ["nodes"] });
      }, INVALIDATE_DEBOUNCE_MS);
    };

    source.onopen = () => {
      setStreamState("live");
      void queryClient.invalidateQueries({ queryKey: projectId ? projectKeys.scope(projectId) : ["projects"] });
    };
    source.onerror = () => {
      setStreamState(source.readyState === EventSource.CLOSED ? "offline" : "connecting");
    };

    const invalidateTask = (event: LiveEventNotice) => {
      const projectId = event.project_id;
      if (!projectId) return;

      if (!event.task_id || event.kind !== "task.running") {
        void queryClient.invalidateQueries({ queryKey: projectKeys.scope(projectId) });
        return;
      }

      void queryClient.invalidateQueries({ queryKey: computeKeys.task(projectId, event.task_id) });
      void queryClient.invalidateQueries({ queryKey: computeKeys.tasks(projectId) });
      void queryClient.invalidateQueries({ queryKey: computeKeys.vms(projectId) });
      if (event.vm_id) {
        void queryClient.invalidateQueries({ queryKey: computeKeys.vm(projectId, event.vm_id) });
      }
    };

    const onHypervisorEvent = (message: MessageEvent<string>) => {
      try {
        const parsed = JSON.parse(message.data) as LiveEventNotice;
        setEvents((prev) => {
          const next = [parsed, ...prev.filter((item) => item.seq !== parsed.seq)];
          return next.slice(0, MAX_RECENT_ITEMS);
        });
        if (parsed.source === "task") {
          invalidateTask(parsed);
        } else {
          scheduleInvalidate(parsed);
        }
      } catch {
        // Ignore malformed SSE frames.
      }
    };

    source.addEventListener("hypervisor_event", onHypervisorEvent as EventListener);
    return () => {
      if (debounceTimer !== null) {
        clearTimeout(debounceTimer);
      }
      source.removeEventListener("hypervisor_event", onHypervisorEvent as EventListener);
      source.close();
    };
  }, [admin, canStream, projectId, queryClient, replay]);

  const status: LiveStreamStatus = canStream ? streamState : "idle";
  return { status, events };
}
