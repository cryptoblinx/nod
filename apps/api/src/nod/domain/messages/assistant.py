"""Who signs the agent's answers: one name per mailbox, and whether the opt-out line goes in.

`NOD_ASSISTANT_NAME` is a comma list. An entry without `=` is the name for every mailbox; an entry
`address=Name` is the name for that mailbox alone and wins over the bare one. There is no name in
code: a mailbox with none cannot answer, and nobody answers without `NOD_OWNER_NAME`.
`ReplySigning` is what the places that build an answer's block receive, so the name is always
resolved by the mailbox the message leaves from.

A parse error carries a fixed message and never the text it refused: the value is configuration
and a validation error is printed in logs.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from nod.domain.legal.addresses import InvalidAddress, normalize_address

MAX_ASSISTANT_NAME_CHARS = 60
# One line, added by code as the last line of the block and inside the content hash, only when
# `NOD_REPLY_OPTOUT_LINE` is on. A bare "stop" back is an opt-out for the classifier.
OPTOUT_LINE = "Reply 'stop' and we will not write again."
REFUSED = (
    "assistant names must be a name for every mailbox, address=name pairs, or both, separated "
    f"by commas; a name is one printable line of 1 to {MAX_ASSISTANT_NAME_CHARS} characters"
)


class AssistantNamesError(ValueError):
    def __init__(self) -> None:
        super().__init__(REFUSED)


@dataclass(frozen=True)
class AssistantNames:
    default: str | None = None
    by_mailbox: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))

    @property
    def configured(self) -> bool:
        """Whether any mailbox may have a name: a bare one, or at least one pair."""
        return self.default is not None or bool(self.by_mailbox)

    def for_mailbox(self, address: str) -> str | None:
        """The pair for the address, else the bare name, else None."""
        try:
            key = normalize_address(address)
        except InvalidAddress:
            return self.default
        return self.by_mailbox.get(key, self.default)


@dataclass(frozen=True)
class ReplySigning:
    """`owner_name` is the person the agent works for (`NOD_OWNER_NAME`), named in its
    presentation line. Without it no mailbox can answer, whatever names it has."""

    names: AssistantNames
    optout_line: bool = False
    owner_name: str | None = None

    @property
    def configured(self) -> bool:
        """Whether any mailbox could answer: an owner to name, and a name for some mailbox."""
        return self.owner_name is not None and self.names.configured

    def name_for(self, address: str) -> str | None:
        return self.names.for_mailbox(address)


NO_SIGNING = ReplySigning(AssistantNames())


def _name(value: str) -> str:
    name = value.strip()
    if not name or len(name) > MAX_ASSISTANT_NAME_CHARS or not name.isprintable():
        raise AssistantNamesError
    return name


def parse_assistant_names(raw: str | None) -> AssistantNames:
    default: str | None = None
    pairs: dict[str, str] = {}
    for entry in (raw or "").split(","):
        if not entry.strip():
            continue
        address, separator, name = entry.partition("=")
        if not separator:
            if default is not None:
                raise AssistantNamesError
            default = _name(address)
            continue
        try:
            key = normalize_address(address)
        except InvalidAddress:
            raise AssistantNamesError from None
        if key in pairs:
            raise AssistantNamesError
        pairs[key] = _name(name)
    return AssistantNames(default, MappingProxyType(pairs))
