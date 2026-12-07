"""The fixed rules for the agent's answers to a reply.

Kept apart from `replying.py` so the send guards can read the numbers without importing the
drafting job. `replying` re-exports them.
"""

import re

from nod.adapters import quotes

# A reply the classifier marked with one of these is never answered by the agent.
HANDOFF_TRIGGERS = ("wants_human", "uncertain")
# The replies that are a person talking in the thread. Out-of-office, bounces and opt-outs are
# not: they never count as "a newer reply" for the agent.
CONVERSATIONAL = ("interested", "not_interested", "uncertain", "wants_human")
# The agent answers a thread twice; the next reply of the prospect goes to the owner.
MAX_AGENT_TURNS = 2
# Answers one mailbox may send on its local day, whatever the cold cap and ramp say.
MAX_REPLIES_PER_DAY = 10
# Words that mean a person has to answer: a call, a meeting, money, a contract, a complaint.
# Whole words, case-insensitive, with their usual endings; the cost of a false match is that
# The owner answers instead of the agent.
HANDOFF_WORDS = ("call", "meeting", "price", "pricing", "cost", "contract", "complain")
RE_HANDOFF_TEXT = re.compile(
    r"\b(?:calls?|called|calling|meetings?|prices?|priced|pricing|costs?|costing|contracts?"
    r"|complain(?:s|ed|ing|t|ts)?)\b",
    re.IGNORECASE,
)
HANDOFF_BY_TEXT = "body"
HANDOFF_BY_TURNS = "turns"


def without_quotes(text: str) -> str:
    """The prospect's own words: the reply with the quoted thread and the signature cut, by the
    one quote stripper every classifier uses (`quotes.strip`). Words written below a
    quote are kept, so a price or call question there still reaches the owner. The whole text
    when nothing is left: a trigger in it then hands the thread to the owner, the safe side.
    """
    return quotes.strip(text) or text.strip()


def asks_for_a_person(text: str) -> bool:
    """Whether the reply, quotes removed, names a call, meeting, price, contract or complaint."""
    return RE_HANDOFF_TEXT.search(without_quotes(text)) is not None
