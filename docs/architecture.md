> 📚 [README](../README.md) · **Architecture** · [Setup](setup.md) · Prompts: [scoring](../prompts/scoring.md) · [reply](../prompts/reply.md) · [conversation](../prompts/conversation.md)

# Architecture

## Flow

```mermaid
flowchart TD
    subgraph Intake
      F[Web form /forms/] -->|POST /webhook/lead-form| W1[WF-01 intake-webform<br/>validate · honeypot · rate limit<br/>responds at once]
      G[Gmail label 'leads'] --> W2[WF-02 intake-email<br/>skip no-reply / bulk / auto / own mail]
      WA[WhatsApp, 2nd Meta app] --> W3[WF-03 intake-whatsapp]
      T[Test entry<br/>/webhook/lead-test-intake] -.-> W0[WF-00 test-intake]
    end
    W2 & W3 & W0 --> K{Known lead?}
    W1 --> CORE
    K -->|no| CORE
    K -->|yes| REPLY

    subgraph CORE [WF-04 process-new-lead]
      direction TB
      C1[fn_intake: dedup on external_id,<br/>match lead by email then phone] --> C2[Enrich: GET homepage → LLM summary<br/>skipped for free-mail domains]
      C2 --> C3[Score: LLM + strict JSON schema, temp 0<br/>retry once → fallback warm]
      C3 --> C4[Reply: LLM, same language, < 90 words,<br/>CTA by tier]
      C4 --> C5[Send on the same channel<br/>Gmail reply · Gmail send · WhatsApp]
      C5 --> C6[record first_response_at]
      C6 --> C7[WF-09 hubspot-sync]
      C7 --> C8[🔥 Telegram alert if hot]
      C8 --> C9[queue follow-ups +24 h, +72 h]
    end

    subgraph REPLY [WF-05 handle-lead-reply]
      R1[fn_reply_intake: dedup, cancel follow-ups,<br/>STOP → unsubscribed] --> R2[LLM continues with last 10 messages] --> R3[send · status · HubSpot note]
    end

    subgraph HS [WF-09 hubspot-sync]
      H1[company by domain: find or create] --> H2[contact: batch upsert by email<br/>or search by phone] --> H3[associate · note] --> H4[hot: deal + task due in 2 h]
    end
    C7 --> HS
    R3 --> HS

    CRON1[WF-06 every 15 min] --> FU[claim due follow-ups<br/>09:00–20:00 lead's timezone, once only] --> HS
    CRON1 --> RETRY[retry leads whose HubSpot sync failed] --> HS
    CRON2[WF-07 Monday 09:00] --> REP[Telegram weekly report]
    ERR[WF-08 Error Trigger] --> TG[Telegram alert + event_log]
```

## Why it is built this way

| Decision | Reason |
|---|---|
| **Reply first, CRM second** | Speed-to-lead is the product. The reply goes out before HubSpot is touched, so a slow or down CRM never delays or blocks it. A HubSpot failure leaves the lead in Postgres with `hubspot_contact_id = null`, and WF-06 retries with backoff (10 min × attempts, up to 10). |
| **Postgres is the system of record** | Dedup (`lead_event.external_id` UNIQUE), the follow-up queue, conversation history and metrics live in schema `leads`. HubSpot gets a projection. |
| **Contact upsert by email** (`batch/upsert`, `idProperty=email`) | Atomic and immune to HubSpot's search-index lag, so a quick resubmission can't create a duplicate contact. Phone-only leads (WhatsApp) use search, then create. Ids are cached on the lead row. |
| **Company before contact** | If the company already exists when the contact is created, HubSpot's own "auto-create companies" setting links to it instead of creating a duplicate. |
| **Deal and task only once** | `hubspot_deal_id` is stored on the lead, so a resubmission adds a note but never a second deal. |
| **Structured outputs** | Scoring uses a strict JSON schema at temperature 0. It is validated, retried once, and falls back to `warm` with the red flag "AI scoring failed", so a lead is never dropped because of the LLM. |
| **Follow-ups claimed atomically** | `fn_followups_claim` uses `FOR UPDATE SKIP LOCKED` and sets `sent_at` when it claims an item, so a follow-up is sent once even if two runs overlap. A failed send is released and retried in 30 minutes (max 3 attempts). |
| **Sending hours in the lead's timezone** | Items due outside 09:00–20:00 local time are moved to the next 09:00 (`lead.timezone`, default Asia/Kolkata). |
| **Opt-out everywhere** | STOP / unsubscribe (English or Hindi) → `unsubscribed`: one confirmation, then every channel and every future submission is ignored. |
| **Prompts as files** | `prompts/*.md` are embedded at build time. `business.md` is the only source of facts the AI may claim. |
| **Free enrichment** | The lead's own homepage (5 s timeout, HTML stripped, 6k characters) plus an LLM summary. Plug-in point for paid providers: replace the *Fetch Homepage → Enrich* nodes in WF-04 (see setup). |

## Data model (schema `leads` in database `app`)

```mermaid
erDiagram
    lead ||--o{ lead_event : "dedup"
    lead ||--o{ lead_message : "conversation"
    lead ||--o{ followup_queue : "day1 / day3"
    lead { int id PK
           text email UK
           text phone UK "E.164"
           text name
           text company
           text domain
           enum channel "web_form/email/whatsapp"
           int score
           text tier "hot/warm/cold"
           jsonb score_json
           jsonb enrichment
           enum status "new/replied/engaged/booked/unsubscribed/closed"
           timestamptz first_seen_at
           timestamptz first_response_at
           text email_message_id "reply in same Gmail thread"
           text hubspot_contact_id
           text hubspot_deal_id
           int hubspot_sync_attempts }
    lead_event { bigint id PK
                 text external_id UK "gmail:… / wa:… / form:…"
                 enum channel
                 text kind "new_lead / reply"
                 text exec_id
                 jsonb raw }
    lead_message { bigint id PK
                   int lead_id FK
                   text direction "in/out"
                   text body }
    followup_queue { int id PK
                     int lead_id FK
                     text stage "day1/day3 (unique per lead)"
                     timestamptz due_at
                     timestamptz sent_at
                     timestamptz cancelled_at }
    event_log { bigint id PK
                text workflow
                text level
                int lead_id
                text message
                jsonb payload }
    form_hit { text ip
               bool accepted
               text reason }
```

## Workflows

| File | Name | Trigger |
|---|---|---|
| `wf-00-test-intake.json` | Leads WF-00 test-intake | POST `/webhook/lead-test-intake` (header `X-Test-Secret`) |
| `wf-01-intake-webform.json` | Leads WF-01 intake-webform | POST `/webhook/lead-form` (public) |
| `wf-02-intake-email.json` | Leads WF-02 intake-email | Gmail, label `leads`, every minute |
| `wf-03-intake-whatsapp.json` | Leads WF-03 intake-whatsapp | WhatsApp Trigger (second Meta app). Deployed once its credential exists |
| `wf-04-process-new-lead.json` | Leads WF-04 process-new-lead | sub-workflow |
| `wf-05-handle-lead-reply.json` | Leads WF-05 handle-lead-reply | sub-workflow |
| `wf-06-followup-runner.json` | Leads WF-06 followup-runner | every 15 min (also the HubSpot retry job) |
| `wf-07-weekly-report.json` | Leads WF-07 weekly-report | Monday 09:00 IST |
| `wf-08-error-handler.json` | Leads WF-08 error-handler | Error Trigger (set on all others) |
| `wf-09-hubspot-sync.json` | Leads WF-09 hubspot-sync | sub-workflow |
