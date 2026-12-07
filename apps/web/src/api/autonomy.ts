import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

export type AutonomyChange = {
  level: string;
  since: string;
  change_reason: string;
  changed_by: string;
};
export type Autonomy = {
  action: string;
  level: string;
  clean_approvals: number;
  needed: number;
  proposal: boolean;
  proposed_at: string | null;
  proposal_snoozed_at: string | null;
  frozen: boolean;
  history: AutonomyChange[];
};

/** Days a postponed `autonomous` proposal stays quiet; mirrors `POSTPONE_DAYS` in the server's domain/autonomy.py. */
export const POSTPONE_DAYS = 7;

export const AUTONOMY_KEY = ["autonomy"] as const;

export function useAutonomy() {
  return useQuery({ queryKey: AUTONOMY_KEY, queryFn: () => api<Autonomy[]>("/api/autonomy") });
}

function useAutonomyMutation<TVars>(request: (vars: TVars) => Promise<Autonomy>) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: request,
    onSuccess: (saved) => {
      queryClient.setQueryData<Autonomy[]>(AUTONOMY_KEY, (rows) =>
        rows?.map((row) => (row.action === saved.action ? saved : row)),
      );
      return queryClient.invalidateQueries({ queryKey: AUTONOMY_KEY });
    },
  });
}

const actionUrl = (action: string, verb: string) =>
  `/api/autonomy/${encodeURIComponent(action)}/${verb}`;

export function usePromote() {
  return useAutonomyMutation(({ action }: { action: string }) =>
    api<Autonomy>(actionUrl(action, "promote"), { method: "POST", body: {} }),
  );
}

export function usePostpone() {
  return useAutonomyMutation(({ action }: { action: string }) =>
    api<Autonomy>(actionUrl(action, "postpone"), { method: "POST", body: {} }),
  );
}

export function useDemote() {
  return useAutonomyMutation(({ action }: { action: string }) =>
    api<Autonomy>(actionUrl(action, "demote"), { method: "POST", body: {} }),
  );
}

export function useFreeze() {
  return useAutonomyMutation(({ action, frozen }: { action: string; frozen: boolean }) =>
    api<Autonomy>(actionUrl(action, "freeze"), { method: "POST", body: { frozen } }),
  );
}
