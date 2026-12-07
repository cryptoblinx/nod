import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

export type Campaign = {
  id: number;
  name: string;
  playbook: string;
  segment: string | null;
  mailbox_id: number;
  window_start: string;
  window_end: string;
  weekdays: number[];
  default_timezone: string;
  daily_limit: number;
  target_title: string | null;
  signature: string | null;
  /** What the sender offers, in their own words; without it the drafter writes nothing for the campaign. */
  offer: string | null;
  /** The only proof the drafter may use; none when empty. */
  proof: string | null;
  language: string;
  status: string;
  created_at: string;
};
export type NewCampaign = {
  name: string;
  /** The set of standing notes it writes by; the API uses the name when this is left out. */
  playbook?: string;
  segment?: string;
  mailbox_id: number;
  window_start: string;
  window_end: string;
  weekdays: number[];
  default_timezone?: string;
  daily_limit: number;
  target_title?: string;
  signature?: string;
  offer?: string;
  proof?: string;
  language: "en" | "es";
};
export type Step = { step: number; variant: string; wait_days: number; instructions: string };

/** What a campaign holds now; `first_emails_today` is what its daily limit counts, discarded drafts included. */
export type CampaignFigures = {
  campaign_id: number;
  contacts: number;
  by_status: Record<string, number>;
  first_emails_today: number;
  daily_limit: number;
  /** First emails written today by all campaigns together, and the cap the drafter stops at. */
  first_emails_today_all: number;
  global_cap: number;
};

const CAMPAIGNS_KEY = ["campaigns"] as const;
const sequenceKey = (id: number) => ["campaigns", id, "sequence"] as const;

export function useCampaigns() {
  return useQuery({ queryKey: CAMPAIGNS_KEY, queryFn: () => api<Campaign[]>("/api/campaigns") });
}

export function useCampaignFigures() {
  return useQuery({
    queryKey: [...CAMPAIGNS_KEY, "figures"],
    queryFn: () => api<CampaignFigures[]>("/api/campaigns/figures"),
  });
}

export function useCreateCampaign() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (campaign: NewCampaign) => api<Campaign>("/api/campaigns", { method: "POST", body: campaign }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: CAMPAIGNS_KEY }),
  });
}

export function useSetCampaignState() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, verb }: { id: number; verb: "pause" | "resume" }) =>
      api<Campaign>(`/api/campaigns/${id}/${verb}`, { method: "POST" }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: CAMPAIGNS_KEY }),
  });
}

export function useSequence(id: number) {
  return useQuery({
    queryKey: sequenceKey(id),
    queryFn: () => api<{ steps: Step[] }>(`/api/campaigns/${id}/sequence`),
  });
}

export function useSaveSequence(id: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (steps: Step[]) =>
      api<{ steps: Step[] }>(`/api/campaigns/${id}/sequence`, { method: "PUT", body: { steps } }),
    onSuccess: (saved) => queryClient.setQueryData(sequenceKey(id), saved),
  });
}

/** Who sends a campaign and in what voice; the API changes these only while it has no emails. */
export type CampaignIdentity = {
  mailbox_id: number;
  segment: string | null;
  target_title: string | null;
  signature: string | null;
  language: "en" | "es";
};
export type Schedule = {
  window_start: string;
  window_end: string;
  weekdays: number[];
  default_timezone: string;
  daily_limit: number;
  /** What it offers and the proof it may use: they can change at any time. */
  offer?: string | null;
  proof?: string | null;
} & Partial<CampaignIdentity>;

/** When and how much a created campaign sends, and (while it has no emails) who sends it and how. */
export function useUpdateSchedule(id: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (schedule: Schedule) => api<Campaign>(`/api/campaigns/${id}`, { method: "PATCH", body: schedule }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: CAMPAIGNS_KEY }),
  });
}

/** Only a campaign that never reached anyone; the API answers 409 for the others. */
export function useDeleteCampaign(id: number) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => api<void>(`/api/campaigns/${id}`, { method: "DELETE" }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: CAMPAIGNS_KEY }),
  });
}
