/** The words the panel uses for the importer's codes. An unknown code is shown as it comes. */

const VERDICT_LABELS: Record<string, string> = {
  new_lead: "Will be imported",
  already_a_lead: "Already a lead",
  already_imported: "Already imported in an earlier sheet",
  repeated_in_sheet: "Repeated in this sheet",
  no_company: "No company",
  no_region: "No state",
  outside_us: "Not a US state code",
  invalid_country: "The country is not a two-letter code",
  country_not_allowed: "Country not allowed by your recipient policy",
  no_reason: "No reason",
  no_link: "No link",
  invalid_link: "The link is not a web address",
  invalid_website: "The website is not a web address",
  too_long: "A cell is too long",
  email_without_person: "Email without a person",
  invalid_email: "The email is not valid",
  eu_email: "Email on an EU domain",
  suppressed_email: "Email on the suppression list",
  duplicate_email: "Email already used by a contact",
};

const ROW_STATE_LABELS: Record<string, string> = {
  lead_created: "Lead created, waiting for nod",
  contact_ready: "Lead created, its contact is ready",
  already_a_lead: "The company was already a lead",
  discarded: "Discarded",
  rejected: "No lead was made",
};

const CONTACT_REFUSALS: Record<string, string> = {
  suppressed: "the address is on the suppression list",
  duplicate: "the address already belongs to another contact",
  lead_not_mailable: "the lead is no longer open to cold email",
  eu_domain: "the address is on an EU domain",
  eu_country: "the recipient is in the EU",
  non_us_country: "the recipient is not in the United States",
  invalid_email: "the address is not valid",
  test_lead: "a test lead only takes a test address",
  error: "something failed on the way; add the contact by hand in Contacts",
};

/** The four totals of a sheet, each summing the row states that belong to it. */
export const SHEET_COLUMNS = [
  { label: "Lead created", states: ["lead_created"] },
  { label: "Contact ready", states: ["contact_ready"] },
  { label: "Already a lead", states: ["already_a_lead"] },
  { label: "Discarded", states: ["discarded", "rejected"] },
] as const;

export const verdictLabel = (code: string): string => VERDICT_LABELS[code] ?? code;

export function rowStateLabel(status: string, detail: string | null): string {
  const label = ROW_STATE_LABELS[status] ?? status;
  return detail ? `${label}: ${detail}` : label;
}

// States from which the lead never reaches nod, so the row's person never becomes a contact.
const DEAD_ENDS = new Set(["discarded", "already_a_lead", "rejected"]);

export function contactLabel(row: { email: string | null; status: string; contact_result: string | null }): string {
  if (row.email === null) return "—";
  if (row.contact_result === null) {
    return DEAD_ENDS.has(row.status) ? "Not added: the lead did not get through" : "Added when nod takes the lead";
  }
  if (row.contact_result === "ready") return "Contact added";
  return `Contact not added: ${CONTACT_REFUSALS[row.contact_result] ?? row.contact_result}`;
}
