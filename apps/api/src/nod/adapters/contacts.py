"""Who finds the decision-maker of a lead: nobody (disabled), the owner by hand (manual) or a dry
run.

A provider only returns candidates. Region, source and suppression checks belong to
domain.contacts, so every provider goes through the same door.
"""

from dataclasses import dataclass
from typing import Protocol

from nod.adapters.calls import CallRecorder
from nod.adapters.llm.base import LLMClient
from nod.adapters.llm.factory import build_llm_client
from nod.config import Settings
from nod.domain.drafting.drafter import LeadContext


@dataclass(frozen=True)
class FoundContact:
    name: str
    job_title: str | None
    job_level: str | None
    email: str
    email_verified: bool
    source: str
    source_detail: str
    linkedin_url: str | None
    country: str | None


class ProviderUnavailable(RuntimeError):
    """The provider could not do its job (model provider or network down): that is not a result.

    Only for OUR infrastructure (the model provider). The message is constant.
    `search_contacts` skips the contact without counting a lookup or an attempt and ends the run.
    """

    def __init__(self) -> None:
        super().__init__("the contact provider is unavailable")


class SiteUnreachable(ValueError):
    """The lead's own site could not be read at all (refused, timed out, no such name).

    That is a result about the lead, not an outage: `search_contacts` parks the contact for the day
    as `site_unreachable`, counts the lookup and the attempt, and goes on with the next one.
    """

    def __init__(self) -> None:
        super().__init__("the lead's site could not be read")


class ContactProvider(Protocol):
    name: str

    def find(self, lead: LeadContext, target_title: str | None) -> list[FoundContact]: ...


class DisabledContactProvider:
    name = "disabled"

    def find(self, lead: LeadContext, target_title: str | None) -> list[FoundContact]:
        return []


class ManualContactProvider:
    """Finds nothing on its own: the owner types the decision-maker in the web."""

    name = "manual"

    def find(self, lead: LeadContext, target_title: str | None) -> list[FoundContact]:
        return []


class DryRunContactProvider:
    """An invented owner at the reserved `.invalid` domain, which can never receive mail."""

    name = "dry_run"

    def find(self, lead: LeadContext, target_title: str | None) -> list[FoundContact]:
        return [
            FoundContact(
                name="Dry Run Owner",
                job_title="Owner",
                job_level="business_owner",
                email=f"owner.{lead.lead_id.hex[:8]}@dry-run.invalid",
                email_verified=True,
                source="dry_run",
                source_detail="dry-run provider",
                linkedin_url=None,
                country=lead.country,
            )
        ]


def build_contact_provider(
    settings: Settings,
    client: LLMClient | None = None,
    recorder: CallRecorder | None = None,
) -> ContactProvider:
    """The provider the settings name; `web_team` needs a recorder, and a client if none given."""
    if settings.contact_provider == "dry_run":
        return DryRunContactProvider()
    if settings.contact_provider == "disabled":
        return DisabledContactProvider()
    if settings.contact_provider == "web_team":
        if recorder is None:
            raise ValueError("the web_team provider needs a call recorder")
        # Imported here: contacts_web imports FoundContact from this module.
        from nod.adapters.contacts_web import WebTeamContactProvider

        return WebTeamContactProvider(client or build_llm_client(settings), recorder)
    return ManualContactProvider()
