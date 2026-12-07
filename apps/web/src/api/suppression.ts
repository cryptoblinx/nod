import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

export type Suppressed = {
  id: number;
  kind: string;
  value: string;
  reason: string;
  source: string | null;
  created_at: string;
};
export type SuppressionPage = { items: Suppressed[]; total: number; limit: number; offset: number };
export type SuppressionQuery = { limit: number; offset: number; q: string };
export type ImportResult = { added: number; existing: number; invalid: number };

const SUPPRESSION_KEY = ["suppression"] as const;

export function suppressionUrl({ limit, offset, q }: SuppressionQuery): string {
  const params = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (q) params.set("q", q);
  return `/api/suppression?${params.toString()}`;
}

export function useSuppression(query: SuppressionQuery) {
  return useQuery({
    queryKey: [...SUPPRESSION_KEY, query],
    queryFn: () => api<SuppressionPage>(suppressionUrl(query)),
    placeholderData: keepPreviousData,
  });
}

export function useAddSuppression() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (value: string) => api<Suppressed>("/api/suppression", { method: "POST", body: { value } }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: SUPPRESSION_KEY }),
  });
}

export function useImportSuppression() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (text: string) =>
      api<ImportResult>("/api/suppression/import", { method: "POST", body: { text } }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: SUPPRESSION_KEY }),
  });
}
