import argparse

from nod import clock
from nod.cli.common import db_session
from nod.cli.errors import CliError
from nod.domain import demo

NEXT_STEPS = """\
Demo data created: one dry-run mailbox, the campaign "{campaign}" and {leads} invented companies.

What happens next, with the settings of etc/nod.env.example (everything in dry-run):
  1. The worker finds a contact for each company, writes a draft and, once a day at 07:00,
     puts the drafts in the review queue. To see them now, run these four in order:
       nod run-job take_leads
       nod run-job find_contacts
       nod run-job draft
       nod run-job review
  2. Open the panel, go to Review and approve an email.
  3. The worker "sends" it: a .eml file appears under var/dryrun-outbox.
     Nothing leaves this machine.

Every company and person is invented (example.com and dry-run.invalid)."""


def register(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser(
        "demo", help="Fill an empty database with an invented dry-run campaign to try nod with"
    )
    parser.set_defaults(handler=run_demo)


def run_demo(_args: argparse.Namespace) -> int:
    with db_session() as db:
        try:
            result = demo.seed(db, now=clock.now())
        except demo.DemoRefused as exc:
            raise CliError(str(exc)) from exc
        db.commit()
    print(NEXT_STEPS.format(campaign=demo.CAMPAIGN_NAME, leads=result.leads))
    return 0
