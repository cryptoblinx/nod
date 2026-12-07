import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";
import { CONTACTS_KEY } from "./contacts";
import { REVIEW_KEY } from "./review";

export type MailboxStatus = {
  sent_today: number;
  cap_today: number;
  ramping: boolean;
  send_status: string;
  read_status: string;
  pause_reason: string | null;
  send_mode: string;
};
export type Mailbox = {
  id: number;
  address: string;
  display_name: string;
  domain: string;
  provider: string;
  timezone: string;
  daily_limit: number;
  spacing_minutes: number;
  send_mode: string;
  ramp_start: string | null;
  /** When the reader last moved its cursor; null before the first read. */
  last_read_at: string | null;
  /** Whether the Sent folder is being read (the cursor itself is never sent). */
  reads_sent_folder: boolean;
  status: MailboxStatus;
  /** The last change of send mode: who, when, from and to. Null if it never changed. */
  mode_changed: ModeChange | null;
};
export type ModeChange = { at: string; actor: string; from_mode: string | null; to_mode: string | null };
/** A message left `uncertain`: the mail may or may not have gone out. No body, no address. */
export type UncertainMessage = {
  id: number;
  contact_name: string | null;
  company: string | null;
  subject: string;
  scheduled_for: string | null;
  updated_at: string;
  kind: string;
};
/** What confirm-sent and not-sent return: the message as it is now. */
export type SettledMessage = {
  id: number;
  status: string;
  kind: string;
  sent_at: string | null;
};
export type NewMailbox = {
  address: string;
  display_name: string;
  provider: string;
  timezone?: string;
  daily_limit: number;
  spacing_minutes: number;
  send_mode: "disabled" | "dry_run";
};

export const MAILBOXES_KEY = ["mailboxes"] as const;

export function useMailboxes() {
  return useQuery({ queryKey: MAILBOXES_KEY, queryFn: () => api<Mailbox[]>("/api/mailboxes") });
}

export function useCreateMailbox() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (mailbox: NewMailbox) => api<Mailbox>("/api/mailboxes", { method: "POST", body: mailbox }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: MAILBOXES_KEY }),
  });
}

export type SendMode = "disabled" | "dry_run" | "live";

/** The server refuses `live` with a 409 that says why (gate, test list, provider, public link). */
export function useSetMailboxMode() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, mode }: { id: number; mode: SendMode }) =>
      api<Mailbox>(`/api/mailboxes/${id}`, { method: "PATCH", body: { send_mode: mode } }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: MAILBOXES_KEY }),
  });
}

export type MailboxLimits = { daily_limit: number; spacing_minutes: number };

/** The daily limit and the minutes between sends of an existing mailbox. */
export function useSetMailboxLimits() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, limits }: { id: number; limits: MailboxLimits }) =>
      api<Mailbox>(`/api/mailboxes/${id}`, { method: "PATCH", body: limits }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: MAILBOXES_KEY }),
  });
}

/** Sends again from a mailbox the system paused. */
export function useResumeMailbox() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api<Mailbox>(`/api/mailboxes/${id}/resume`, { method: "POST", body: {} }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: MAILBOXES_KEY }),
  });
}

const uncertainKey = (mailboxId: number) => [...MAILBOXES_KEY, mailboxId, "uncertain"] as const;

/** Messages left `uncertain` for one mailbox: the mail may or may not have gone out. */
export function useUncertain(mailboxId: number) {
  return useQuery({
    queryKey: uncertainKey(mailboxId),
    queryFn: () => api<UncertainMessage[]>(`/api/mailboxes/${mailboxId}/uncertain`),
  });
}

/** One piece live needs for a mailbox; `warning` is live allowed only to the test addresses. */
export type LiveCheck = { code: string; status: "ok" | "missing" | "warning"; text: string };

export function useLiveCheck(mailboxId: number) {
  return useQuery({
    queryKey: [...MAILBOXES_KEY, mailboxId, "live-check"],
    queryFn: () => api<LiveCheck[]>(`/api/mailboxes/${mailboxId}/live-check`),
  });
}

export type SettleKind = "confirm-sent" | "not-sent";

/**
 * The owner's answer for an uncertain message. Both change what the other screens show (the
 * mailbox count, the review queue, the contact's last message), so all of them are read again.
 */
export function useSettleUncertain() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, kind }: { id: number; kind: SettleKind }) =>
      api<SettledMessage>(`/api/messages/${id}/${kind}`, { method: "POST" }),
    onSuccess: () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: MAILBOXES_KEY }),
        queryClient.invalidateQueries({ queryKey: REVIEW_KEY }),
        queryClient.invalidateQueries({ queryKey: CONTACTS_KEY }),
      ]),
  });
}
