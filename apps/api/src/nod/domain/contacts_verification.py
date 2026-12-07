"""Asking the verifier about one address and recording the check.

Every call to a verifier leaves one `verify` row in agent_calls, in its own transaction: the
check was paid for even if the contact's transaction rolls back. A disabled verifier is never
passed here (domain.contacts decides first), so it is not recorded. A verifier that fails reads as
`unknown`, so a provider outage can never make an address ready. Logs carry the verifier's
name and the error type, never the address or the error text (a provider's message can echo the
request).
"""

import logging
from decimal import Decimal

from nod.adapters.calls import CallRecorder
from nod.adapters.verifier import EmailVerifier, Verification

log = logging.getLogger("nod.contacts")

COMMAND = "verify"


def run_verifier(verifier: EmailVerifier, recorder: CallRecorder, email: str) -> Verification:
    try:
        verdict = Verification(verifier.verify(email))
    except Exception as exc:
        log.warning("address check failed verifier=%s error=%s", verifier.name, type(exc).__name__)
        recorder.record(
            command=COMMAND,
            message_id=None,
            reply=None,
            ok=False,
            model=verifier.name,
            cost_usd=Decimal(0),
        )
        return Verification.UNKNOWN
    recorder.record(
        command=COMMAND,
        message_id=None,
        reply=None,
        ok=True,
        model=verifier.name,
        cost_usd=verifier.cost_usd,
    )
    return verdict
