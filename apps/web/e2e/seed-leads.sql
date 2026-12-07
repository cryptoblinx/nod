-- WARNING: this script TRUNCATEs nod's tables (messages, leads, campaigns, mailboxes and more).
-- Run it only against a throwaway e2e database, never one that holds real data.
-- Invented data for the dry-run journey (journey.spec.ts), in nod's own tables: one active campaign
-- with ten qualified US test leads (E2E Firm 01 to 10).
-- Run it after `nod migrate`. Safe to run again: it leaves everything ready for another pass.
DO $$
BEGIN
  IF to_regclass('outreach.messages') IS NOT NULL THEN
    TRUNCATE outreach.messages, outreach.replies, outreach.outcomes, outreach.agent_calls, outreach.contacts,
      outreach.lead_import_rows, outreach.lead_imports, outreach.leads,
      outreach.sequence_steps, outreach.sequences, outreach.campaigns, outreach.send_counters,
      outreach.suppression, outreach.footers, outreach.mailboxes, outreach.job_runs RESTART IDENTITY CASCADE;
  END IF;
END
$$;

-- The campaign needs a mailbox to exist; the journey adds its own and moves the campaign to it.
INSERT INTO outreach.mailboxes (address, display_name, domain, provider, send_mode, spacing_minutes)
VALUES ('seed@e2e-nod.example.com', 'nod E2E seed', 'e2e-nod.example.com', 'dry_run', 'dry_run', 0);

-- A campaign with no offer is never drafted for.
INSERT INTO outreach.campaigns (name, playbook, segment, mailbox_id, status, offer)
SELECT 'consulting-us-e2e', 'outreach-e2e', 'accounting_us', m.id, 'active',
       'We take the month-end bookkeeping off the desk of small accounting firms.'
FROM outreach.mailboxes m
WHERE m.address = 'seed@e2e-nod.example.com';

INSERT INTO outreach.sequences (campaign_id, name)
SELECT c.id, c.name FROM outreach.campaigns c WHERE c.name = 'consulting-us-e2e';

INSERT INTO outreach.leads
  (campaign_id, company, website, country, region, status, origin, dedupe_key,
   signal_title, signal_url, signal_summary)
SELECT c.id,
       'E2E Firm ' || lpad(n::text, 2, '0'),
       'https://e2e-firm-' || lpad(n::text, 2, '0') || '.example.com',
       'US',
       (ARRAY['TX', 'CA', 'NY', 'IL', 'FL'])[(n - 1) % 5 + 1],
       'qualified',
       'test',
       'e2e-firm-' || lpad(n::text, 2, '0') || '.example.com',
       'Staff Accountant',
       'https://e2e-firm-' || lpad(n::text, 2, '0') || '.example.com/jobs/staff-accountant',
       'Hiring a Staff Accountant for the month-end close.'
FROM generate_series(1, 10) AS n
CROSS JOIN outreach.campaigns c
WHERE c.name = 'consulting-us-e2e';
