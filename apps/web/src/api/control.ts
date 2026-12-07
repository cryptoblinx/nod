import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

export type Control = { global_pause: boolean; global_pause_reason: string | null };
export type SystemStatus = {
  version: string;
  global_pause: boolean;
  worker: { last_tick_at: string | null; stale: boolean };
};

export type JobRun = {
  name: string;
  last_started_at: string | null;
  last_finished_at: string | null;
  last_ok: boolean | null;
  last_error: string | null;
};

export const JOBS_KEY = ["system", "jobs"] as const;
export const CONTROL_KEY = ["control"] as const;
export const STATUS_KEY = ["system-status"] as const;
/** The pause state can change from another tab or from the system itself, so both reads poll. */
export const POLL_MS = 30_000;

export function useControl() {
  return useQuery({
    queryKey: CONTROL_KEY,
    queryFn: () => api<Control>("/api/control"),
    refetchInterval: POLL_MS,
  });
}

export function useSystemStatus() {
  return useQuery({
    queryKey: STATUS_KEY,
    queryFn: () => api<SystemStatus>("/api/system/status"),
    refetchInterval: POLL_MS,
  });
}

export function useJobRuns() {
  return useQuery({
    queryKey: JOBS_KEY,
    queryFn: () => api<JobRun[]>("/api/system/jobs"),
    refetchInterval: POLL_MS,
  });
}

function useControlMutation(path: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => api<Control>(path, { method: "POST", body: {} }),
    onSuccess: (control) => {
      queryClient.setQueryData(CONTROL_KEY, control);
      void queryClient.invalidateQueries({ queryKey: STATUS_KEY });
    },
    // Win or lose, read the truth back: after a failed request the server may hold either state.
    onSettled: () => queryClient.invalidateQueries({ queryKey: CONTROL_KEY }),
  });
}

export function usePause() {
  return useControlMutation("/api/control/pause");
}

export function useResume() {
  return useControlMutation("/api/control/resume");
}
