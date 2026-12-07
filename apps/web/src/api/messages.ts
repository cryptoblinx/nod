import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";
import { REVIEW_KEY, type ReviewItem } from "./review";

/** Every state a message can be in; the API refuses any other filter. */
export const MESSAGE_STATES = [
  "draft",
  "in_review",
  "approved",
  "scheduled",
  "sending",
  "sent",
  "bounced",
  "discarded",
  "uncertain",
] as const;
export type MessageState = (typeof MESSAGE_STATES)[number];

export type MessageRow = {
  id: number;
  campaign_id: number;
  campaign: string;
  mailbox_id: number;
  mailbox: string;
  contact_id: number;
  company: string | null;
  contact_name: string | null;
  email: string | null;
  step_number: number;
  kind: string;
  status: string;
  reason: string | null;
  approved_by: string | null;
  approved_at: string | null;
  scheduled_for: string | null;
  sent_at: string | null;
  /** From the send itself: true when it went to the dry-run folder. Null when never sent. */
  dry_run: boolean | null;
  subject: string;
  updated_at: string;
};
export type MessagesPage = { items: MessageRow[]; total: number; limit: number; offset: number };
export type MessagesQuery = {
  limit: number;
  offset: number;
  status?: MessageState;
  campaignId?: number;
  mailboxId?: number;
};

export const MESSAGES_KEY = ["messages"] as const;

export function messagesUrl({ limit, offset, status, campaignId, mailboxId }: MessagesQuery): string {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (status) params.set("status", status);
  if (campaignId) params.set("campaign_id", String(campaignId));
  if (mailboxId) params.set("mailbox_id", String(mailboxId));
  return `/api/messages?${params.toString()}`;
}

export function useMessages(query: MessagesQuery) {
  return useQuery({
    queryKey: [...MESSAGES_KEY, query],
    queryFn: () => api<MessagesPage>(messagesUrl(query)),
    placeholderData: keepPreviousData,
  });
}

/** After a message changes, both the list and the review queue are read again. */
function useMessageMutation<TVars>(request: (vars: TVars) => Promise<ReviewItem>) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: request,
    onSuccess: () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: MESSAGES_KEY }),
        queryClient.invalidateQueries({ queryKey: REVIEW_KEY }),
      ]),
  });
}

/** The owner takes his approval back: the email waits in Review again and its slot is free. */
export function useUnapprove() {
  return useMessageMutation((id: number) => api<ReviewItem>(`/api/messages/${id}/unapprove`, { method: "POST" }));
}

/** Throws away an email that has not left yet, scheduled ones included. */
export function useCancelMessage() {
  return useMessageMutation((id: number) => api<ReviewItem>(`/api/messages/${id}/discard`, { method: "POST" }));
}
