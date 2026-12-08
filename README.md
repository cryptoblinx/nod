<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-dark.svg">
    <img src="docs/assets/banner-light.svg" width="100%" alt="nod: open-source cold email with AI agents that wait for your nod. Your lead list stays on your server, you choose the language model, and the code is open source.">
  </picture>
</p>

# nod

nod is a self-hosted cold email desk. For each company on your list it finds the person to write to, drafts a short email, and waits. You read the draft and approve it, and only then does it leave, from your own mailbox, inside a daily cap. It reads the replies, stops writing to anyone who asks, and keeps a record of every step.

It is an open-source alternative to hosted tools such as Instantly, for people who want the list, the mailboxes and the sending rules on their own machine. The license is AGPL-3.0.

Website: [cryptoblinx.github.io/nod-site](https://cryptoblinx.github.io/nod-site/). Self-hosting is free; if you would rather have it installed for you, the site has a one-off setup option.

## What it does

- Imports leads from a CSV or XLSX sheet. One company is one lead, with the reason to write to it (a job posting, a news item).
- Finds a contact for each lead: by hand, or from the company's own team page with a language model.
- Drafts each email from what your campaign offers and the proof you allow. The model can be Anthropic, any OpenAI-compatible server, or Ollama on your machine.
- Holds every email for your approval. The approval is bound to the exact text: if the text changes, it needs approving again.
- Lets its agents earn autonomy. After 50 approvals in a row with no correction, nod offers to send that kind of email by itself. You can accept, postpone or decline, and a correction puts it back to asking.
- Sends through Microsoft 365, Google Workspace or any SMTP server, with a daily cap per mailbox (30 by default), spacing between sends and sending hours per campaign.
- Reads replies, classifies them, honors opt-outs and keeps a suppression list.
- Puts a footer with your postal address and an unsubscribe link in every email, and serves the public unsubscribe page.
- Refuses to send real mail until six checks are ticked (the gate, G1 to G6): provider rules read, sending domain set up, postal address, SPF/DKIM/DMARC, the law of the countries you write to, and the unsubscribe link tested from outside.

Every mailbox is in one of three modes: `disabled`, `dry_run` (emails are written to a folder as `.eml` files) or `live`.

## Try it in five minutes

You need Docker with Compose v2. Nothing in this walkthrough sends an email or calls an outside service.

```
git clone https://github.com/cryptoblinx/nod.git
cd nod
cp etc/nod.env.example etc/nod.env
docker compose up -d --build
docker compose exec api nod create-admin
docker compose exec api nod demo
```

`create-admin` asks for a password of at least 12 characters. `demo` fills the empty database with an invented campaign, a dry-run mailbox and ten invented accounting firms.

Open http://127.0.0.1:8400 and sign in as `admin`.

Left alone, the worker finds a contact for each firm and writes the drafts within the hour, and puts them in the review queue once a day, at 07:00 in `NOD_TIMEZONE`. To have them now, run the four jobs yourself:

```
docker compose exec api nod run-job take_leads
docker compose exec api nod run-job find_contacts
docker compose exec api nod run-job draft
docker compose exec api nod run-job review
```

Go to Review, read an email and approve it. The worker "sends" it on its next pass, which in dry-run means a file:

```
docker compose exec api ls var/dryrun-outbox
```

To stop, run `docker compose down`. Add `-v` to delete the database and the dry-run files as well.

The panel is published on `127.0.0.1` only. Keep it that way: reach it from elsewhere over a private network or an authenticated proxy, never on a public address.

## From the demo to real email

1. Start again with an empty database (`docker compose down -v`, then the quickstart without `nod demo`). A database that holds the demo refuses to send real mail.
2. Edit `etc/nod.env`: who you are, a language model, a mail provider. [docs/configuration.md](docs/configuration.md) lists every setting. `NOD_OWNER_NAME` and `NOD_ASSISTANT_NAME` are both needed before the reply agent answers anything.
3. Follow [docs/going-live.md](docs/going-live.md): the sending domain, the public unsubscribe host, and the six gate checks. A mailbox cannot be switched to `live` before they are done.

nod has no domain warm-up network, no mailbox rotation to get around provider limits and no open tracking. It is built to send a small number of emails that a person has read.

## Other ways to run it

Docker is the supported path. [docs/linux-server.md](docs/linux-server.md) describes the systemd install for a Linux server, with the scripts under `bin/`. It is for people who already run servers.

## More

- [docs/configuration.md](docs/configuration.md): every setting.
- [docs/going-live.md](docs/going-live.md): what real sending needs.
- [docs/known-limitations.md](docs/known-limitations.md): what this version does not do well yet.
- [CONTRIBUTING.md](CONTRIBUTING.md): development setup and tests.
- [SECURITY.md](SECURITY.md): how to report a vulnerability.
- [CHANGELOG.md](CHANGELOG.md)

## A note on the law

Cold email is regulated, and the rules differ by country. nod gives you the mechanisms: approval, caps, suppression, unsubscribe, a recipient policy by region. It cannot tell you what you are allowed to send. Gate item G5 asks you to write down your own conclusion before the first real email.

## License

AGPL-3.0-or-later. See [LICENSE](LICENSE). If you run a modified nod as a service for others, the license asks you to offer them your source.
