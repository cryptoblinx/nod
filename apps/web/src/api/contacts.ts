import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

// How far the address was checked; `risky` contacts wait for the owner (accept-doubtful).
export type Verification =
  | "unverified"
  | "deliverable"
  | "undeliverable"
  | "accept_all"
  | "unknown";

export type ContactRow = {
  contact_id: number;
  lead_id: string;
  company: string | null;
  website: string | null;
  name: string | null;
  job_title: string | null;
  job_level: string | null;
  email: string | null;
  email_verified: boolean;
  source: string | null;
  source_detail: string | null;
  status: string;
  verification: Verification;
  last_message_status: string | null;
  last_message_dry_run: boolean;
  linkedin_url: string | null;
  /** When and by whom the owner removed the contact; null while it is not removed. */
  removed_at: string | null;
  removed_by: string | null;
};
/** What accept-doubtful returns: the contact that is now ready. */
export type AcceptedContact = {
  contact_id: number;
  lead_id: string;
  name: string | null;
  job_title: string | null;
  job_level: string | null;
  email: string | null;
  source: string | null;
  source_detail: string | null;
  status: string;
  verification: Verification;
};
export type ContactsPage = { items: ContactRow[]; total: number; limit: number; offset: number };
/**
 * `risky` lists only the contacts waiting for the owner to accept a catch-all address; `rejected` only
 * the ones he removed, which the plain list leaves out.
 */
export type ContactsQuery = { limit: number; offset: number; status?: "risky" | "rejected" };

export const LEVELS = ["business_owner", "coo", "director", "manager"] as const;
export type Level = (typeof LEVELS)[number];

export type ManualContact = {
  name: string;
  job_title?: string;
  job_level?: Level;
  email: string;
  source_detail: string;
  linkedin_url?: string;
};

export const CONTACTS_KEY = ["contacts"] as const;

export function contactsUrl({ limit, offset, status }: ContactsQuery): string {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (status) params.set("status", status);
  return `/api/contacts?${params.toString()}`;
}

export function useContacts(query: ContactsQuery) {
  return useQuery({
    queryKey: [...CONTACTS_KEY, query],
    queryFn: () => api<ContactsPage>(contactsUrl(query)),
    placeholderData: keepPreviousData,
  });
}

export function useAddContact() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ leadId, contact }: { leadId: string; contact: ManualContact }) =>
      api<unknown>(`/api/leads/${encodeURIComponent(leadId)}/contacts`, { method: "POST", body: contact }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: CONTACTS_KEY }),
  });
}

/** The owner accepts a catch-all address; the contact becomes ready and leaves the doubtful list. */
export function useAcceptDoubtful() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (contactId: number) =>
      api<AcceptedContact>(`/api/contacts/${contactId}/accept-doubtful`, { method: "POST" }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: CONTACTS_KEY }),
  });
}

/** The owner corrects a decision-maker by hand; refused once an email to them is approved or sent. */
export function useEditContact() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ contactId, contact }: { contactId: number; contact: ManualContact }) =>
      api<AcceptedContact>(`/api/contacts/${contactId}`, { method: "PATCH", body: contact }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: CONTACTS_KEY }),
  });
}

/** The owner removes a contact: its sequence stops, whatever has not left is discarded, and it leaves the list. */
export function useRemoveContact() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (contactId: number) =>
      api<AcceptedContact>(`/api/contacts/${contactId}/reject`, { method: "POST" }),
    onSuccess: () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: CONTACTS_KEY }),
        queryClient.invalidateQueries({ queryKey: ["messages"] }),
        queryClient.invalidateQueries({ queryKey: ["review"] }),
      ]),
  });
}
