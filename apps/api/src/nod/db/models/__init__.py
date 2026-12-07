"""Importing this package registers every table on Base.metadata."""

from nod.db.models.agent_calls import AgentCall
from nod.db.models.audit import AuditEvent
from nod.db.models.auth import User, UserSession
from nod.db.models.autonomy import Autonomy
from nod.db.models.campaigns import Campaign, Sequence, SequenceStep
from nod.db.models.contacts import Contact
from nod.db.models.control import AppSettings, GateItem
from nod.db.models.imports import LeadImport, LeadImportRow
from nod.db.models.inbox import Outcome, Reply
from nod.db.models.jobs import JobRun
from nod.db.models.leads import Lead
from nod.db.models.lessons import Lesson
from nod.db.models.messages import Footer, Message
from nod.db.models.sending import Mailbox, SendCounter, Suppression
from nod.db.models.worker import WorkerHeartbeat

__all__ = [
    "AgentCall",
    "AppSettings",
    "AuditEvent",
    "Autonomy",
    "Campaign",
    "Contact",
    "Footer",
    "GateItem",
    "JobRun",
    "LeadImport",
    "LeadImportRow",
    "Lead",
    "Lesson",
    "Mailbox",
    "Message",
    "Outcome",
    "Reply",
    "SendCounter",
    "Sequence",
    "SequenceStep",
    "Suppression",
    "User",
    "UserSession",
    "WorkerHeartbeat",
]
