import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

/** A made-up lead in a campaign; `queued` says the campaign is active, so nod takes it on its next pass. */
export type TestLead = { lead_id: string; company: string; campaign_id: number; queued: boolean };
export type NewTestLead = { campaign_id: number; company?: string };

export function useCreateTestLead() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: NewTestLead) => api<TestLead>("/api/test-leads", { method: "POST", body }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["campaigns"] }),
  });
}
