import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

export type ResultsRow = {
  segment: string | null;
  variant: string | null;
  step_number: number;
  sent: number;
  delivered: number;
  replies: number;
  meetings: number;
  delivery_rate: number;
  reply_rate: number;
  meeting_rate: number;
};
export type Results = { rows: ResultsRow[]; cost_usd_total: number; cost_per_lead: number; cost_complete: boolean };

export const OUTCOME_TYPES = ["meeting", "diagnostic_sold", "not_interested"] as const;
export type OutcomeType = (typeof OUTCOME_TYPES)[number];
export type NewOutcome = { kind: OutcomeType; occurred_on: string; notes?: string; amount?: number };

const RESULTS_KEY = ["results"] as const;

export function useResults() {
  return useQuery({ queryKey: RESULTS_KEY, queryFn: () => api<Results>("/api/results") });
}

export function useAddOutcome() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ messageId, outcome }: { messageId: number; outcome: NewOutcome }) =>
      api<unknown>(`/api/messages/${messageId}/outcomes`, { method: "POST", body: outcome }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: RESULTS_KEY }),
  });
}
