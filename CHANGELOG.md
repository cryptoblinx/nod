# Changelog

## 0.1.0

The first public release.

- Leads from CSV or XLSX sheets, with a country column and a preview before anything is stored.
- Contacts by hand or from a company's team page, with an optional email verifier.
- Drafts from each campaign's offer and proof, through Anthropic, an OpenAI-compatible server or Ollama.
- Review and approval bound to the content of each email; autonomy levels the owner can grant per kind of action.
- Sending through Microsoft 365, Google Workspace or SMTP, with replies and sent mail read back (Graph, Gmail, IMAP).
- Daily caps, sending windows, suppression, a legal footer and a public unsubscribe page.
- The live-sending gate (G1 to G6) and a recipient policy by region.
- A reply agent that says it is an AI agent, names its owner, and hands price and call questions to a person.
- Docker image and compose file; `nod demo` for a dry-run walkthrough; systemd units and scripts for a Linux server.

What this version does not do well yet is in [docs/known-limitations.md](docs/known-limitations.md).
