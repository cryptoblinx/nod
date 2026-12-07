"""Baseline: the whole outreach schema in one revision.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-07

The whole schema, written out once: tables,
sequences, defaults, constraints, indexes and the seed rows. It needs nothing but the `outreach`
schema itself.
"""

from alembic import op

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None

# Tables, in an order each can be created in.
TABLES = (
    """
CREATE TABLE outreach.agent_calls (
    id bigint NOT NULL,
    ts timestamp with time zone DEFAULT now() NOT NULL,
    model character varying(200) NOT NULL,
    command character varying(24) NOT NULL,
    message_id bigint,
    tokens_in integer DEFAULT 0 NOT NULL,
    tokens_out integer DEFAULT 0 NOT NULL,
    cost_usd numeric(12,6),
    ok boolean NOT NULL,
    CONSTRAINT ck_agent_calls_command_value CHECK ((command IN ('write_draft', 'humanize', 'classify_reply', 'verify', 'extract_person'))),
    CONSTRAINT ck_agent_calls_usage_non_negative CHECK (((tokens_in >= 0) AND (tokens_out >= 0) AND (cost_usd >= (0)::numeric)))
)
    """,
    """
CREATE TABLE outreach.audit_events (
    id bigint NOT NULL,
    at timestamp with time zone NOT NULL,
    actor character varying(80) NOT NULL,
    action character varying(64) NOT NULL,
    entity character varying(64),
    entity_id character varying(64),
    details jsonb NOT NULL
)
    """,
    """
CREATE TABLE outreach.autonomy (
    id integer NOT NULL,
    action character varying(24) NOT NULL,
    level character varying(16) NOT NULL,
    clean_approvals integer DEFAULT 0 NOT NULL,
    proposed_at timestamp with time zone,
    frozen boolean DEFAULT false NOT NULL,
    since timestamp with time zone DEFAULT now() NOT NULL,
    change_reason character varying(32) NOT NULL,
    changed_by character varying(80) NOT NULL,
    proposal_snoozed_at timestamp with time zone,
    CONSTRAINT ck_autonomy_action_value CHECK ((action IN ('send_email', 'classify_reply', 'reply_email'))),
    CONSTRAINT ck_autonomy_clean_approvals_non_negative CHECK ((clean_approvals >= 0)),
    CONSTRAINT ck_autonomy_level_value CHECK ((level IN ('with_approval', 'autonomous')))
)
    """,
    """
CREATE TABLE outreach.campaigns (
    id integer NOT NULL,
    name text NOT NULL,
    playbook text NOT NULL,
    segment character varying(32),
    mailbox_id integer NOT NULL,
    window_start time without time zone DEFAULT '08:00:00'::time without time zone NOT NULL,
    window_end time without time zone DEFAULT '17:00:00'::time without time zone NOT NULL,
    weekdays smallint[] DEFAULT '{1,2,3,4,5}'::smallint[] NOT NULL,
    default_timezone text DEFAULT 'UTC'::text NOT NULL,
    daily_limit integer DEFAULT 25 NOT NULL,
    target_title text,
    signature text,
    offer text,
    proof text,
    language character(2) DEFAULT 'en'::bpchar NOT NULL,
    diagnostic_script_ready boolean DEFAULT false NOT NULL,
    status character varying(16) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_campaigns_status_value CHECK ((status IN ('active', 'paused'))),
    CONSTRAINT ck_campaigns_language_value CHECK ((language = ANY (ARRAY['en'::bpchar, 'es'::bpchar]))),
    CONSTRAINT ck_campaigns_daily_limit_positive CHECK ((daily_limit > 0)),
    CONSTRAINT ck_campaigns_window_order CHECK ((window_start < window_end))
)
    """,
    """
CREATE TABLE outreach.leads (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    campaign_id integer NOT NULL,
    company text NOT NULL,
    website text,
    country character(2) DEFAULT 'US'::bpchar NOT NULL,
    region text,
    city text,
    employees integer,
    status text DEFAULT 'qualified'::text NOT NULL,
    status_reason text,
    signal_title text,
    signal_url text,
    signal_summary text,
    person_hint text,
    origin text NOT NULL,
    dedupe_key text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_leads_origin_value CHECK ((origin IN ('import', 'test'))),
    CONSTRAINT ck_leads_status_value CHECK ((status IN ('qualified', 'contacted', 'replied', 'meeting', 'discarded')))
)
    """,
    """
CREATE TABLE outreach.contacts (
    id bigint NOT NULL,
    lead_id uuid NOT NULL,
    campaign_id integer NOT NULL,
    name text,
    job_title text,
    job_level character varying(16),
    email character varying(320),
    email_verified boolean DEFAULT false NOT NULL,
    linkedin_url text,
    source character varying(16),
    source_detail text,
    legal_basis character varying(32) DEFAULT 'can_spam_opt_out'::character varying NOT NULL,
    country character(2) NOT NULL,
    us_state character(2),
    status character varying(24) NOT NULL,
    rejection_reason character varying(32),
    unsubscribe_token character varying(64) NOT NULL,
    variant character(1),
    sequence_stopped_at timestamp with time zone,
    stop_reason character varying(32),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    verification character varying(24) DEFAULT 'unverified'::character varying NOT NULL,
    search_attempts smallint DEFAULT 0 NOT NULL,
    agent_stopped_at timestamp with time zone,
    CONSTRAINT ck_contacts_country_format CHECK ((country ~ '^[A-Z]{2}$'::text)),
    CONSTRAINT ck_contacts_email_normalized CHECK (((email IS NULL) OR ((email)::text = lower(btrim((email)::text))))),
    CONSTRAINT ck_contacts_job_level_value CHECK (((job_level IS NULL) OR (job_level IN ('business_owner', 'coo', 'director', 'manager')))),
    CONSTRAINT ck_contacts_legal_basis_value CHECK (((legal_basis)::text = 'can_spam_opt_out'::text)),
    CONSTRAINT ck_contacts_ready_has_source CHECK ((((status)::text <> 'ready'::text) OR ((email IS NOT NULL) AND (source IS NOT NULL) AND ((((source)::text = 'manual'::text) AND (btrim(COALESCE(source_detail, ''::text)) <> ''::text)) OR (((source)::text <> 'manual'::text) AND (verification IN ('deliverable', 'accept_all'))))))),
    CONSTRAINT ck_contacts_source_value CHECK (((source IS NULL) OR (source IN ('apollo', 'web', 'manual', 'dry_run')))),
    CONSTRAINT ck_contacts_status_value CHECK ((status IN ('awaiting_person', 'ready', 'rejected', 'risky'))),
    CONSTRAINT ck_contacts_verification_value CHECK ((verification IN ('unverified', 'deliverable', 'undeliverable', 'accept_all', 'unknown')))
)
    """,
    """
CREATE TABLE outreach.messages (
    id bigint NOT NULL,
    contact_id bigint NOT NULL,
    campaign_id integer NOT NULL,
    step_id integer,
    step_number smallint NOT NULL,
    mailbox_id integer NOT NULL,
    subject text NOT NULL,
    body text NOT NULL,
    footer_version integer NOT NULL,
    content_hash character(64) NOT NULL,
    approved_hash character(64),
    status character varying(16) NOT NULL,
    problems jsonb DEFAULT '[]'::jsonb NOT NULL,
    redo_note text,
    expires_on date,
    approved_by character varying(8),
    approved_at timestamp with time zone,
    corrected boolean DEFAULT false NOT NULL,
    sample boolean DEFAULT false NOT NULL,
    scheduled_for timestamp with time zone,
    sent_at timestamp with time zone,
    message_id_smtp character varying(255),
    thread_id character varying(255),
    in_reply_to character varying(255),
    reason character varying(64),
    draft_attempts smallint DEFAULT 1 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    kind character varying(16) DEFAULT 'cold'::character varying NOT NULL,
    provider_id character varying(255),
    CONSTRAINT ck_messages_approval_complete CHECK (((status NOT IN ('approved', 'scheduled', 'sending', 'sent', 'uncertain', 'bounced')) OR ((approved_by IS NOT NULL) AND (approved_at IS NOT NULL) AND (approved_hash IS NOT NULL) AND (approved_hash = content_hash) AND (message_id_smtp IS NOT NULL)))),
    CONSTRAINT ck_messages_approved_by_value CHECK (((approved_by IS NULL) OR (approved_by IN ('owner', 'auto')))),
    CONSTRAINT ck_messages_auto_never_corrected CHECK ((((approved_by)::text IS DISTINCT FROM 'auto'::text) OR (NOT corrected))),
    CONSTRAINT ck_messages_status_value CHECK ((status IN ('draft', 'in_review', 'approved', 'scheduled', 'sending', 'sent', 'bounced', 'discarded', 'uncertain'))),
    CONSTRAINT ck_messages_step_number_range CHECK (((step_number >= 1) AND (step_number <= 5))),
    CONSTRAINT ck_messages_scheduled_has_time CHECK ((((status)::text <> 'scheduled'::text) OR (scheduled_for IS NOT NULL))),
    CONSTRAINT ck_messages_sent_has_ts CHECK ((((status)::text <> 'sent'::text) OR (sent_at IS NOT NULL))),
    CONSTRAINT ck_messages_step_matches_kind CHECK ((((kind)::text = 'cold'::text) = (step_id IS NOT NULL))),
    CONSTRAINT ck_messages_kind_value CHECK ((kind IN ('cold', 'reply')))
)
    """,
    """
CREATE TABLE outreach.replies (
    id bigint NOT NULL,
    message_id bigint,
    contact_id bigint,
    message_id_smtp character varying(255) NOT NULL,
    received_at timestamp with time zone NOT NULL,
    classification character varying(24),
    body text NOT NULL,
    handled_at timestamp with time zone,
    handled_by character varying(8),
    CONSTRAINT ck_replies_handled_by_value CHECK (((handled_by IS NULL) OR (handled_by IN ('owner', 'agent', 'manual')))),
    CONSTRAINT ck_replies_classification_value CHECK (((classification IS NULL) OR (classification IN ('interested', 'not_interested', 'unsubscribe', 'do_not_contact', 'out_of_office', 'bounce', 'wants_human', 'uncertain')))),
    CONSTRAINT ck_replies_body_length CHECK ((char_length(body) <= 5000))
)
    """,
    """
CREATE TABLE outreach.outcomes (
    id bigint NOT NULL,
    message_id bigint NOT NULL,
    kind character varying(24) NOT NULL,
    occurred_on date NOT NULL,
    notes text,
    amount numeric(12,2),
    actor character varying(80) NOT NULL,
    CONSTRAINT ck_outcomes_amount_non_negative CHECK (((amount IS NULL) OR (amount >= (0)::numeric))),
    CONSTRAINT ck_outcomes_kind_value CHECK ((kind IN ('reply', 'meeting', 'diagnostic_sold', 'not_interested', 'unsubscribe')))
)
    """,
    """
CREATE TABLE outreach.mailboxes (
    id integer NOT NULL,
    address character varying(320) NOT NULL,
    display_name text NOT NULL,
    domain text NOT NULL,
    provider text NOT NULL,
    timezone text DEFAULT 'UTC'::text NOT NULL,
    read_status character varying(16) DEFAULT 'not_connected'::character varying NOT NULL,
    send_status character varying(16) DEFAULT 'ok'::character varying NOT NULL,
    send_mode character varying(16) DEFAULT 'disabled'::character varying NOT NULL,
    daily_limit integer DEFAULT 30 NOT NULL,
    ramp_start date,
    spacing_minutes integer DEFAULT 5 NOT NULL,
    pause_reason text,
    consecutive_send_errors integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    read_cursor text,
    read_cursor_at timestamp with time zone,
    sent_cursor text,
    resumed_at timestamp with time zone,
    paused_at timestamp with time zone,
    CONSTRAINT ck_mailboxes_address_normalized CHECK (((address)::text = lower(btrim((address)::text)))),
    CONSTRAINT ck_mailboxes_spacing_non_negative CHECK ((spacing_minutes >= 0)),
    CONSTRAINT ck_mailboxes_send_status_value CHECK ((send_status IN ('ok', 'paused', 'error'))),
    CONSTRAINT ck_mailboxes_read_status_value CHECK ((read_status IN ('ok', 'paused', 'error', 'not_connected'))),
    CONSTRAINT ck_mailboxes_daily_limit_range CHECK (((daily_limit >= 1) AND (daily_limit <= 30))),
    CONSTRAINT ck_mailboxes_send_mode_value CHECK ((send_mode IN ('disabled', 'dry_run', 'live')))
)
    """,
    """
CREATE TABLE outreach.footers (
    id integer NOT NULL,
    version integer NOT NULL,
    company text NOT NULL,
    postal_address text NOT NULL,
    body text NOT NULL,
    effective_from timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_footers_address_present CHECK ((btrim(postal_address) <> ''::text)),
    CONSTRAINT ck_footers_has_unsubscribe_placeholder CHECK ((body ~~ '%{unsubscribe_url}%'::text))
)
    """,
    """
CREATE TABLE outreach.gate_items (
    code character varying(8) NOT NULL,
    "position" integer NOT NULL,
    label text NOT NULL,
    owner character varying(64) NOT NULL,
    done boolean NOT NULL,
    done_at timestamp with time zone,
    note text
)
    """,
    """
CREATE TABLE outreach.job_runs (
    name character varying(32) NOT NULL,
    last_started_at timestamp with time zone,
    last_finished_at timestamp with time zone,
    last_ok boolean,
    last_error character varying(128)
)
    """,
    """
CREATE TABLE outreach.lead_import_rows (
    id bigint NOT NULL,
    import_id bigint NOT NULL,
    sheet_row integer NOT NULL,
    company text NOT NULL,
    country character(2) DEFAULT 'US'::bpchar NOT NULL,
    us_state character(2),
    reason text NOT NULL,
    link text NOT NULL,
    posting_title text,
    website text,
    city text,
    person text,
    job_title text,
    email character varying(320),
    contact_id bigint,
    contact_result character varying(32),
    lead_id uuid,
    CONSTRAINT ck_lead_import_rows_email_has_person CHECK (((email IS NULL) OR (person IS NOT NULL))),
    CONSTRAINT ck_lead_import_rows_email_normalized CHECK (((email IS NULL) OR ((email)::text = lower(btrim((email)::text))))),
    CONSTRAINT ck_lead_import_rows_link_http CHECK ((link ~ '^https?://'::text)),
    CONSTRAINT ck_lead_import_rows_country_format CHECK ((country ~ '^[A-Z]{2}$'::text)),
    CONSTRAINT ck_lead_import_rows_us_state_format CHECK (((us_state IS NULL) OR (us_state ~ '^[A-Z]{2}$'::text)))
)
    """,
    """
CREATE TABLE outreach.lead_imports (
    id bigint NOT NULL,
    campaign_id integer NOT NULL,
    filename character varying(200) NOT NULL,
    sheet_rows integer NOT NULL,
    saved_rows integer NOT NULL,
    created_by character varying(80) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
)
    """,
    """
CREATE TABLE outreach.lessons (
    id bigint NOT NULL,
    playbook text NOT NULL,
    kind character varying(16) NOT NULL,
    source character varying(16) NOT NULL,
    body text NOT NULL,
    message_id bigint,
    active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by character varying(80) NOT NULL,
    CONSTRAINT ck_lessons_source_value CHECK ((source IN ('redo', 'reject', 'manual'))),
    CONSTRAINT ck_lessons_body_length CHECK (((char_length(body) >= 1) AND (char_length(body) <= 300))),
    CONSTRAINT ck_lessons_kind_value CHECK ((kind IN ('cold', 'reply')))
)
    """,
    """
CREATE TABLE outreach.send_counters (
    mailbox_id integer NOT NULL,
    local_date date NOT NULL,
    sent integer DEFAULT 0 NOT NULL,
    CONSTRAINT ck_send_counters_sent_non_negative CHECK ((sent >= 0))
)
    """,
    """
CREATE TABLE outreach.sequence_steps (
    id integer NOT NULL,
    sequence_id integer NOT NULL,
    step smallint NOT NULL,
    variant character(1) NOT NULL,
    wait_days integer NOT NULL,
    instructions text NOT NULL,
    CONSTRAINT ck_sequence_steps_wait_non_negative CHECK ((wait_days >= 0)),
    CONSTRAINT ck_sequence_steps_step_range CHECK (((step >= 1) AND (step <= 5))),
    CONSTRAINT ck_sequence_steps_variant_value CHECK ((variant = ANY (ARRAY['A'::bpchar, 'B'::bpchar, 'C'::bpchar])))
)
    """,
    """
CREATE TABLE outreach.sequences (
    id integer NOT NULL,
    campaign_id integer NOT NULL,
    name text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
)
    """,
    """
CREATE TABLE outreach.sessions (
    id integer NOT NULL,
    user_id integer NOT NULL,
    token_hash character varying(64) NOT NULL,
    csrf_token character varying(64) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    last_seen_at timestamp with time zone NOT NULL,
    revoked_at timestamp with time zone
)
    """,
    """
CREATE TABLE outreach.settings (
    id integer NOT NULL,
    global_pause boolean NOT NULL,
    global_pause_reason text,
    updated_at timestamp with time zone NOT NULL,
    CONSTRAINT ck_settings_single_row CHECK ((id = 1))
)
    """,
    """
CREATE TABLE outreach.suppression (
    id integer NOT NULL,
    kind character varying(8) NOT NULL,
    value character varying(320) NOT NULL,
    reason character varying(24) NOT NULL,
    source character varying(32),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_suppression_kind_value CHECK ((kind IN ('email', 'domain'))),
    CONSTRAINT ck_suppression_reason_value CHECK ((reason IN ('unsubscribed', 'hard_bounce', 'do_not_contact', 'customer', 'manual', 'spam_complaint'))),
    CONSTRAINT ck_suppression_value_normalized CHECK (((value)::text = lower(btrim((value)::text))))
)
    """,
    """
CREATE TABLE outreach.users (
    id integer NOT NULL,
    username character varying(64) NOT NULL,
    password_hash character varying(255) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    password_changed_at timestamp with time zone NOT NULL
)
    """,
    """
CREATE TABLE outreach.worker_heartbeat (
    id integer NOT NULL,
    last_tick_at timestamp with time zone NOT NULL,
    version character varying(32) NOT NULL,
    CONSTRAINT ck_worker_heartbeat_single_row CHECK ((id = 1))
)
    """,
)

# Sequences behind the integer ids, created before the table defaults use them.
SEQUENCES = (
    """
CREATE SEQUENCE outreach.agent_calls_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
    """,
    """
CREATE SEQUENCE outreach.audit_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
    """,
    """
CREATE SEQUENCE outreach.autonomy_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
    """,
    """
CREATE SEQUENCE outreach.campaigns_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
    """,
    """
CREATE SEQUENCE outreach.contacts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
    """,
    """
CREATE SEQUENCE outreach.footers_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
    """,
    """
CREATE SEQUENCE outreach.lead_import_rows_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
    """,
    """
CREATE SEQUENCE outreach.lead_imports_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
    """,
    """
CREATE SEQUENCE outreach.lessons_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
    """,
    """
CREATE SEQUENCE outreach.mailboxes_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
    """,
    """
CREATE SEQUENCE outreach.messages_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
    """,
    """
CREATE SEQUENCE outreach.outcomes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
    """,
    """
CREATE SEQUENCE outreach.replies_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
    """,
    """
CREATE SEQUENCE outreach.sequence_steps_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
    """,
    """
CREATE SEQUENCE outreach.sequences_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
    """,
    """
CREATE SEQUENCE outreach.sessions_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
    """,
    """
CREATE SEQUENCE outreach.suppression_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
    """,
    """
CREATE SEQUENCE outreach.users_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
    """,
)

# A sequence follows the column it feeds.
SEQUENCE_OWNERS = (
    """
ALTER SEQUENCE outreach.agent_calls_id_seq OWNED BY outreach.agent_calls.id
    """,
    """
ALTER SEQUENCE outreach.audit_events_id_seq OWNED BY outreach.audit_events.id
    """,
    """
ALTER SEQUENCE outreach.autonomy_id_seq OWNED BY outreach.autonomy.id
    """,
    """
ALTER SEQUENCE outreach.campaigns_id_seq OWNED BY outreach.campaigns.id
    """,
    """
ALTER SEQUENCE outreach.contacts_id_seq OWNED BY outreach.contacts.id
    """,
    """
ALTER SEQUENCE outreach.footers_id_seq OWNED BY outreach.footers.id
    """,
    """
ALTER SEQUENCE outreach.lead_import_rows_id_seq OWNED BY outreach.lead_import_rows.id
    """,
    """
ALTER SEQUENCE outreach.lead_imports_id_seq OWNED BY outreach.lead_imports.id
    """,
    """
ALTER SEQUENCE outreach.lessons_id_seq OWNED BY outreach.lessons.id
    """,
    """
ALTER SEQUENCE outreach.mailboxes_id_seq OWNED BY outreach.mailboxes.id
    """,
    """
ALTER SEQUENCE outreach.messages_id_seq OWNED BY outreach.messages.id
    """,
    """
ALTER SEQUENCE outreach.outcomes_id_seq OWNED BY outreach.outcomes.id
    """,
    """
ALTER SEQUENCE outreach.replies_id_seq OWNED BY outreach.replies.id
    """,
    """
ALTER SEQUENCE outreach.sequence_steps_id_seq OWNED BY outreach.sequence_steps.id
    """,
    """
ALTER SEQUENCE outreach.sequences_id_seq OWNED BY outreach.sequences.id
    """,
    """
ALTER SEQUENCE outreach.sessions_id_seq OWNED BY outreach.sessions.id
    """,
    """
ALTER SEQUENCE outreach.suppression_id_seq OWNED BY outreach.suppression.id
    """,
    """
ALTER SEQUENCE outreach.users_id_seq OWNED BY outreach.users.id
    """,
)

# The id defaults that read the sequences.
COLUMN_DEFAULTS = (
    """
ALTER TABLE ONLY outreach.agent_calls ALTER COLUMN id SET DEFAULT nextval('outreach.agent_calls_id_seq'::regclass)
    """,
    """
ALTER TABLE ONLY outreach.audit_events ALTER COLUMN id SET DEFAULT nextval('outreach.audit_events_id_seq'::regclass)
    """,
    """
ALTER TABLE ONLY outreach.autonomy ALTER COLUMN id SET DEFAULT nextval('outreach.autonomy_id_seq'::regclass)
    """,
    """
ALTER TABLE ONLY outreach.campaigns ALTER COLUMN id SET DEFAULT nextval('outreach.campaigns_id_seq'::regclass)
    """,
    """
ALTER TABLE ONLY outreach.contacts ALTER COLUMN id SET DEFAULT nextval('outreach.contacts_id_seq'::regclass)
    """,
    """
ALTER TABLE ONLY outreach.footers ALTER COLUMN id SET DEFAULT nextval('outreach.footers_id_seq'::regclass)
    """,
    """
ALTER TABLE ONLY outreach.lead_import_rows ALTER COLUMN id SET DEFAULT nextval('outreach.lead_import_rows_id_seq'::regclass)
    """,
    """
ALTER TABLE ONLY outreach.lead_imports ALTER COLUMN id SET DEFAULT nextval('outreach.lead_imports_id_seq'::regclass)
    """,
    """
ALTER TABLE ONLY outreach.lessons ALTER COLUMN id SET DEFAULT nextval('outreach.lessons_id_seq'::regclass)
    """,
    """
ALTER TABLE ONLY outreach.mailboxes ALTER COLUMN id SET DEFAULT nextval('outreach.mailboxes_id_seq'::regclass)
    """,
    """
ALTER TABLE ONLY outreach.messages ALTER COLUMN id SET DEFAULT nextval('outreach.messages_id_seq'::regclass)
    """,
    """
ALTER TABLE ONLY outreach.outcomes ALTER COLUMN id SET DEFAULT nextval('outreach.outcomes_id_seq'::regclass)
    """,
    """
ALTER TABLE ONLY outreach.replies ALTER COLUMN id SET DEFAULT nextval('outreach.replies_id_seq'::regclass)
    """,
    """
ALTER TABLE ONLY outreach.sequence_steps ALTER COLUMN id SET DEFAULT nextval('outreach.sequence_steps_id_seq'::regclass)
    """,
    """
ALTER TABLE ONLY outreach.sequences ALTER COLUMN id SET DEFAULT nextval('outreach.sequences_id_seq'::regclass)
    """,
    """
ALTER TABLE ONLY outreach.sessions ALTER COLUMN id SET DEFAULT nextval('outreach.sessions_id_seq'::regclass)
    """,
    """
ALTER TABLE ONLY outreach.suppression ALTER COLUMN id SET DEFAULT nextval('outreach.suppression_id_seq'::regclass)
    """,
    """
ALTER TABLE ONLY outreach.users ALTER COLUMN id SET DEFAULT nextval('outreach.users_id_seq'::regclass)
    """,
)

# Primary keys, uniques, foreign keys.
CONSTRAINTS = (
    """
ALTER TABLE ONLY outreach.agent_calls
    ADD CONSTRAINT pk_agent_calls PRIMARY KEY (id)
    """,
    """
ALTER TABLE ONLY outreach.audit_events
    ADD CONSTRAINT pk_audit_events PRIMARY KEY (id)
    """,
    """
ALTER TABLE ONLY outreach.autonomy
    ADD CONSTRAINT pk_autonomy PRIMARY KEY (id)
    """,
    """
ALTER TABLE ONLY outreach.campaigns
    ADD CONSTRAINT pk_campaigns PRIMARY KEY (id)
    """,
    """
ALTER TABLE ONLY outreach.contacts
    ADD CONSTRAINT pk_contacts PRIMARY KEY (id)
    """,
    """
ALTER TABLE ONLY outreach.footers
    ADD CONSTRAINT pk_footers PRIMARY KEY (id)
    """,
    """
ALTER TABLE ONLY outreach.gate_items
    ADD CONSTRAINT pk_gate_items PRIMARY KEY (code)
    """,
    """
ALTER TABLE ONLY outreach.job_runs
    ADD CONSTRAINT pk_job_runs PRIMARY KEY (name)
    """,
    """
ALTER TABLE ONLY outreach.leads
    ADD CONSTRAINT pk_leads PRIMARY KEY (id)
    """,
    """
ALTER TABLE ONLY outreach.lead_import_rows
    ADD CONSTRAINT pk_lead_import_rows PRIMARY KEY (id)
    """,
    """
ALTER TABLE ONLY outreach.lead_imports
    ADD CONSTRAINT pk_lead_imports PRIMARY KEY (id)
    """,
    """
ALTER TABLE ONLY outreach.lessons
    ADD CONSTRAINT pk_lessons PRIMARY KEY (id)
    """,
    """
ALTER TABLE ONLY outreach.mailboxes
    ADD CONSTRAINT pk_mailboxes PRIMARY KEY (id)
    """,
    """
ALTER TABLE ONLY outreach.messages
    ADD CONSTRAINT pk_messages PRIMARY KEY (id)
    """,
    """
ALTER TABLE ONLY outreach.outcomes
    ADD CONSTRAINT pk_outcomes PRIMARY KEY (id)
    """,
    """
ALTER TABLE ONLY outreach.replies
    ADD CONSTRAINT pk_replies PRIMARY KEY (id)
    """,
    """
ALTER TABLE ONLY outreach.send_counters
    ADD CONSTRAINT pk_send_counters PRIMARY KEY (mailbox_id, local_date)
    """,
    """
ALTER TABLE ONLY outreach.sequence_steps
    ADD CONSTRAINT pk_sequence_steps PRIMARY KEY (id)
    """,
    """
ALTER TABLE ONLY outreach.sequences
    ADD CONSTRAINT pk_sequences PRIMARY KEY (id)
    """,
    """
ALTER TABLE ONLY outreach.sessions
    ADD CONSTRAINT pk_sessions PRIMARY KEY (id)
    """,
    """
ALTER TABLE ONLY outreach.settings
    ADD CONSTRAINT pk_settings PRIMARY KEY (id)
    """,
    """
ALTER TABLE ONLY outreach.suppression
    ADD CONSTRAINT pk_suppression PRIMARY KEY (id)
    """,
    """
ALTER TABLE ONLY outreach.users
    ADD CONSTRAINT pk_users PRIMARY KEY (id)
    """,
    """
ALTER TABLE ONLY outreach.worker_heartbeat
    ADD CONSTRAINT pk_worker_heartbeat PRIMARY KEY (id)
    """,
    """
ALTER TABLE ONLY outreach.contacts
    ADD CONSTRAINT uq_contacts_unsubscribe_token UNIQUE (unsubscribe_token)
    """,
    """
ALTER TABLE ONLY outreach.footers
    ADD CONSTRAINT uq_footers_version UNIQUE (version)
    """,
    """
ALTER TABLE ONLY outreach.gate_items
    ADD CONSTRAINT uq_gate_items_position UNIQUE ("position")
    """,
    """
ALTER TABLE ONLY outreach.leads
    ADD CONSTRAINT uq_leads_dedupe_key UNIQUE (dedupe_key)
    """,
    """
ALTER TABLE ONLY outreach.lead_import_rows
    ADD CONSTRAINT uq_lead_import_rows_link UNIQUE (link)
    """,
    """
ALTER TABLE ONLY outreach.lessons
    ADD CONSTRAINT uq_lessons_playbook UNIQUE (playbook, kind, body)
    """,
    """
ALTER TABLE ONLY outreach.mailboxes
    ADD CONSTRAINT uq_mailboxes_address UNIQUE (address)
    """,
    """
ALTER TABLE ONLY outreach.messages
    ADD CONSTRAINT uq_messages_message_id_smtp UNIQUE (message_id_smtp)
    """,
    """
ALTER TABLE ONLY outreach.replies
    ADD CONSTRAINT uq_replies_message_id_smtp UNIQUE (message_id_smtp)
    """,
    """
ALTER TABLE ONLY outreach.sequence_steps
    ADD CONSTRAINT uq_sequence_steps_sequence_id UNIQUE (sequence_id, step, variant)
    """,
    """
ALTER TABLE ONLY outreach.sequences
    ADD CONSTRAINT uq_sequences_campaign_id UNIQUE (campaign_id)
    """,
    """
ALTER TABLE ONLY outreach.sessions
    ADD CONSTRAINT uq_sessions_token_hash UNIQUE (token_hash)
    """,
    """
ALTER TABLE ONLY outreach.suppression
    ADD CONSTRAINT uq_suppression_kind UNIQUE (kind, value)
    """,
    """
ALTER TABLE ONLY outreach.users
    ADD CONSTRAINT uq_users_username UNIQUE (username)
    """,
    """
ALTER TABLE ONLY outreach.campaigns
    ADD CONSTRAINT fk_campaigns_mailbox_id_mailboxes FOREIGN KEY (mailbox_id) REFERENCES outreach.mailboxes(id)
    """,
    """
ALTER TABLE ONLY outreach.contacts
    ADD CONSTRAINT fk_contacts_campaign_id_campaigns FOREIGN KEY (campaign_id) REFERENCES outreach.campaigns(id)
    """,
    """
ALTER TABLE ONLY outreach.contacts
    ADD CONSTRAINT fk_contacts_lead_id_leads FOREIGN KEY (lead_id) REFERENCES outreach.leads(id)
    """,
    """
ALTER TABLE ONLY outreach.leads
    ADD CONSTRAINT fk_leads_campaign_id_campaigns FOREIGN KEY (campaign_id) REFERENCES outreach.campaigns(id)
    """,
    """
ALTER TABLE ONLY outreach.lead_imports
    ADD CONSTRAINT fk_lead_imports_campaign_id_campaigns FOREIGN KEY (campaign_id) REFERENCES outreach.campaigns(id)
    """,
    """
ALTER TABLE ONLY outreach.lead_import_rows
    ADD CONSTRAINT fk_lead_import_rows_import_id_lead_imports FOREIGN KEY (import_id) REFERENCES outreach.lead_imports(id)
    """,
    """
ALTER TABLE ONLY outreach.lead_import_rows
    ADD CONSTRAINT fk_lead_import_rows_lead_id_leads FOREIGN KEY (lead_id) REFERENCES outreach.leads(id)
    """,
    """
ALTER TABLE ONLY outreach.messages
    ADD CONSTRAINT fk_messages_campaign_id_campaigns FOREIGN KEY (campaign_id) REFERENCES outreach.campaigns(id)
    """,
    """
ALTER TABLE ONLY outreach.messages
    ADD CONSTRAINT fk_messages_contact_id_contacts FOREIGN KEY (contact_id) REFERENCES outreach.contacts(id)
    """,
    """
ALTER TABLE ONLY outreach.messages
    ADD CONSTRAINT fk_messages_footer_version_footers FOREIGN KEY (footer_version) REFERENCES outreach.footers(version)
    """,
    """
ALTER TABLE ONLY outreach.messages
    ADD CONSTRAINT fk_messages_mailbox_id_mailboxes FOREIGN KEY (mailbox_id) REFERENCES outreach.mailboxes(id)
    """,
    """
ALTER TABLE ONLY outreach.messages
    ADD CONSTRAINT fk_messages_step_id_sequence_steps FOREIGN KEY (step_id) REFERENCES outreach.sequence_steps(id)
    """,
    """
ALTER TABLE ONLY outreach.outcomes
    ADD CONSTRAINT fk_outcomes_message_id_messages FOREIGN KEY (message_id) REFERENCES outreach.messages(id)
    """,
    """
ALTER TABLE ONLY outreach.replies
    ADD CONSTRAINT fk_replies_contact_id_contacts FOREIGN KEY (contact_id) REFERENCES outreach.contacts(id)
    """,
    """
ALTER TABLE ONLY outreach.replies
    ADD CONSTRAINT fk_replies_message_id_messages FOREIGN KEY (message_id) REFERENCES outreach.messages(id)
    """,
    """
ALTER TABLE ONLY outreach.send_counters
    ADD CONSTRAINT fk_send_counters_mailbox_id_mailboxes FOREIGN KEY (mailbox_id) REFERENCES outreach.mailboxes(id)
    """,
    """
ALTER TABLE ONLY outreach.sequence_steps
    ADD CONSTRAINT fk_sequence_steps_sequence_id_sequences FOREIGN KEY (sequence_id) REFERENCES outreach.sequences(id)
    """,
    """
ALTER TABLE ONLY outreach.sequences
    ADD CONSTRAINT fk_sequences_campaign_id_campaigns FOREIGN KEY (campaign_id) REFERENCES outreach.campaigns(id)
    """,
    """
ALTER TABLE ONLY outreach.sessions
    ADD CONSTRAINT fk_sessions_user_id_users FOREIGN KEY (user_id) REFERENCES outreach.users(id) ON DELETE CASCADE
    """,
)

# Secondary indexes.
INDEXES = (
    """
CREATE INDEX ix_audit_events_action ON outreach.audit_events USING btree (action)
    """,
    """
CREATE INDEX ix_audit_events_at ON outreach.audit_events USING btree (at)
    """,
    """
CREATE INDEX ix_contacts_campaign_id ON outreach.contacts USING btree (campaign_id)
    """,
    """
CREATE INDEX ix_contacts_lead_id ON outreach.contacts USING btree (lead_id)
    """,
    """
CREATE INDEX ix_leads_campaign_id ON outreach.leads USING btree (campaign_id)
    """,
    """
CREATE INDEX ix_lead_imports_campaign_id ON outreach.lead_imports USING btree (campaign_id)
    """,
    """
CREATE INDEX ix_lead_import_rows_import_id ON outreach.lead_import_rows USING btree (import_id)
    """,
    """
CREATE INDEX ix_lead_import_rows_lead_id ON outreach.lead_import_rows USING btree (lead_id)
    """,
    """
CREATE INDEX ix_lessons_active ON outreach.lessons USING btree (playbook, kind, created_at) WHERE active
    """,
    """
CREATE INDEX ix_messages_campaign_id ON outreach.messages USING btree (campaign_id)
    """,
    """
CREATE INDEX ix_messages_mailbox_id ON outreach.messages USING btree (mailbox_id)
    """,
    """
CREATE INDEX ix_messages_step_id ON outreach.messages USING btree (step_id)
    """,
    """
CREATE INDEX ix_outcomes_message_id ON outreach.outcomes USING btree (message_id)
    """,
    """
CREATE INDEX ix_replies_contact_id ON outreach.replies USING btree (contact_id)
    """,
    """
CREATE INDEX ix_replies_message_id ON outreach.replies USING btree (message_id)
    """,
    """
CREATE INDEX ix_sessions_user_id ON outreach.sessions USING btree (user_id)
    """,
    """
CREATE UNIQUE INDEX uq_campaigns_name ON outreach.campaigns USING btree (lower(name))
    """,
    """
CREATE UNIQUE INDEX uq_contacts_email ON outreach.contacts USING btree (email) WHERE (email IS NOT NULL)
    """,
    """
CREATE UNIQUE INDEX uq_contacts_lead_pending ON outreach.contacts USING btree (lead_id) WHERE ((status)::text = 'awaiting_person'::text)
    """,
    """
CREATE UNIQUE INDEX uq_messages_contact_reply_live ON outreach.messages USING btree (contact_id, step_number) WHERE (((status)::text <> 'discarded'::text) AND ((kind)::text = 'reply'::text))
    """,
    """
CREATE UNIQUE INDEX uq_messages_contact_step_live ON outreach.messages USING btree (contact_id, step_number) WHERE (((status)::text <> 'discarded'::text) AND ((kind)::text = 'cold'::text))
    """,
)

# Rows every installation starts with: the settings row, G1 to G6 and the autonomy levels.
SEEDS = (
    """
INSERT INTO outreach.autonomy (id, action, level, clean_approvals, proposed_at, frozen, since, change_reason, changed_by, proposal_snoozed_at) VALUES (1, 'send_email', 'with_approval', 0, NULL, false, now(), 'initial', 'migration', NULL)
    """,
    """
INSERT INTO outreach.autonomy (id, action, level, clean_approvals, proposed_at, frozen, since, change_reason, changed_by, proposal_snoozed_at) VALUES (2, 'classify_reply', 'autonomous', 0, NULL, false, now(), 'initial', 'migration', NULL)
    """,
    """
INSERT INTO outreach.autonomy (id, action, level, clean_approvals, proposed_at, frozen, since, change_reason, changed_by, proposal_snoozed_at) VALUES (3, 'reply_email', 'with_approval', 0, NULL, true, now(), 'initial', 'migration', NULL)
    """,
    """
INSERT INTO outreach.gate_items (code, "position", label, owner, done, done_at, note) VALUES ('G1', 1, 'Provider usage policies read; suspension risk accepted by the owner in writing; mitigations in place (separate tenant and domain, ramp-up, one-click unsubscribe, same-day suppression)', 'Owner', false, NULL, NULL)
    """,
    """
INSERT INTO outreach.gate_items (code, "position", label, owner, done, done_at, note) VALUES ('G2', 2, 'Provider and plan bought; separate tenant or project; sending domain different from the company domain and from other ones; mailbox created; app credentials in the service environment', 'Owner', false, NULL, NULL)
    """,
    """
INSERT INTO outreach.gate_items (code, "position", label, owner, done, done_at, note) VALUES ('G4', 4, 'SPF, DKIM and DMARC green; real test to a Gmail and an Outlook inbox; our Message-ID and List-Unsubscribe headers arrive intact', 'Owner', false, NULL, NULL)
    """,
    """
INSERT INTO outreach.gate_items (code, "position", label, owner, done, done_at, note) VALUES ('G5', 5, 'Written conclusion on the laws that apply to you: the commercial-email rules of every country you write to (for example CAN-SPAM, GDPR and ePrivacy, CASL) and the rules on messages written by AI (for example the EU AI Act); cold emails are approved by a person or by the system within its limits, and the agent that answers replies says it is one', 'Owner', false, NULL, NULL)
    """,
    """
INSERT INTO outreach.gate_items (code, "position", label, owner, done, done_at, note) VALUES ('G6', 6, 'Unsubscribe tested end to end from outside your own network: opening the link does not unsubscribe, the button does, the one-click POST does, the next send is dropped; initial suppression list loaded', 'Owner', false, NULL, NULL)
    """,
    """
INSERT INTO outreach.gate_items (code, "position", label, owner, done, done_at, note) VALUES ('G3', 3, 'The company signs every email with its real postal address in the footer', 'Owner', false, NULL, NULL)
    """,
    """
INSERT INTO outreach.settings (id, global_pause, global_pause_reason, updated_at) VALUES (1, false, NULL, now())
    """,
    """
SELECT setval('outreach.autonomy_id_seq', 3)
    """,
)

# Default privileges (db/bootstrap.py) give the app role INSERT, UPDATE and DELETE on every table
# the owner creates, alembic_version included. The app never writes the schema version, so take
# those rights back from every role except the one migrating. Where the migrating role is the
# only grantee (the test database) the loop does nothing.
REVOKE_ALEMBIC_WRITES = """
DO $$
DECLARE
    grantee_name text;
BEGIN
    FOR grantee_name IN
        SELECT DISTINCT grantee FROM information_schema.role_table_grants
        WHERE table_schema = 'outreach' AND table_name = 'alembic_version'
          AND grantee <> current_user AND grantee <> 'PUBLIC'
          AND privilege_type IN ('INSERT', 'UPDATE', 'DELETE', 'TRUNCATE')
    LOOP
        EXECUTE 'REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON outreach.alembic_version FROM '
            || quote_ident(grantee_name);
    END LOOP;
END
$$
"""

# Every later task that adds a table must add it here, in reverse creation order; the
# round-trip test in test/test_migrations.py fails while anything is left behind after a downgrade.
DROP_ORDER = (
    ("TABLE", "outreach.worker_heartbeat"),
    ("TABLE", "outreach.users"),
    ("TABLE", "outreach.suppression"),
    ("TABLE", "outreach.settings"),
    ("TABLE", "outreach.sessions"),
    ("TABLE", "outreach.sequences"),
    ("TABLE", "outreach.sequence_steps"),
    ("TABLE", "outreach.send_counters"),
    ("TABLE", "outreach.lessons"),
    ("TABLE", "outreach.lead_imports"),
    ("TABLE", "outreach.lead_import_rows"),
    ("TABLE", "outreach.job_runs"),
    ("TABLE", "outreach.gate_items"),
    ("TABLE", "outreach.footers"),
    ("TABLE", "outreach.mailboxes"),
    ("TABLE", "outreach.outcomes"),
    ("TABLE", "outreach.replies"),
    ("TABLE", "outreach.messages"),
    ("TABLE", "outreach.contacts"),
    ("TABLE", "outreach.leads"),
    ("TABLE", "outreach.campaigns"),
    ("TABLE", "outreach.autonomy"),
    ("TABLE", "outreach.audit_events"),
    ("TABLE", "outreach.agent_calls"),
)


def upgrade() -> None:
    conn = op.get_bind().execution_options(no_parameters=True)
    for statement in (*SEQUENCES, *TABLES, *SEQUENCE_OWNERS, *COLUMN_DEFAULTS, *CONSTRAINTS):
        conn.exec_driver_sql(statement)
    for statement in INDEXES:
        conn.exec_driver_sql(statement)
    for statement in SEEDS:
        conn.exec_driver_sql(statement)
    op.execute(REVOKE_ALEMBIC_WRITES)


def downgrade() -> None:
    for kind, name in DROP_ORDER:
        op.execute(f"DROP {kind} IF EXISTS {name} CASCADE")
