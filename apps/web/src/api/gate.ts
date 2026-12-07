import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

export type GateItem = {
  code: string;
  position: number;
  label: string;
  owner: string;
  done: boolean;
  done_at: string | null;
  note: string | null;
};
export type Gate = { items: GateItem[]; complete: boolean };

export const GATE_KEY = ["gate"] as const;

export function useGate() {
  return useQuery({ queryKey: GATE_KEY, queryFn: () => api<Gate>("/api/gate") });
}

export function useUpdateGate() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ code, done, note }: { code: string; done: boolean; note: string | null }) =>
      api<GateItem>(`/api/gate/${encodeURIComponent(code)}`, { method: "PUT", body: { done, note } }),
    // Returned, so the mutation stays pending until the list has been re-read.
    onSuccess: () => queryClient.invalidateQueries({ queryKey: GATE_KEY }),
  });
}
