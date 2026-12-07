# Known limitations

What version 0.1.0 does not do, or does only for the case it was first built for. None of these lets an email leave without approval or reach someone on the suppression list.

## Leads and import

- The lead sheet must have a `state` column even when no row is in the United States; leave it empty there. The column is stored as `us_state`.
- For a row outside the United States, the import preview and the uploaded-sheet table show the country and not the free-text region.
- The import template has no example row outside the United States.
- The preview shows the default country on a row whose own country was refused as invalid.
- Looking up an existing lead by company name misses names that differ only in double spaces, and can match a company of the same name that has another website.
- The only legal basis the database accepts for a contact is named `can_spam_opt_out`, whatever the country.

## Recipient policy

- `block_eu` covers the 27 EU member states, their country domains and `.eu`. It does not cover Iceland, Liechtenstein, Norway, the United Kingdom or Switzerland.
- A recipient whose country is unknown passes under `any` and `block_eu`.

## Writing

- The humanizer pass uses the English guide for Spanish campaigns too.
- Your own cold guide (`NOD_COLD_GUIDE`) is read once per process. Restart after editing it.
- The campaign list shows the offer and not the proof.
- The reply agent's first line tells people to reply with the owner's name to reach them, and no classifier treats that name as a keyword. Such a reply is classified by its other words and shown to you like any reply.

## SMTP and IMAP

- Bodies with 8-bit characters are sent without the `BODY=8BITMIME` parameter.
- A header block that mixes UTF-8 and Latin-1 is decoded as a whole.
- The sent folder found by name (no `\Sent` flag on the server) is remembered for the life of the process.
- The key that counts how often a message was refused does not include `UIDVALIDITY`.
- An email with no usable From or To is retried until the mailbox pauses itself for repeated send errors.

## Language model cost

- A cost reported by the provider in its reply (OpenRouter's `usage.cost`) is not read. Set `NOD_LLM_PRICE_*` to have costs.
- "Cost per lead" does not say when some of the calls behind it had no known cost.

## Running it

- A database that held the demo can never send real mail: start again with an empty one.
- The Docker setup uses one database login for everything. The split between an owner login and an application login exists on the Linux server path only.
- There is no installer for Windows services. On Windows, use Docker.
- `nod backup` and `nod restore` are not available inside the container image, which has no PostgreSQL client. Use `pg_dump` from the `db` container.
- The Caddy rate limit for the unsubscribe page needs a third-party module and is commented out in the example.
- Panel sign-in is one admin account with a password. There are no roles and no second factor: keep the panel off public addresses.
