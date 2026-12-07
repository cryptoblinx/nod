/** What each gate item needs, and how to check it. */
export type GateGuide = { mustBeTrue: string; howToCheck: string; noteSays: string };

export const GATE_GUIDE: Record<string, GateGuide> = {
  G1: {
    mustBeTrue: "The provider's policies are read, the risk is accepted in writing, and the mitigations are running.",
    howToCheck: "Read the policies and confirm the mitigations are running.",
    noteSays: "When you read them, where the acceptance is kept, which mitigations.",
  },
  G2: {
    mustBeTrue:
      "Provider and plan bought; a separate tenant or project; a sending domain apart from the company's other domains; " +
      "the mailbox created; its credentials in the service's settings (for SMTP, its address in the credentials file).",
    howToCheck:
      "Both services active with the NOD_MAIL_* settings in place (count the lines, never print the values), and the " +
      "mailbox reading in Mailboxes. With SMTP, every mailbox has an entry in NOD_MAIL_CREDENTIALS_FILE.",
    noteSays: "Provider, plan and purchase date.",
  },
  G3: {
    mustBeTrue: "Your company signs every email with its real postal address in the footer.",
    howToCheck: "The footer saved in Settings and seen in the test email.",
    noteSays: "Which address, and since when.",
  },
  G4: {
    mustBeTrue:
      "SPF, DKIM and DMARC pass; a real test reached a Gmail and an Outlook inbox; Message-ID and headers intact.",
    howToCheck: "Check the DNS records and send a real test to a Gmail and an Outlook inbox.",
    noteSays: "Which inboxes, which headers.",
  },
  G5: {
    mustBeTrue:
      "You have read the commercial-email rules of every country you write to and the rules on messages written by AI, " +
      "and written down what you concluded.",
    howToCheck:
      "Read the conclusion again against your recipient policy (NOD_RECIPIENT_POLICY) and the countries in your leads.",
    noteSays: "Where the conclusion is kept, and its date.",
  },
  G6: {
    mustBeTrue: "Unsubscribe tested end to end from outside your own network; the starting suppression list loaded.",
    howToCheck: "Open the link, press the button and send the one-click POST from a network that is not yours; the next send must be dropped.",
    noteSays: "The four ways tested, and the list.",
  },
};
