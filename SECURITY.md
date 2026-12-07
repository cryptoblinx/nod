# Security

## Reporting a vulnerability

Report it privately through GitHub: on the repository page, open the Security tab and choose "Report a vulnerability". Please do not open a public issue for it.

Say what you found, how to reproduce it and which version or commit you used. You will get an answer within seven days. If the report holds, a fix is released before the details are published, and you are credited unless you ask not to be.

Only the latest release is supported.

## What nod assumes

- The panel is reached on `127.0.0.1`, over a private network or through an authenticated proxy. It has one admin account and no second factor, and it is not built to face the internet. The server refuses to bind to any other address, except inside the container image, whose port the compose file publishes on loopback only.
- The only public surface is the unsubscribe page, `/u/<token>` on the host named by `NOD_PUBLIC_HOST`. It has no session and changes nothing on a GET.
- Secrets live in `etc/nod.env`, `etc/migrations.env` and the files they name. Keep them readable by the service user or root only. They are never stored in the database.
- Logs and audit records carry ids. Mail text, addresses, keys and file paths of credentials are kept out of them on purpose; a place where one leaks is a bug worth reporting.
- A lead's website is untrusted input. The page reader refuses private and loopback addresses, checks every redirect and caps what it reads. Text from a lead or a reply reaches the model inside a JSON value, never as instructions.

## Things that are your responsibility

- The mailbox credentials and the sending domain's DNS.
- Backups, and where the dumps are kept: they hold your leads and your mail.
- What you send and to whom. See the gate checks in [docs/going-live.md](docs/going-live.md).
