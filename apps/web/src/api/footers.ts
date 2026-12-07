import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./client";

export type Footer = {
  version: number;
  company: string;
  postal_address: string;
  body: string;
  effective_from: string;
  created_at: string;
};
/** Without `postal_address` the server takes the address from NOD_POSTAL_ADDRESS. */
export type NewFooter = { company: string; postal_address?: string; body: string };

/** The body of every version must carry these; the API refuses a body without them. */
export const FOOTER_PLACEHOLDERS = ["{company}", "{postal_address}", "{unsubscribe_url}"] as const;

const FOOTERS_KEY = ["footers"] as const;

/** Newest first, so the first one is in force. */
export function useFooters() {
  return useQuery({ queryKey: FOOTERS_KEY, queryFn: () => api<Footer[]>("/api/footers") });
}

export function useCreateFooter() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (footer: NewFooter) => api<Footer>("/api/footers", { method: "POST", body: footer }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: FOOTERS_KEY }),
  });
}

/** NOD_POSTAL_ADDRESS as configured, which an empty address field stands for. */
export type FooterAddress = { address: string | null; valid: boolean };

export function useFooterAddress() {
  return useQuery({
    queryKey: [...FOOTERS_KEY, "address"],
    queryFn: () => api<FooterAddress>("/api/footers/address"),
  });
}
