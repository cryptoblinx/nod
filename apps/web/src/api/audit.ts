import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { api } from "./client";

export type AuditEvent = {
  id: number;
  at: string;
  actor: string;
  action: string;
  entity: string | null;
  entity_id: string | null;
  details: Record<string, unknown>;
};
export type AuditPage = { items: AuditEvent[]; total: number; limit: number; offset: number };
export type AuditQuery = { limit: number; offset: number; action: string };

export function auditUrl({ limit, offset, action }: AuditQuery): string {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (action) params.set("action", action);
  return `/api/audit?${params.toString()}`;
}

export function useAudit(query: AuditQuery) {
  return useQuery({
    queryKey: ["audit", query],
    queryFn: () => api<AuditPage>(auditUrl(query)),
    placeholderData: keepPreviousData,
  });
}
