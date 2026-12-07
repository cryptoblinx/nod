# Going live

A mailbox in `live` mode sends real email. nod refuses the switch until the six gate checks are ticked in the panel (Settings, "Live-sending gate") and the settings below are in place. Until then a live mailbox may write only to the addresses in `NOD_TEST_RECIPIENTS`, which is how you test delivery with your own inboxes.

Do the steps in order. Each gate item has a guide in the panel that says what must be true and how to check it.

## 1. A sending domain and a mailbox

Send from a domain that is not your company's main domain, on a separate tenant or project at your mail provider. If the provider suspends it, your everyday mail keeps working.

- G1: read your provider's usage policy and accept the risk of suspension in writing.
- G2: buy the plan, create the mailbox, and put its credentials in `etc/nod.env` (see [configuration.md](configuration.md), Mail).

Add the mailbox in the panel with the same address, in `dry_run` first.

## 2. Your postal address

Commercial email laws ask for a real postal address in every message.

- Set `NOD_POSTAL_ADDRESS`. It is required for live sending. A footer version saved in the panel may carry its own address, which then wins for the emails that use it.
- G3: confirm the company signs every email with it.

## 3. Who you are

Set `NOD_OWNER_NAME` and `NOD_ASSISTANT_NAME`. The agent that answers replies always says it is an AI agent and names the person it works for. Without both names no mailbox goes live.

## 4. A public unsubscribe page

The link in each footer must open from anywhere, over https, while the panel stays private.

1. Point a host name, for example `unsubscribe.example.com`, at the machine that runs nod.
2. Put a reverse proxy in front that has a certificate for that name and forwards only `/u/*` to `127.0.0.1:8400`, with the original `Host` header. `etc/caddy/Caddyfile.example` is a working Caddy configuration that answers 404 for every other path.
3. Set `NOD_PUBLIC_HOST=unsubscribe.example.com` and `NOD_UNSUBSCRIBE_BASE_URL=https://unsubscribe.example.com`.

With `NOD_PUBLIC_HOST` set, nod itself answers only `/u/<token>` on that host, so a mistake in the proxy does not expose the panel.

nod will not start with a live mailbox while the unsubscribe address is loopback, plain http, or on a host other than `NOD_PUBLIC_HOST`.

## 5. Deliverability

- G4: SPF, DKIM and DMARC pass for the sending domain. Send a real test to a Gmail and an Outlook inbox of yours (list them in `NOD_TEST_RECIPIENTS`) and check that the `Message-ID` and `List-Unsubscribe` headers arrive unchanged.

## 6. The law

- G5: write down your conclusion on the rules that apply to you: the commercial email law of every country you write to (CAN-SPAM, GDPR and ePrivacy, CASL and others) and the rules on messages written by AI (the EU AI Act, for example). Set `NOD_RECIPIENT_POLICY` to match it.

nod cannot make this judgment for you, and nothing in this repository is legal advice.

## 7. Unsubscribe, tested from outside

- G6: from a network that is not yours, open the link in a test email. Opening it must not unsubscribe; the button must; the one-click POST that mail clients send must. Then check that the next email to that address is dropped. Load any suppression list you already have.

## 8. Switch the mailbox to live

Real sending starts from a database that never held the demo: while the demo mailbox exists, no mailbox can go live. In the panel, open the mailbox and choose `live`. The checklist there shows what is still missing. A new live mailbox starts with a small daily number and ramps up; the cap you set (30 by default) is the ceiling.

Emails are still held for your approval. Autonomy is a separate level for each kind of action (cold emails, answers to replies). nod proposes it after 50 approvals in a row with no correction, and you can decline or postpone it.

## Stopping

The pause control in the panel stops all sending at once. Setting a mailbox back to `dry_run` or `disabled` takes effect on the next send. Tightening `NOD_RECIPIENT_POLICY` stops approved emails that no longer pass it.
