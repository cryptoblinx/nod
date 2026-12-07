/**
 * The footer checks the server makes, run while the owner types so he sees the problem before saving.
 * They mirror `footer_address_problem` and `unsubscribe_line_has_words` in the API.
 */

const PLACEHOLDER_MARK = /<[^<>]*>|\[[^[\]]*\]/;
const SETTING_NAME = /^[A-Za-z]+(_[A-Za-z0-9]+)+$/;
const MIN_ADDRESS_CHARS = 10;

/** A sentence in words for what is wrong with a typed address, or null when it looks like one. */
export function addressProblem(value: string): string | null {
  const text = value.trim();
  if (text === "") return null; // empty means NOD_POSTAL_ADDRESS, checked on its own
  if (PLACEHOLDER_MARK.test(text)) return "Replace the <placeholders> with the real address.";
  if (SETTING_NAME.test(text)) {
    return "That is the name of a setting, not an address. Leave the field empty to use the configured address.";
  }
  const hasLetter = /\p{L}/u.test(text);
  const hasDigit = /\d/.test(text);
  if (text.length < MIN_ADDRESS_CHARS || !hasLetter || !hasDigit) {
    return "Write the full address with street and ZIP, for example 100 Main Street, Austin, TX 78701.";
  }
  return null;
}

const LINK = "{unsubscribe_url}";
const PLACEHOLDERS = /\{company\}|\{postal_address\}|\{unsubscribe_url\}/g;
const SENTENCE_END = /[.!?]\s|[.!?]$|\}/g;
const WORD = /\p{L}{3,}/u;

/** True when words right before or after the unsubscribe link say what it is for. */
export function unsubscribeHasWords(text: string): boolean {
  return text.split(/\r?\n/).some((line) => {
    const at = line.indexOf(LINK);
    if (at < 0) return false;
    const before = line.slice(0, at);
    const after = line.slice(at + LINK.length);
    let cut = 0;
    for (const match of before.matchAll(SENTENCE_END)) cut = (match.index ?? 0) + match[0].length;
    const leadIn = before.slice(cut).replace(PLACEHOLDERS, " ");
    const tail = after.split(/[.!?]\s|[.!?]$|\}/)[0] ?? "";
    return WORD.test(leadIn) || WORD.test(tail);
  });
}

/** The footer as a recipient would read it, with an example link. */
export function previewFooter(text: string, company: string, address: string): string {
  return text
    .replaceAll("{company}", company || "(company)")
    .replaceAll("{postal_address}", address || "(postal address)")
    .replaceAll(LINK, "https://<your public address>/u/…");
}
