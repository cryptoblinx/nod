import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, apiUpload } from "./client";

/** A row of a sheet as the preview judged it. */
export type PreviewRow = {
  sheet_row: number;
  company: string | null;
  /** The two-letter state of a row in the United States; null anywhere else. */
  us_state: string | null;
  country: string;
  link: string | null;
  person: string | null;
  email: string | null;
  /** For a company that is already a lead: the state it is in. */
  detail: string | null;
};
export type PreviewGroup = { verdict: string; count: number; rows: PreviewRow[] };
/** What saving the sheet would do; `entering` rows would be stored, the rest are only shown. */
export type ImportPreview = {
  filename: string;
  campaign_id: number;
  campaign_name: string;
  row_count: number;
  entering: number;
  groups: PreviewGroup[];
};

/** An uploaded sheet and how many of its rows are in each state (`row_states` by state code). */
export type ImportSheet = {
  id: number;
  campaign_id: number;
  campaign_name: string;
  filename: string;
  sheet_rows: number;
  saved_rows: number;
  created_by: string;
  created_at: string;
  row_states: Record<string, number>;
};
export type ImportRow = {
  id: number;
  sheet_row: number;
  company: string;
  us_state: string | null;
  country: string;
  link: string;
  person: string | null;
  email: string | null;
  status: string;
  detail: string | null;
  /** `ready` once the row's person became a contact, or the rule that refused it. */
  contact_result: string | null;
};
export type SheetUpload = { campaignId: number; file: File };

const IMPORTS_KEY = ["imports"] as const;
const withCampaign = (path: string, campaignId: number) => `${path}?campaign_id=${campaignId}`;

export function useImports() {
  return useQuery({ queryKey: IMPORTS_KEY, queryFn: () => api<ImportSheet[]>("/api/imports") });
}

export function useImportRows(importId: number) {
  return useQuery({
    queryKey: [...IMPORTS_KEY, importId, "rows"],
    queryFn: () => api<ImportRow[]>(`/api/imports/${importId}/rows`),
  });
}

/** Reads the sheet and says what would happen to each row. Saves nothing. */
export function usePreviewImport() {
  return useMutation({
    mutationFn: ({ campaignId, file }: SheetUpload) =>
      apiUpload<ImportPreview>(withCampaign("/api/imports/preview", campaignId), file),
  });
}

/** Saves the rows of the sheet that enter; each becomes a lead of the campaign. */
export function useCreateImport() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ campaignId, file }: SheetUpload) =>
      apiUpload<ImportSheet>(withCampaign("/api/imports", campaignId), file),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: IMPORTS_KEY }),
  });
}
