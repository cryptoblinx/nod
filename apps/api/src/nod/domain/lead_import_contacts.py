"""The person a sheet row brings becomes the lead's contact once nod has taken the lead.

The lead is the nod lead the row made (`lead_import_rows.lead_id`). Same door and same rules as a
contact the owner adds by hand (`contacts.add_manual`: region, suppression, no duplicate address),
with the sheet as its written source. It runs right after the leads are taken, so the row's person
fills the pending contact before any provider is asked. A row whose company was a lead already is
left alone (the lead's own contact search decides), and so is a lead that is no longer open to
cold mail: a discarded lead never gets a new contact. A row without a person has nothing to add:
its contact stays pending for the contact search.
Each row is tried once; a refusal is written on the row and the lead keeps its pending contact.
The caller commits.
"""

import logging
from datetime import datetime

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from nod.adapters.calls import CallRecorder
from nod.adapters.verifier import EmailVerifier
from nod.db.models import Contact, Lead, LeadImport, LeadImportRow
from nod.domain.contacts import ContactRejected, add_manual
from nod.domain.leads import MAILABLE
from nod.domain.legal.addresses import InvalidAddress

log = logging.getLogger("nod.lead_import")

ADDED = "ready"
INVALID = "invalid_email"
FAILED = "error"
# One run never holds its transaction open for more verifier calls than this.
MAX_PER_RUN = 200


def sheet_source(filename: str) -> str:
    return f"sheet {filename}"


def apply_sheet_contacts(
    db: Session,
    now: datetime,
    *,
    verifier: EmailVerifier,
    recorder: CallRecorder,
    test_recipients: tuple[str, ...] = (),
) -> dict[str, int]:
    counts = {"added": 0, "refused": 0}
    taken = exists().where(Contact.lead_id == Lead.id)
    pending = db.execute(
        select(LeadImportRow, LeadImport.filename, LeadImport.created_by, Lead.id)
        .join(LeadImport, LeadImport.id == LeadImportRow.import_id)
        .join(Lead, Lead.id == LeadImportRow.lead_id)
        .where(
            LeadImportRow.email.is_not(None),
            LeadImportRow.contact_result.is_(None),
            # The lead this very row made, not one that was there before the sheet.
            Lead.signal_url == LeadImportRow.link,
            Lead.status.in_(MAILABLE),
            taken,
        )
        .order_by(LeadImportRow.id)
        .limit(MAX_PER_RUN)
    ).all()
    for row, filename, created_by, lead_id in pending:
        try:
            # A savepoint: a refusal or a clash on the address leaves the other rows untouched.
            with db.begin_nested():
                contact = add_manual(
                    db,
                    lead_id=lead_id,
                    name=row.person,
                    job_title=row.job_title,
                    job_level=None,
                    email=row.email,
                    source_detail=sheet_source(filename),
                    linkedin_url=None,
                    actor=created_by,
                    now=now,
                    verifier=verifier,
                    recorder=recorder,
                    test_recipients=test_recipients,
                )
        except ContactRejected as exc:
            row.contact_result = exc.reason
            counts["refused"] += 1
        except InvalidAddress:  # the preview checked it, so the rules changed since
            row.contact_result = INVALID
            counts["refused"] += 1
        except Exception as exc:
            # Anything else (the verifier, a lead that was removed, a clash on the address): the
            # row is marked and the run goes on. Left unmarked it would be first in every run and
            # no later row would ever get its contact. The class only: a message can carry data.
            log.warning("sheet contact failed row=%d error=%s", row.id, type(exc).__name__)
            row.contact_result = FAILED
            counts["refused"] += 1
        else:
            row.contact_id = contact.id
            row.contact_result = ADDED
            counts["added"] += 1
    db.flush()
    # Ids and counts only, never an address.
    log.info("sheet contacts added=%d refused=%d", counts["added"], counts["refused"])
    return counts
