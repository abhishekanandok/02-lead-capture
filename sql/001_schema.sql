-- 001_schema.sql — BrightPath Digital speed-to-lead system. Lives in schema `leads` of the `app` database
-- (separate from Project 01's tables). Idempotent: safe to run more than once.

SET client_min_messages = warning;
CREATE SCHEMA IF NOT EXISTS leads;
SET search_path = leads, public;

DO $$ BEGIN
  CREATE TYPE leads.lead_status AS ENUM ('new', 'replied', 'engaged', 'booked', 'unsubscribed', 'closed');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
  CREATE TYPE leads.lead_channel AS ENUM ('web_form', 'email', 'whatsapp');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

-- Every inbound event, deduplicated on its external id
-- (Gmail message id, WhatsApp message id, or a web-form submission id/hash).
CREATE TABLE IF NOT EXISTS leads.lead_event (
  id          bigserial PRIMARY KEY,
  received_at timestamptz NOT NULL DEFAULT now(),
  channel     leads.lead_channel NOT NULL,
  external_id text NOT NULL UNIQUE,
  lead_id     int,
  kind        text NOT NULL DEFAULT 'new_lead',     -- new_lead | reply
  exec_id     text,                                  -- n8n execution id (error handler uses it)
  raw         jsonb
);

CREATE TABLE IF NOT EXISTS leads.lead (
  id                     serial PRIMARY KEY,
  email                  text,
  phone                  text CHECK (phone IS NULL OR phone ~ '^\+[1-9][0-9]{7,14}$'),
  name                   text,
  company                text,
  domain                 text,
  channel                leads.lead_channel NOT NULL,
  first_message          text,
  budget                 text,
  timeline               text,
  timezone               text NOT NULL DEFAULT 'Asia/Kolkata',
  language               text,
  -- AI
  tier                   text CHECK (tier IS NULL OR tier IN ('hot', 'warm', 'cold')),
  score                  int CHECK (score IS NULL OR score BETWEEN 0 AND 100),
  score_json             jsonb,
  enrichment             jsonb,
  -- lifecycle
  status                 leads.lead_status NOT NULL DEFAULT 'new',
  first_seen_at          timestamptz NOT NULL DEFAULT now(),
  first_response_at      timestamptz,
  last_inbound_at        timestamptz,
  last_outbound_at       timestamptz,
  -- email threading (we reply in the same Gmail thread)
  email_subject          text,
  email_message_id       text,          -- Gmail id of the lead's latest inbound message
  email_thread_id        text,
  -- HubSpot
  hubspot_contact_id     text,
  hubspot_company_id     text,
  hubspot_deal_id        text,
  hubspot_task_id        text,
  hubspot_lifecycle      text,
  hubspot_synced_at      timestamptz,
  hubspot_sync_attempts  int NOT NULL DEFAULT 0,
  hubspot_last_error     text,
  created_at             timestamptz NOT NULL DEFAULT now(),
  updated_at             timestamptz NOT NULL DEFAULT now(),
  CHECK (email IS NOT NULL OR phone IS NOT NULL)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_lead_email ON leads.lead (lower(email)) WHERE email IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_lead_phone ON leads.lead (phone) WHERE phone IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_lead_status ON leads.lead (status);

-- Conversation history (the AI gets the last 10 messages as context).
CREATE TABLE IF NOT EXISTS leads.lead_message (
  id          bigserial PRIMARY KEY,
  lead_id     int NOT NULL REFERENCES leads.lead(id) ON DELETE CASCADE,
  ts          timestamptz NOT NULL DEFAULT now(),
  direction   text NOT NULL CHECK (direction IN ('in', 'out')),
  channel     leads.lead_channel NOT NULL,
  body        text,
  external_id text
);
CREATE INDEX IF NOT EXISTS ix_lead_message_lead ON leads.lead_message (lead_id, ts);

CREATE TABLE IF NOT EXISTS leads.followup_queue (
  id           serial PRIMARY KEY,
  lead_id      int NOT NULL REFERENCES leads.lead(id) ON DELETE CASCADE,
  stage        text NOT NULL CHECK (stage IN ('day1', 'day3')),
  due_at       timestamptz NOT NULL,
  sent_at      timestamptz,
  cancelled_at timestamptz,
  attempts     int NOT NULL DEFAULT 0,
  UNIQUE (lead_id, stage)                -- a follow-up stage can be queued once per lead
);
CREATE INDEX IF NOT EXISTS ix_followup_due ON leads.followup_queue (due_at) WHERE sent_at IS NULL AND cancelled_at IS NULL;

CREATE TABLE IF NOT EXISTS leads.event_log (
  id       bigserial PRIMARY KEY,
  ts       timestamptz NOT NULL DEFAULT now(),
  workflow text,
  level    text NOT NULL DEFAULT 'info',
  lead_id  int,
  message  text,
  payload  jsonb
);
CREATE INDEX IF NOT EXISTS ix_leads_event_log_ts ON leads.event_log (ts DESC);

-- Web-form rate limiting (per IP).
CREATE TABLE IF NOT EXISTS leads.form_hit (
  id       bigserial PRIMARY KEY,
  ts       timestamptz NOT NULL DEFAULT now(),
  ip       text,
  accepted boolean NOT NULL,
  reason   text
);
CREATE INDEX IF NOT EXISTS ix_form_hit_ip ON leads.form_hit (ip, ts DESC);

CREATE OR REPLACE FUNCTION leads.trg_touch() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN NEW.updated_at := now(); RETURN NEW; END $$;
DROP TRIGGER IF EXISTS lead_touch ON leads.lead;
CREATE TRIGGER lead_touch BEFORE UPDATE ON leads.lead FOR EACH ROW EXECUTE FUNCTION leads.trg_touch();
