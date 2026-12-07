import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

export type ReviewItem = {
  id: number;
  step_number: number;
  status: string;
  expires_on: string | null;
  company: string | null;
  signal_title: string | null;
  signal_url: string | null;
  contact_name: string | null;
  contact_job_title: string | null;
  contact_source: string | null;
  email: string | null;
  subject: string;
  body: string;
  footer_text: string;
  content_hash: string;
  problems: string[];
  warnings: string[];
  corrected: boolean;
  approved_by: string | null;
  scheduled_for: string | null;
  sample: boolean;
  // "cold" is a cold email; "reply" is the agent's answer to a reply (`thread_text` is that reply).
  kind: string;
  thread_text: string | null;
  /** The campaign it belongs to, so a test email stands out from a real one. */
  campaign: string | null;
};
/** A reply as listed for the owner: text cut to 500 characters, never the sender's address. */
export type Reply = {
  id: number;
  contact_id: number | null;
  company: string | null;
  contact_name: string | null;
  classification: string | null;
  received_at: string;
  handled_at: string | null;
  handled_by: string | null;
  body: string;
};
export type DaySummary = {
  sent: number;
  replies: number;
  bounces: number;
  sample_ids: number[];
};
export type ReviewQueue = {
  mode: string;
  first_today: number;
  first_cap: number;
  follow_ups_today: number;
  follow_up_cap: number;
  items: ReviewItem[];
  summary: DaySummary | null;
};

export const REVIEW_KEY = ["review"] as const;
/** The only state in which the owner can approve; the other items are the day's auto-approved sample. */
export const IN_REVIEW = "in_review";

export function useReviewQueue() {
  return useQuery({ queryKey: REVIEW_KEY, queryFn: () => api<ReviewQueue>("/api/review") });
}

/** After any action the queue is read again; the returned promise keeps the mutation pending until then. */
function useReviewMutation<TVars>(request: (vars: TVars) => Promise<ReviewItem>) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: request,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: REVIEW_KEY }),
  });
}

export function useApprove() {
  return useReviewMutation(({ id, hash }: { id: number; hash: string }) =>
    api<ReviewItem>(`/api/messages/${id}/approve`, { method: "POST", body: { hash } }),
  );
}

export function useRedo() {
  return useReviewMutation(({ id, note }: { id: number; note: string }) =>
    api<ReviewItem>(`/api/messages/${id}/redo`, { method: "POST", body: { note } }),
  );
}

/** The optional note goes only when it has words: a blank one would teach nothing (D9). */
export function useDiscard() {
  return useReviewMutation(({ id, note }: { id: number; note?: string }) => {
    const trimmed = note?.trim();
    return api<ReviewItem>(`/api/messages/${id}/discard`, trimmed ? { method: "POST", body: { note: trimmed } } : { method: "POST" });
  });
}

export function useEditMessage() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, subject, body }: { id: number; subject: string; body: string }) =>
      api<ReviewItem>(`/api/messages/${id}`, { method: "PUT", body: { subject, body } }),
    onSuccess: (saved) => {
      // An edit changes the hash. Show the new one at once so an approve cannot race the re-read.
      queryClient.setQueryData<ReviewQueue>(REVIEW_KEY, (queue) =>
        queue && { ...queue, items: queue.items.map((item) => (item.id === saved.id ? saved : item)) },
      );
      return queryClient.invalidateQueries({ queryKey: REVIEW_KEY });
    },
  });
}

export const REPLIES_KEY = ["replies"] as const;

/** Replies nobody has dealt with yet: the ones the owner still has to read. */
export function useUnattendedReplies() {
  return useQuery({ queryKey: REPLIES_KEY, queryFn: () => api<Reply[]>("/api/replies?unattended=1") });
}

/** One click marks a reply as dealt with by hand; the agent then leaves that thread alone. */
export function useAttended() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api<Reply>(`/api/replies/${id}/attended`, { method: "POST" }),
    onSuccess: () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: REPLIES_KEY }),
        queryClient.invalidateQueries({ queryKey: REVIEW_KEY }),
      ]),
  });
}
