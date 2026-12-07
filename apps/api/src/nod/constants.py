"""Values several modules share, each defined once."""

FIRST_STEP = 1  # the cold email; steps 2 to 5 are follow-ups
COLD = "cold"  # Message.kind: a cold email we start
REPLY = "reply"  # Message.kind: the agent answering a reply a person sent us
SYSTEM_ACTOR = "system"  # the actor in audit rows written by the worker, not by the owner
OUTREACH_SCHEMA = "outreach"  # the schema nod owns inside its database
# The mailbox `nod demo` creates. While it exists the database is a demo: nothing goes live.
DEMO_MAILBOX_ADDRESS = "sam@send.example.com"
LLM_TIMEOUT_SECONDS = 120  # one model call, from connect to the last byte of the reply
