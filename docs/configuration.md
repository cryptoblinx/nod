# Configuration

Every setting is a `NOD_*` variable. nod reads them from the environment and from the file `etc/nod.env`. The environment wins.

With Docker, copy `etc/nod.env.example` to `etc/nod.env` and edit the copy; `docker compose up -d` applies a change. On a Linux server, `nod bootstrap-db` writes `etc/nod.env` with the database login and you add the rest below it; restart the two services after a change.

Secrets (keys, passwords) stay in this file or in files it names. They are never stored in the database and never written to a log.

## Who you are

| Setting | Default | What it does |
|---|---|---|
| `NOD_OWNER_NAME` | none | The person the reply agent works for. Its answers open with "*name*, AI agent on *owner*'s team. *owner* reads every thread; reply '*owner*' to reach them directly." Without it the agent answers nothing and no mailbox can go live. |
| `NOD_ASSISTANT_NAME` | none | The name the reply agent signs with: one name for every mailbox, `address=Name` pairs, or both, separated by commas. A mailbox with no name does not answer and cannot go live. |
| `NOD_TIMEZONE` | `UTC` | An IANA zone such as `Europe/Berlin`. The daily caps and the review day follow its calendar day, the review job runs at 07:00 in it, and a new campaign or mailbox starts with it. |
| `NOD_RECIPIENT_POLICY` | `any` | Who may be written to. `any`: nobody is refused for where they are. `block_eu`: recipients in the 27 EU member states, on their country domains or on `.eu` are refused. `us_only`: only recipients known to be in the United States. |
| `NOD_DEFAULT_COUNTRY` | `US` | The two-letter country of an imported row whose `country` column is empty. |
| `NOD_POSTAL_ADDRESS` | none | Your real street address, written into every footer that carries none of its own. Without it no mailbox can go live. |
| `NOD_COLD_GUIDE` | `etc/cold-guide-en.md` | The path of your own cold email guide, read by the drafter in place of the default one. The guide is read once: restart after editing it. |
| `NOD_REPLY_OPTOUT_LINE` | `false` | Adds "Reply 'stop' and we will not write again." under the signature of each answer. |

The recipient policy is checked when a contact is created, when an email is drafted, reviewed and answered, and again right before it is sent, so tightening it stops emails that were already approved. `block_eu` does not cover the EEA countries outside the EU, the United Kingdom or Switzerland. The policy is a mechanism and gives no legal advice: gate item G5 asks you to write down what the law of each country you write to requires.

Your company name and the footer text are edited in the panel (Settings). What each campaign offers and the proof it may use are fields of the campaign. The drafter writes nothing for a campaign with no offer, and with no proof the emails carry none: it never invents clients, results or numbers.

A file named by a setting (your guide, the mail credentials file, a key file) goes in `etc/local/`, which git ignores: `NOD_COLD_GUIDE=etc/local/my-guide.md`. With Docker that folder is the only one the containers see, read-only, and the files in it must be readable by user id 10001 (`chmod 644`, or `chown 10001`).

## What does the work

| Setting | Default | Values |
|---|---|---|
| `NOD_DRAFTER` | `disabled` | `disabled`, `dry_run` (a fixed sample text), `llm` |
| `NOD_CONTACT_PROVIDER` | `manual` | `disabled`, `dry_run` (an invented person at `dry-run.invalid`), `manual` (you add contacts in the panel), `web_team` (the model reads the company's team page) |
| `NOD_CONTACT_SEARCH_DAILY_CAP` | `30` | Provider lookups per day. |
| `NOD_EMAIL_VERIFIER` | `disabled` | `disabled`, `dry_run`, `bouncer` (needs `NOD_EMAIL_VERIFIER_KEY`). With no verifier, a contact found automatically is never ready to be written to. |
| `NOD_EMAIL_VERIFIER_COST_USD` | `0` | What one check costs, recorded with each check. |
| `NOD_MAIL_READER` | `disabled` | `disabled`, `dry_run` (reads `.eml` files from `var/dryrun-inbox`), `provider` (the real mailbox) |
| `NOD_REPLY_CLASSIFIER` | `dry_run` | `dry_run` (keyword rules), `llm` |

The template `etc/nod.env.example` sets the dry-run value for each, which is what the demo uses.

## Language model

One interface serves the drafter, the reply classifier and the team page lookup. There are two tiers: `strong` writes and humanizes drafts, `cheap` classifies replies and reads team pages. Only the prompt is sent to the provider.

| Setting | Meaning |
|---|---|
| `NOD_LLM_PROVIDER` | `none` (default), `anthropic`, `openai`, `ollama`. |
| `NOD_LLM_BASE_URL` | Optional. Defaults: `https://api.anthropic.com`, `https://api.openai.com/v1`, `http://127.0.0.1:11434/v1` (Ollama). Set it for a proxy or another OpenAI-compatible server (vLLM, LM Studio, OpenRouter). |
| `NOD_LLM_API_KEY` | The provider key. Required for `anthropic` and `openai`. Leave it empty for `ollama`: no `Authorization` header is sent. |
| `NOD_LLM_MODEL` | The strong-tier model. Required when anything uses the model. |
| `NOD_LLM_CHEAP_MODEL` | The cheap-tier model. Defaults to `NOD_LLM_MODEL`. |
| `NOD_LLM_PRICE_STRONG`, `NOD_LLM_PRICE_CHEAP` | Optional `input/output` price in USD per million tokens, such as `3.00/15.00`. Without it the cost of a call is stored as unknown. |

`openai` always needs a key. For a local OpenAI-compatible server that asks for none (vLLM, LM Studio), use `openai` with its base URL and any placeholder key, or use `ollama` with that base URL, which sends no key at all.

On OpenAI's own API the call sends `max_completion_tokens`; on any other base URL it sends `max_tokens`.

Ollama and many proxies report no token usage. The draft is still saved; the call is recorded with 0 tokens and an unknown cost.

From a Docker container, an Ollama running on the host is at `http://host.docker.internal:11434/v1`.

## Mail

`NOD_MAIL_PROVIDER` picks how mail leaves, for every mailbox: `none` (default), `microsoft`, `google` or `smtp`.

### Microsoft 365

Microsoft Graph with the client-credentials flow.

| Setting | Meaning |
|---|---|
| `NOD_MAIL_TENANT` | The tenant id or its domain. |
| `NOD_MAIL_CLIENT_ID` | The application id. |
| `NOD_MAIL_CLIENT_SECRET` | The application secret. |
| `NOD_MAIL_USER` | The default mailbox: its address or object id. |

### Google Workspace

A service account with domain-wide delegation.

| Setting | Meaning |
|---|---|
| `NOD_MAIL_SERVICE_ACCOUNT_JSON` | The path of the service account key file. |
| `NOD_MAIL_USER` | The mailbox it acts as by default. |

### SMTP and IMAP

| Setting | Meaning |
|---|---|
| `NOD_MAIL_SMTP_HOST` | The server host. Required for `smtp`. |
| `NOD_MAIL_SMTP_PORT` | Default `587`. |
| `NOD_MAIL_SMTP_SECURITY` | `starttls` (default: the connection must upgrade before the login) or `tls` (TLS from the start, usually port `465`). |
| `NOD_MAIL_CREDENTIALS_FILE` | The path of a JSON file with one login per mailbox. Required for `smtp`. |
| `NOD_MAIL_IMAP_HOST` | The IMAP server. Required for `NOD_MAIL_READER=provider` and for `NOD_MAIL_SAVE_SENT`. |
| `NOD_MAIL_IMAP_PORT` | Default `993`. IMAP is always TLS. |
| `NOD_MAIL_IMAP_SENT_FOLDER` | The sent folder. When empty: the folder the server flags `\Sent`, else `Sent`. |
| `NOD_MAIL_SAVE_SENT` | Default `false`. When `true`, each accepted message is also appended to the sent folder, for servers that keep no copy of mail sent through SMTP. |

The credentials file maps each mailbox address to its login. `username` is optional and defaults to the address:

```
{
  "sender@send.example.com": {"password": "<password>"},
  "other@send.example.com": {"username": "smtp-user", "password": "<password>"}
}
```

Every mailbox you switch to `live` needs an entry.

How sending behaves: if the connection drops after the message was handed to the server, the send is recorded as uncertain, never as failed, so the same email is not sent twice. The worker then looks for its `Message-ID` in the sent folder. Found means it went out. Not found, or any IMAP error, leaves it uncertain for you to decide. A server that keeps no copy needs `NOD_MAIL_SAVE_SENT=true` for that lookup to find anything.

How reading behaves:

- Folders are opened read-only and mail is fetched with `BODY.PEEK[]`, so nothing in the mailbox is marked as seen or changed.
- The first run starts at the newest message and reads nothing old. If the server resets `UIDVALIDITY` (a mailbox rebuilt or migrated), the reader starts again at the newest message and logs it. It never replays the mailbox as new replies.
- At most 50 messages are read per run. A message that cannot be parsed is skipped.
- A mailbox with no entry in the credentials file has no reader and is skipped with a warning.

## Panel and public host

| Setting | Default | What it does |
|---|---|---|
| `NOD_COOKIE_SECURE` | `true` | Set `false` only while you open the panel over plain http on your own machine. |
| `NOD_PUBLIC_PANEL_URL` | `http://127.0.0.1:8400` | The address you reach the panel at. |
| `NOD_UNSUBSCRIBE_BASE_URL` | `http://127.0.0.1:8400` | Where the unsubscribe link in every footer points. Live sending needs a public https address. |
| `NOD_PUBLIC_HOST` | none | The bare host name of the public unsubscribe page. When set, that host answers `/u/<token>` and nothing else. |
| `NOD_TEST_RECIPIENTS` | none | Your own addresses, separated by commas. While the gate is open, a live mailbox may write to these and to nobody else. |
| `NOD_SESSION_IDLE_HOURS` | `12` | When an idle panel session ends. |
| `NOD_LOGIN_ATTEMPTS_PER_MINUTE` | `5` | The login rate limit. |

The server listens on `127.0.0.1:8400` and refuses any other bind address. The container image is the one exception: it sets `NOD_CONTAINER=1` in its own environment, the server listens on every interface inside the container, and the compose file publishes the port on the host's loopback address only. A settings file cannot turn that flag on.

## Database and files

| Setting | Default | What it does |
|---|---|---|
| `NOD_DATABASE_URL` | none | The application's database login. Set by the compose file with Docker, written by `nod bootstrap-db` on a server. |
| `NOD_MIGRATIONS_DATABASE_URL` | none | The schema owner's login, used by `nod migrate`, `backup` and `restore` only. On a server it lives in `etc/migrations.env`, readable by root alone. |
| `NOD_LOG_DIR` | `var/logs` | JSON logs, one file per process. |
| `NOD_DRYRUN_OUTBOX`, `NOD_DRYRUN_INBOX`, `NOD_DRYRUN_SENT` | under `var/` | The folders of the dry-run sender and reader. |
| `NOD_WORKER_BEAT_SECONDS` | `30` | How often the worker looks for due jobs. |

With Docker, `NOD_PORT` in your shell (or in a `.env` file next to `docker-compose.yml`) changes the port the panel is published on: `NOD_PORT=8500 docker compose up -d`.
