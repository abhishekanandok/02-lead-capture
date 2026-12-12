-- 002_functions.sql — business logic for the lead system (schema `leads`). Idempotent.
-- n8n workflows stay thin: they call these functions and do the HTTP work (OpenAI, HubSpot, Gmail, WhatsApp).

SET client_min_messages = warning;
SET search_path = leads, public;

ALTER TABLE leads.lead ADD COLUMN IF NOT EXISTS hubspot_last_attempt_at timestamptz;

-- ------------------------------------------------------------------ helpers
CREATE OR REPLACE FUNCTION leads.fn_norm_phone(p text) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE
           WHEN d = '' OR length(d) < 8 THEN NULL
           WHEN length(d) = 10 THEN '+91' || d
           WHEN length(d) = 11 AND left(d, 1) = '0' THEN '+91' || substr(d, 2)
           WHEN left(d, 2) = '00' THEN '+' || substr(d, 3)
           ELSE '+' || d
         END
  FROM (SELECT regexp_replace(coalesce(p, ''), '\D', '', 'g') AS d) x
$$;

CREATE OR REPLACE FUNCTION leads.fn_is_free_mail(p_domain text) RETURNS boolean
LANGUAGE sql IMMUTABLE AS $$
  SELECT lower(coalesce(p_domain, '')) = ANY (ARRAY[
    'gmail.com','googlemail.com','yahoo.com','yahoo.co.in','yahoo.in','ymail.com','hotmail.com','outlook.com',
    'live.com','msn.com','icloud.com','me.com','aol.com','proton.me','protonmail.com','rediffmail.com',
    'zoho.com','gmx.com','mail.com','yandex.com',''])
$$;

-- Company domain from a website (preferred) or a business email address. Free-mail domains return NULL.
CREATE OR REPLACE FUNCTION leads.fn_domain(p_website text, p_email text) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE WHEN d IS NULL OR d = '' OR leads.fn_is_free_mail(d) OR d !~ '^[a-z0-9.-]+\.[a-z]{2,}$' THEN NULL ELSE d END
  FROM (SELECT lower(coalesce(
          nullif(regexp_replace(regexp_replace(btrim(coalesce(p_website, '')), '^(https?://)?(www\.)?', '', 'i'), '[/?#:].*$', ''), ''),
          nullif(split_part(coalesce(p_email, ''), '@', 2), ''))) AS d) x
$$;

CREATE OR REPLACE FUNCTION leads.fn_log(p_workflow text, p_level text, p_lead_id int, p_message text, p_payload jsonb DEFAULT NULL)
RETURNS void LANGUAGE sql AS $$
  INSERT INTO leads.event_log (workflow, level, lead_id, message, payload)
  VALUES (p_workflow, coalesce(p_level, 'info'), p_lead_id, p_message, p_payload)
$$;

-- Everything n8n needs about a lead, in one object.
CREATE OR REPLACE FUNCTION leads.fn_lead_json(p_lead_id int) RETURNS jsonb
LANGUAGE sql STABLE SET timezone TO 'Asia/Kolkata' AS $$
  SELECT to_jsonb(l.*) - 'score_json' - 'enrichment'
         || jsonb_build_object(
              'lead_id', l.id,
              'first_name', nullif(split_part(btrim(coalesce(l.name, '')), ' ', 1), ''),
              'free_mail', l.email IS NOT NULL AND leads.fn_is_free_mail(split_part(l.email, '@', 2)),
              'wa_to', CASE WHEN l.phone IS NOT NULL THEN substr(l.phone, 2) END,
              'in_wa_window', l.last_inbound_at > now() - interval '23 hours' AND l.channel = 'whatsapp',
              'score_json', l.score_json, 'enrichment', l.enrichment)
  FROM leads.lead l WHERE l.id = p_lead_id
$$;

-- ------------------------------------------------------------------ intake
-- New lead (any channel). p: {channel, name, email, phone, company, website, message, external_id,
--   received_at, subject, email_message_id, email_thread_id, budget, timeline, exec_id, raw}
CREATE OR REPLACE FUNCTION leads.fn_intake(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SET timezone TO 'Asia/Kolkata' AS $$
DECLARE
  v_ch     leads.lead_channel := (p->>'channel')::leads.lead_channel;
  v_email  text := nullif(lower(btrim(coalesce(p->>'email', ''))), '');
  v_phone  text := leads.fn_norm_phone(p->>'phone');
  v_domain text;
  v_at     timestamptz := coalesce(nullif(p->>'received_at', '')::timestamptz, now());
  v_rows   int;
  v_lead   leads.lead;
  v_new    boolean := false;
BEGIN
  IF v_email IS NOT NULL AND v_email !~ '^[^@\s]+@[^@\s]+\.[^@\s]+$' THEN v_email := NULL; END IF;
  IF v_email IS NULL AND v_phone IS NULL THEN
    RETURN jsonb_build_object('ok', false, 'error', 'email or phone required');
  END IF;
  v_domain := leads.fn_domain(p->>'website', v_email);

  INSERT INTO leads.lead_event (channel, external_id, kind, exec_id, raw, received_at)
  VALUES (v_ch, p->>'external_id', 'new_lead', p->>'exec_id', p->'raw', v_at)
  ON CONFLICT (external_id) DO NOTHING;
  GET DIAGNOSTICS v_rows = ROW_COUNT;
  IF v_rows = 0 THEN
    RETURN jsonb_build_object('ok', true, 'duplicate', true);
  END IF;

  SELECT * INTO v_lead FROM leads.lead
  WHERE (v_email IS NOT NULL AND lower(email) = v_email) OR (v_phone IS NOT NULL AND phone = v_phone)
  ORDER BY (v_email IS NOT NULL AND lower(email) = v_email) DESC, id
  LIMIT 1;

  IF NOT FOUND THEN
    INSERT INTO leads.lead (email, phone, name, company, domain, channel, first_message, budget, timeline,
                            email_subject, email_message_id, email_thread_id, first_seen_at, last_inbound_at)
    VALUES (v_email, v_phone, nullif(btrim(p->>'name'), ''), nullif(btrim(p->>'company'), ''), v_domain, v_ch,
            p->>'message', nullif(p->>'budget', ''), nullif(p->>'timeline', ''),
            nullif(p->>'subject', ''), nullif(p->>'email_message_id', ''), nullif(p->>'email_thread_id', ''), v_at, v_at)
    RETURNING * INTO v_lead;
    v_new := true;
  ELSE
    BEGIN
      UPDATE leads.lead SET email = coalesce(email, v_email), phone = coalesce(phone, v_phone)
      WHERE id = v_lead.id;
    EXCEPTION WHEN unique_violation THEN NULL;   -- that email/phone already belongs to another lead
    END;
    UPDATE leads.lead SET
      name = coalesce(nullif(btrim(p->>'name'), ''), name),
      company = coalesce(nullif(btrim(p->>'company'), ''), company),
      domain = coalesce(v_domain, domain),
      budget = coalesce(nullif(p->>'budget', ''), budget),
      timeline = coalesce(nullif(p->>'timeline', ''), timeline),
      email_subject = coalesce(nullif(p->>'subject', ''), email_subject),
      email_message_id = coalesce(nullif(p->>'email_message_id', ''), email_message_id),
      email_thread_id = coalesce(nullif(p->>'email_thread_id', ''), email_thread_id),
      last_inbound_at = v_at
    WHERE id = v_lead.id
    RETURNING * INTO v_lead;
  END IF;

  UPDATE leads.lead_event SET lead_id = v_lead.id WHERE external_id = p->>'external_id';
  INSERT INTO leads.lead_message (lead_id, direction, channel, body, external_id)
  VALUES (v_lead.id, 'in', v_ch, p->>'message', p->>'external_id');

  IF v_lead.status = 'unsubscribed' THEN
    PERFORM leads.fn_log('process-new-lead', 'info', v_lead.id, 'ignored: lead has unsubscribed');
    RETURN jsonb_build_object('ok', true, 'duplicate', false, 'unsubscribed', true, 'lead_id', v_lead.id);
  END IF;

  PERFORM leads.fn_log('process-new-lead', 'info', v_lead.id,
                       CASE WHEN v_new THEN 'new lead' ELSE 'existing lead submitted again' END,
                       jsonb_build_object('channel', v_ch, 'external_id', p->>'external_id'));

  RETURN leads.fn_lead_json(v_lead.id) || jsonb_build_object(
    'ok', true, 'duplicate', false, 'unsubscribed', false, 'is_new', v_new,
    'message', p->>'message', 'channel_in', v_ch, 'subject', p->>'subject',
    'received_at', v_at, 'external_id', p->>'external_id');
END $$;

-- Existing lead? (email intake / WhatsApp intake use this to route to reply handling)
CREATE OR REPLACE FUNCTION leads.fn_lookup(p_email text, p_phone text) RETURNS jsonb
LANGUAGE sql STABLE AS $$
  SELECT coalesce((
    SELECT jsonb_build_object('lead_id', id, 'status', status)
    FROM leads.lead
    WHERE (nullif(lower(btrim(coalesce(p_email, ''))), '') IS NOT NULL AND lower(email) = lower(btrim(p_email)))
       OR (leads.fn_norm_phone(p_phone) IS NOT NULL AND phone = leads.fn_norm_phone(p_phone))
    ORDER BY id LIMIT 1), jsonb_build_object('lead_id', NULL))
$$;

CREATE OR REPLACE FUNCTION leads.fn_save_score(p_lead_id int, p_score jsonb, p_enrichment jsonb) RETURNS jsonb
LANGUAGE plpgsql AS $$
BEGIN
  UPDATE leads.lead SET
    score = least(greatest(coalesce((p_score->>'score')::int, 50), 0), 100),
    tier = CASE WHEN p_score->>'tier' IN ('hot', 'warm', 'cold') THEN p_score->>'tier' ELSE 'warm' END,
    score_json = p_score,
    enrichment = coalesce(p_enrichment, enrichment),
    language = coalesce(nullif(p_score->>'language', ''), language),
    company = coalesce(company, nullif(p_enrichment->>'company_name', ''))
  WHERE id = p_lead_id;
  PERFORM leads.fn_log('process-new-lead', 'info', p_lead_id, 'scored',
                       jsonb_build_object('score', p_score->>'score', 'tier', p_score->>'tier', 'fallback', p_score->'fallback'));
  RETURN leads.fn_lead_json(p_lead_id);
END $$;

-- After any message we send. Returns first_response_seconds (speed-to-lead metric).
CREATE OR REPLACE FUNCTION leads.fn_record_outbound(p_lead_id int, p_channel text, p_body text, p_external_id text, p_thread_id text)
RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE v_l leads.lead;
BEGIN
  INSERT INTO leads.lead_message (lead_id, direction, channel, body, external_id)
  VALUES (p_lead_id, 'out', p_channel::leads.lead_channel, p_body, p_external_id);
  UPDATE leads.lead SET
    first_response_at = coalesce(first_response_at, now()),
    last_outbound_at = now(),
    email_thread_id = coalesce(email_thread_id, nullif(p_thread_id, ''))
  WHERE id = p_lead_id RETURNING * INTO v_l;
  RETURN jsonb_build_object('first_response_seconds',
    round(extract(epoch FROM (v_l.first_response_at - v_l.first_seen_at)))::int);
END $$;

CREATE OR REPLACE FUNCTION leads.fn_queue_followups(p_lead_id int) RETURNS int
LANGUAGE plpgsql AS $$
DECLARE v_n int;
BEGIN
  INSERT INTO leads.followup_queue (lead_id, stage, due_at)
  SELECT p_lead_id, s, now() + i
  FROM (VALUES ('day1', interval '24 hours'), ('day3', interval '72 hours')) v(s, i)
  WHERE EXISTS (SELECT 1 FROM leads.lead WHERE id = p_lead_id AND status = 'new')
  ON CONFLICT (lead_id, stage) DO NOTHING;
  GET DIAGNOSTICS v_n = ROW_COUNT;
  RETURN v_n;
END $$;

-- ------------------------------------------------------------------ replies
-- A known lead wrote again. Dedup, store, cancel follow-ups, detect STOP, return conversation context.
CREATE OR REPLACE FUNCTION leads.fn_reply_intake(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SET timezone TO 'Asia/Kolkata' AS $$
DECLARE
  v_ch    leads.lead_channel := (p->>'channel')::leads.lead_channel;
  v_body  text := btrim(coalesce(p->>'message', ''));
  v_rows  int;
  v_lead  leads.lead;
  v_stop  boolean;
  v_n     int;
BEGIN
  INSERT INTO leads.lead_event (channel, external_id, kind, exec_id, raw)
  VALUES (v_ch, p->>'external_id', 'reply', p->>'exec_id', p->'raw')
  ON CONFLICT (external_id) DO NOTHING;
  GET DIAGNOSTICS v_rows = ROW_COUNT;
  IF v_rows = 0 THEN
    RETURN jsonb_build_object('action', 'duplicate');
  END IF;

  SELECT * INTO v_lead FROM leads.lead
  WHERE (nullif(lower(p->>'email'), '') IS NOT NULL AND lower(email) = lower(p->>'email'))
     OR (leads.fn_norm_phone(p->>'phone') IS NOT NULL AND phone = leads.fn_norm_phone(p->>'phone'))
  ORDER BY id LIMIT 1;
  IF NOT FOUND THEN
    RETURN jsonb_build_object('action', 'unknown_lead');
  END IF;

  UPDATE leads.lead_event SET lead_id = v_lead.id WHERE external_id = p->>'external_id';
  INSERT INTO leads.lead_message (lead_id, direction, channel, body, external_id)
  VALUES (v_lead.id, 'in', v_ch, v_body, p->>'external_id');
  UPDATE leads.lead SET
    last_inbound_at = now(),
    email_message_id = coalesce(nullif(p->>'email_message_id', ''), email_message_id),
    email_thread_id = coalesce(nullif(p->>'email_thread_id', ''), email_thread_id),
    email_subject = coalesce(email_subject, nullif(p->>'subject', ''))
  WHERE id = v_lead.id RETURNING * INTO v_lead;

  IF v_lead.status = 'unsubscribed' THEN
    PERFORM leads.fn_log('handle-lead-reply', 'info', v_lead.id, 'ignored: lead has unsubscribed');
    RETURN jsonb_build_object('action', 'ignore', 'lead_id', v_lead.id);
  END IF;

  -- Opt-out: short message that is (or starts with) a stop word, in English or Hindi.
  v_stop := length(v_body) <= 60 AND (
              upper(v_body) ~ '^\W*(STOP|UNSUBSCRIBE|OPT[ -]?OUT|REMOVE ME|DO NOT CONTACT|DON''T CONTACT|NO MORE)\y'
              OR v_body ~ '^\W*(बंद करो|बंद करें|रोको)');
  UPDATE leads.followup_queue SET cancelled_at = now()
  WHERE lead_id = v_lead.id AND sent_at IS NULL AND cancelled_at IS NULL;
  GET DIAGNOSTICS v_n = ROW_COUNT;

  IF v_stop THEN
    UPDATE leads.lead SET status = 'unsubscribed' WHERE id = v_lead.id;
    PERFORM leads.fn_log('handle-lead-reply', 'info', v_lead.id, 'lead unsubscribed', jsonb_build_object('channel', v_ch, 'followups_cancelled', v_n));
    RETURN jsonb_build_object('action', 'unsubscribe') || leads.fn_lead_json(v_lead.id);
  END IF;

  UPDATE leads.lead SET status = CASE status WHEN 'new' THEN 'replied'::leads.lead_status
                                             WHEN 'replied' THEN 'engaged'::leads.lead_status
                                             ELSE status END
  WHERE id = v_lead.id;
  PERFORM leads.fn_log('handle-lead-reply', 'info', v_lead.id, 'lead replied', jsonb_build_object('channel', v_ch, 'followups_cancelled', v_n));

  RETURN jsonb_build_object('action', 'converse', 'followups_cancelled', v_n, 'message', v_body,
           'history', (SELECT coalesce(jsonb_agg(jsonb_build_object('role', CASE direction WHEN 'in' THEN 'lead' ELSE 'us' END,
                                                                    'body', body, 'ts', ts) ORDER BY ts), '[]')
                       FROM (SELECT * FROM leads.lead_message WHERE lead_id = v_lead.id ORDER BY ts DESC, id DESC LIMIT 10) m))
         || leads.fn_lead_json(v_lead.id);
END $$;

CREATE OR REPLACE FUNCTION leads.fn_set_status(p_lead_id int, p_status text, p_reason text) RETURNS jsonb
LANGUAGE plpgsql AS $$
BEGIN
  IF p_status NOT IN ('new', 'replied', 'engaged', 'booked', 'unsubscribed', 'closed') THEN
    RETURN leads.fn_lead_json(p_lead_id);
  END IF;
  UPDATE leads.lead SET status = p_status::leads.lead_status WHERE id = p_lead_id AND status::text <> p_status;
  IF FOUND THEN
    UPDATE leads.followup_queue SET cancelled_at = now()
    WHERE lead_id = p_lead_id AND sent_at IS NULL AND cancelled_at IS NULL AND p_status <> 'new';
    PERFORM leads.fn_log('handle-lead-reply', 'info', p_lead_id, 'status → ' || p_status, jsonb_build_object('reason', p_reason));
  END IF;
  RETURN leads.fn_lead_json(p_lead_id);
END $$;

-- Optional booking webhook (Cal.com etc.): mark booked by email.
CREATE OR REPLACE FUNCTION leads.fn_mark_booked(p_email text) RETURNS jsonb
LANGUAGE plpgsql AS $$
DECLARE v_id int;
BEGIN
  SELECT id INTO v_id FROM leads.lead WHERE lower(email) = lower(btrim(p_email));
  IF v_id IS NULL THEN RETURN jsonb_build_object('ok', false); END IF;
  RETURN jsonb_build_object('ok', true) || leads.fn_set_status(v_id, 'booked', 'booking webhook');
END $$;

-- ------------------------------------------------------------------ follow-ups
-- Claims due follow-ups (once-only), respecting 09:00–20:00 in the lead's timezone, and builds the message.
CREATE OR REPLACE FUNCTION leads.fn_followups_claim(p_booking_url text, p_sender text, p_company text)
RETURNS jsonb LANGUAGE plpgsql SET timezone TO 'Asia/Kolkata' AS $$
DECLARE v_items jsonb;
BEGIN
  -- leads that are no longer 'new' never get follow-ups
  UPDATE leads.followup_queue f SET cancelled_at = now()
  FROM leads.lead l
  WHERE l.id = f.lead_id AND f.sent_at IS NULL AND f.cancelled_at IS NULL AND l.status <> 'new';

  -- outside sending hours → push to the next 09:00 local
  UPDATE leads.followup_queue f
  SET due_at = CASE WHEN (now() AT TIME ZONE l.timezone)::time < '09:00'
                    THEN ((now() AT TIME ZONE l.timezone)::date + time '09:00') AT TIME ZONE l.timezone
                    ELSE ((now() AT TIME ZONE l.timezone)::date + 1 + time '09:00') AT TIME ZONE l.timezone END
  FROM leads.lead l
  WHERE l.id = f.lead_id AND f.sent_at IS NULL AND f.cancelled_at IS NULL AND f.due_at <= now()
    AND NOT ((now() AT TIME ZONE l.timezone)::time >= '09:00' AND (now() AT TIME ZONE l.timezone)::time < '20:00');

  WITH due AS (
    SELECT f.id FROM leads.followup_queue f JOIN leads.lead l ON l.id = f.lead_id
    WHERE f.sent_at IS NULL AND f.cancelled_at IS NULL AND f.due_at <= now() AND l.status = 'new'
    ORDER BY f.due_at LIMIT 20
    FOR UPDATE OF f SKIP LOCKED
  ), claimed AS (
    UPDATE leads.followup_queue f SET sent_at = now(), attempts = f.attempts + 1
    FROM due WHERE f.id = due.id
    RETURNING f.id, f.lead_id, f.stage
  )
  SELECT coalesce(jsonb_agg(x), '[]') INTO v_items FROM (
    SELECT leads.fn_lead_json(c.lead_id) || jsonb_build_object(
      'followup_id', c.id, 'stage', c.stage,
      'send_via', CASE
          WHEN l.channel = 'email' AND l.email_message_id IS NOT NULL THEN 'gmail_reply'
          WHEN l.email IS NOT NULL THEN 'gmail_send'
          WHEN l.phone IS NOT NULL AND l.channel = 'whatsapp' AND l.last_inbound_at > now() - interval '23 hours' THEN 'wa_text'
          WHEN l.phone IS NOT NULL THEN 'wa_template'
          ELSE 'none' END,
      'topic', coalesce(nullif(l.score_json->>'intent', ''), 'your enquiry'),
      'subject', 'Re: ' || coalesce(l.email_subject, 'Your enquiry with ' || p_company),
      'body', CASE c.stage
        WHEN 'day1' THEN
          'Hi ' || coalesce(nullif(split_part(btrim(coalesce(l.name, '')), ' ', 1), ''), 'there') || ', just checking you saw my note about '
          || coalesce(nullif(l.score_json->>'intent', ''), 'your enquiry') || '. '
          || CASE l.tier WHEN 'hot' THEN 'If a quick call is easier, pick any slot here: ' || p_booking_url
                         WHEN 'warm' THEN 'Happy to answer any questions — what would be most useful to know?'
                         ELSE 'No pressure at all — just reply if we can help.' END
        ELSE
          'Hi ' || coalesce(nullif(split_part(btrim(coalesce(l.name, '')), ' ', 1), ''), 'there') || ', one last note from me on '
          || coalesce(nullif(l.score_json->>'intent', ''), 'your enquiry') || '. If now isn''t the right time, no problem — I''ll leave it here. '
          || CASE WHEN l.tier IN ('hot', 'warm') THEN 'If you''d like to talk it through, here''s my calendar: ' || p_booking_url ELSE '' END
        END
        || E'\n\n' || p_sender || ', ' || p_company
        || CASE WHEN l.email IS NOT NULL THEN E'\n(Reply STOP and we won''t follow up again.)' ELSE '' END
    ) AS x
    FROM claimed c JOIN leads.lead l ON l.id = c.lead_id
  ) s;
  RETURN v_items;
END $$;

CREATE OR REPLACE FUNCTION leads.fn_followup_result(p_followup_id int, p_ok boolean, p_body text, p_external_id text, p_error text)
RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE v_f leads.followup_queue; v_stage text;
BEGIN
  SELECT * INTO v_f FROM leads.followup_queue WHERE id = p_followup_id;
  IF p_ok THEN
    PERFORM leads.fn_record_outbound(v_f.lead_id,
      (SELECT channel::text FROM leads.lead WHERE id = v_f.lead_id), p_body, p_external_id, NULL);
    PERFORM leads.fn_log('followup-runner', 'info', v_f.lead_id, 'follow-up sent: ' || v_f.stage);
  ELSE
    UPDATE leads.followup_queue
    SET sent_at = NULL, due_at = now() + interval '30 minutes',
        cancelled_at = CASE WHEN attempts >= 3 THEN now() END
    WHERE id = p_followup_id;
    PERFORM leads.fn_log('followup-runner', 'warn', v_f.lead_id, 'follow-up failed: ' || v_f.stage, jsonb_build_object('error', p_error));
  END IF;
  v_stage := CASE WHEN p_ok AND v_f.stage = 'day3' THEN 'done' WHEN p_ok THEN v_f.stage ELSE NULL END;
  RETURN jsonb_build_object('lead_id', v_f.lead_id, 'followup_stage', v_stage);
END $$;

-- ------------------------------------------------------------------ HubSpot
CREATE OR REPLACE FUNCTION leads.fn_lifecycle_rank(p text) RETURNS int
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE p WHEN 'subscriber' THEN 1 WHEN 'lead' THEN 2 WHEN 'marketingqualifiedlead' THEN 3
                WHEN 'salesqualifiedlead' THEN 4 WHEN 'opportunity' THEN 5 WHEN 'customer' THEN 6 ELSE 0 END
$$;

-- Builds every HubSpot request body for a lead. mode: new | retry | reply | followup | status
CREATE OR REPLACE FUNCTION leads.fn_hubspot_payload(p_lead_id int, p_mode text, p_note text, p_followup_stage text)
RETURNS jsonb LANGUAGE plpgsql SET timezone TO 'Asia/Kolkata' AS $$
DECLARE
  l          leads.lead;
  v_first    text; v_last text;
  v_props    jsonb;
  v_life     text;
  v_lstatus  text;
  v_reasons  text;
  v_summary  text;
  v_note     text;
  v_fr       int;
  v_company  jsonb := NULL;
  v_req      jsonb := NULL;
  v_needdeal boolean;
  v_base     text := 'https://api.hubapi.com';
BEGIN
  SELECT * INTO l FROM leads.lead WHERE id = p_lead_id;
  IF NOT FOUND THEN RETURN jsonb_build_object('ok', false, 'error', 'lead not found'); END IF;

  v_first := nullif(split_part(btrim(coalesce(l.name, '')), ' ', 1), '');
  v_last  := nullif(btrim(substr(btrim(coalesce(l.name, '')), length(coalesce(v_first, '')) + 1)), '');
  v_fr    := CASE WHEN l.first_response_at IS NOT NULL THEN round(extract(epoch FROM l.first_response_at - l.first_seen_at))::int END;
  v_reasons := concat_ws(E'\n',
    (SELECT string_agg('+ ' || r, E'\n') FROM jsonb_array_elements_text(coalesce(l.score_json->'fit_reasons', '[]')) r),
    (SELECT string_agg('- ' || r, E'\n') FROM jsonb_array_elements_text(coalesce(l.score_json->'red_flags', '[]')) r));
  v_summary := concat_ws(E'\n',
    nullif('Intent: ' || coalesce(l.score_json->>'intent', ''), 'Intent: '),
    nullif('Budget: ' || coalesce(l.score_json->>'budget_signal', ''), 'Budget: '),
    nullif('Urgency: ' || coalesce(l.score_json->>'urgency', ''), 'Urgency: '),
    nullif('Company: ' || coalesce(l.enrichment->>'summary', ''), 'Company: '),
    nullif('Industry: ' || coalesce(l.enrichment->>'industry', ''), 'Industry: '),
    nullif('Size: ' || coalesce(l.enrichment->>'size_estimate', ''), 'Size: '));

  v_life := CASE l.tier WHEN 'hot' THEN 'salesqualifiedlead' WHEN 'warm' THEN 'marketingqualifiedlead' ELSE 'lead' END;
  IF l.status = 'booked' THEN v_life := 'opportunity'; END IF;
  IF leads.fn_lifecycle_rank(v_life) <= leads.fn_lifecycle_rank(l.hubspot_lifecycle) THEN v_life := NULL; END IF;  -- never move backwards

  v_lstatus := CASE l.status
    WHEN 'new' THEN CASE WHEN l.first_response_at IS NULL THEN 'NEW' ELSE 'ATTEMPTED_TO_CONTACT' END
    WHEN 'replied' THEN 'CONNECTED' WHEN 'engaged' THEN 'IN_PROGRESS' WHEN 'booked' THEN 'OPEN_DEAL'
    ELSE 'UNQUALIFIED' END;

  v_props := jsonb_strip_nulls(jsonb_build_object(
    'email', l.email, 'phone', l.phone, 'firstname', v_first, 'lastname', v_last,
    'company', l.company, 'website', l.domain,
    'ai_lead_score', l.score, 'ai_lead_tier', l.tier,
    'ai_score_reasons', nullif(v_reasons, ''), 'ai_summary', nullif(v_summary, ''),
    'lead_channel', l.channel::text, 'first_response_seconds', v_fr,
    'followup_stage', coalesce(p_followup_stage,
        CASE WHEN p_mode IN ('new', 'retry') AND l.status = 'new' THEN 'none' END,
        CASE WHEN l.status <> 'new' THEN 'done' END),
    'hs_lead_status', v_lstatus, 'lifecyclestage', v_life));

  IF l.hubspot_contact_id IS NOT NULL THEN
    v_req := jsonb_build_object('method', 'PATCH', 'url', v_base || '/crm/v3/objects/contacts/' || l.hubspot_contact_id,
                                'body', jsonb_build_object('properties', v_props), 'kind', 'patch');
  ELSIF l.email IS NOT NULL THEN
    v_req := jsonb_build_object('method', 'POST', 'url', v_base || '/crm/v3/objects/contacts/batch/upsert',
                                'body', jsonb_build_object('inputs', jsonb_build_array(jsonb_build_object(
                                          'idProperty', 'email', 'id', l.email, 'properties', v_props - 'email'))),
                                'kind', 'upsert');
  END IF;   -- phone-only: n8n searches by phone first, then PATCH or POST

  IF l.domain IS NOT NULL AND p_mode IN ('new', 'retry') THEN
    v_company := jsonb_build_object('id', l.hubspot_company_id, 'domain', l.domain,
      'search', jsonb_build_object('filterGroups', jsonb_build_array(jsonb_build_object('filters', jsonb_build_array(
                  jsonb_build_object('propertyName', 'domain', 'operator', 'EQ', 'value', l.domain)))), 'limit', 1),
      'create', jsonb_build_object('properties', jsonb_strip_nulls(jsonb_build_object(
                  'domain', l.domain, 'name', coalesce(l.company, l.domain),
                  'description', l.enrichment->>'summary', 'industry_note', NULL))));
  END IF;

  v_note := CASE
    WHEN p_mode IN ('new', 'retry') THEN
      '<b>🤖 AI lead summary</b> (' || l.channel || ')<br>'
      || '<b>Score:</b> ' || coalesce(l.score::text, '?') || '/100 · <b>' || upper(coalesce(l.tier, '?')) || '</b><br>'
      || replace(coalesce(nullif(v_summary, ''), ''), E'\n', '<br>') || '<br>'
      || CASE WHEN v_reasons <> '' THEN '<b>Reasons</b><br>' || replace(v_reasons, E'\n', '<br>') || '<br>' ELSE '' END
      || CASE WHEN l.score_json->>'suggested_reply_angle' IS NOT NULL THEN '<b>Angle:</b> ' || (l.score_json->>'suggested_reply_angle') || '<br>' ELSE '' END
      || '<b>Message:</b> ' || coalesce((SELECT body FROM leads.lead_message WHERE lead_id = l.id AND direction = 'in' ORDER BY ts DESC LIMIT 1), '')
      || CASE WHEN v_fr IS NOT NULL THEN '<br><b>First response:</b> ' || v_fr || ' s' ELSE '' END
    ELSE p_note END;

  v_needdeal := l.tier = 'hot' AND l.hubspot_deal_id IS NULL AND p_mode IN ('new', 'retry');

  RETURN jsonb_build_object(
    'ok', true, 'lead_id', l.id, 'mode', p_mode, 'phone', l.phone, 'email', l.email,
    'contact_id', l.hubspot_contact_id, 'company_id', l.hubspot_company_id, 'deal_id', l.hubspot_deal_id,
    'properties', v_props, 'contact_req', v_req,
    'phone_search', CASE WHEN v_req IS NULL THEN jsonb_build_object('filterGroups', jsonb_build_array(jsonb_build_object('filters',
                      jsonb_build_array(jsonb_build_object('propertyName', 'phone', 'operator', 'EQ', 'value', l.phone)))), 'limit', 1) END,
    'company', v_company,
    'note', CASE WHEN nullif(v_note, '') IS NOT NULL THEN jsonb_build_object('properties', jsonb_build_object(
              'hs_timestamp', to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'), 'hs_note_body', v_note)) END,
    'needs_deal', v_needdeal,
    'deal', CASE WHEN v_needdeal THEN jsonb_build_object('properties', jsonb_build_object(
              'dealname', coalesce(l.company, l.name, l.email, l.phone) || ' — New lead (AI hot)',
              'pipeline', 'default', 'dealstage', 'appointmentscheduled',
              'description', coalesce(l.score_json->>'intent', '') || coalesce(' · ' || (l.score_json->>'budget_signal'), ''))) END,
    'task', CASE WHEN v_needdeal THEN jsonb_build_object('properties', jsonb_build_object(
              'hs_timestamp', to_char((now() + interval '2 hours') AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'),
              'hs_task_subject', 'Call hot lead: ' || coalesce(l.name, l.email, l.phone) || coalesce(' (' || l.company || ')', ''),
              'hs_task_body', 'AI score ' || l.score || '/100. ' || coalesce(l.score_json->>'intent', '') || E'\n' || coalesce(v_reasons, '')
                              || E'\nContact: ' || coalesce(l.email, '') || ' ' || coalesce(l.phone, ''),
              'hs_task_status', 'NOT_STARTED', 'hs_task_priority', 'HIGH', 'hs_task_type', 'CALL')) END,
    'lifecycle_set', v_life);
END $$;

CREATE OR REPLACE FUNCTION leads.fn_set_hubspot(p_lead_id int, p_contact_id text, p_company_id text, p_deal_id text,
                                                p_task_id text, p_lifecycle text, p_portal text, p_ui_domain text)
RETURNS jsonb LANGUAGE plpgsql AS $$
BEGIN
  UPDATE leads.lead SET
    hubspot_contact_id = coalesce(nullif(p_contact_id, ''), hubspot_contact_id),
    hubspot_company_id = coalesce(nullif(p_company_id, ''), hubspot_company_id),
    hubspot_deal_id = coalesce(nullif(p_deal_id, ''), hubspot_deal_id),
    hubspot_task_id = coalesce(nullif(p_task_id, ''), hubspot_task_id),
    hubspot_lifecycle = coalesce(nullif(p_lifecycle, ''), hubspot_lifecycle),
    hubspot_synced_at = now(), hubspot_last_attempt_at = now(), hubspot_sync_attempts = 0, hubspot_last_error = NULL
  WHERE id = p_lead_id;
  PERFORM leads.fn_log('hubspot-sync', 'info', p_lead_id, 'synced to HubSpot',
                       jsonb_build_object('contact', p_contact_id, 'company', p_company_id, 'deal', p_deal_id, 'task', p_task_id));
  RETURN jsonb_build_object('ok', true, 'contact_id', p_contact_id,
    'url', 'https://' || coalesce(nullif(p_ui_domain, ''), 'app.hubspot.com') || '/contacts/' || p_portal || '/record/0-1/' || p_contact_id);
END $$;

CREATE OR REPLACE FUNCTION leads.fn_hubspot_failed(p_lead_id int, p_error text) RETURNS void
LANGUAGE sql AS $$
  UPDATE leads.lead SET hubspot_sync_attempts = hubspot_sync_attempts + 1, hubspot_last_attempt_at = now(),
                        hubspot_last_error = left(p_error, 500)
  WHERE id = p_lead_id;
  SELECT leads.fn_log('hubspot-sync', 'error', p_lead_id, 'HubSpot sync failed; lead kept in Postgres for retry', jsonb_build_object('error', left(p_error, 500)));
$$;

-- Leads whose HubSpot sync failed: retried by the follow-up runner (backoff: 10 min × attempts, max 10).
CREATE OR REPLACE FUNCTION leads.fn_hubspot_retry_due() RETURNS jsonb
LANGUAGE sql STABLE AS $$
  SELECT coalesce(jsonb_agg(jsonb_build_object('lead_id', id, 'attempts', hubspot_sync_attempts)), '[]')
  FROM (SELECT * FROM leads.lead
        WHERE hubspot_sync_attempts BETWEEN 1 AND 10
          AND (hubspot_last_attempt_at IS NULL OR hubspot_last_attempt_at < now() - make_interval(mins => 10 * hubspot_sync_attempts))
        ORDER BY id LIMIT 10) x
$$;

-- ------------------------------------------------------------------ web form gate, report, errors
CREATE OR REPLACE FUNCTION leads.fn_form_gate(p_ip text, p_valid boolean, p_reason text) RETURNS jsonb
LANGUAGE plpgsql AS $$
DECLARE v_recent int; v_accept boolean; v_reason text := p_reason;
BEGIN
  SELECT count(*) INTO v_recent FROM leads.form_hit WHERE ip = p_ip AND accepted AND ts > now() - interval '10 minutes';
  v_accept := p_valid AND v_recent < 5;
  IF p_valid AND NOT v_accept THEN v_reason := 'rate_limited'; END IF;
  INSERT INTO leads.form_hit (ip, accepted, reason) VALUES (p_ip, v_accept, v_reason);
  IF NOT v_accept THEN
    PERFORM leads.fn_log('intake-webform', 'warn', NULL, 'form submission dropped: ' || coalesce(v_reason, '?'), jsonb_build_object('ip', p_ip));
  END IF;
  RETURN jsonb_build_object('accept', v_accept, 'reason', v_reason);
END $$;

CREATE OR REPLACE FUNCTION leads.fn_weekly_report() RETURNS text
LANGUAGE sql STABLE SET timezone TO 'Asia/Kolkata' AS $$
  WITH w AS (SELECT * FROM leads.lead WHERE first_seen_at > now() - interval '7 days')
  SELECT '📊 BrightPath leads: last 7 days (to ' || to_char(now(), 'Dy DD Mon') || E')\n\n'
    || 'New leads: ' || (SELECT count(*) FROM w) || E'\n'
    || 'By source: ' || coalesce((SELECT string_agg(channel || ' ' || n, ' · ' ORDER BY n DESC) FROM (SELECT channel, count(*) n FROM w GROUP BY 1) s), '—') || E'\n'
    || 'Tiers: 🔥 hot ' || (SELECT count(*) FROM w WHERE tier = 'hot') || ' · warm ' || (SELECT count(*) FROM w WHERE tier = 'warm')
    || ' · cold ' || (SELECT count(*) FROM w WHERE tier = 'cold') || E'\n'
    || 'Median first response: ' || coalesce((SELECT round(percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM first_response_at - first_seen_at)))::text || ' s'
                                             FROM w WHERE first_response_at IS NOT NULL), '—') || E'\n'
    || 'Replied: ' || (SELECT count(*) FROM w WHERE status IN ('replied', 'engaged', 'booked'))
    || ' · Booked calls: ' || (SELECT count(*) FROM w WHERE status = 'booked')
    || ' · Unsubscribed: ' || (SELECT count(*) FROM w WHERE status = 'unsubscribed') || E'\n'
    || 'Follow-ups sent: ' || (SELECT count(*) FROM leads.followup_queue WHERE sent_at > now() - interval '7 days' AND cancelled_at IS NULL) || E'\n'
    || 'Not yet in HubSpot: ' || (SELECT count(*) FROM leads.lead WHERE hubspot_contact_id IS NULL) || E'\n\n'
    || E'Top hot leads:\n' || coalesce((SELECT string_agg(format('• %s%s: %s (%s)', coalesce(name, email, phone), coalesce(' / ' || company, ''), score, status), E'\n')
                                       FROM (SELECT * FROM w WHERE tier = 'hot' ORDER BY score DESC LIMIT 5) h), 'none')
$$;

CREATE OR REPLACE FUNCTION leads.fn_log_error(p_workflow text, p_node text, p_message text, p_exec_id text, p_payload jsonb)
RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE v_lead int;
BEGIN
  SELECT lead_id INTO v_lead FROM leads.lead_event WHERE exec_id = p_exec_id ORDER BY id DESC LIMIT 1;
  PERFORM leads.fn_log(p_workflow, 'error', v_lead, coalesce(p_node, '?') || ': ' || coalesce(p_message, ''), p_payload);
  RETURN jsonb_build_object('lead_id', v_lead);
END $$;
