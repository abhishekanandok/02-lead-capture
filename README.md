# AI Lead Capture, Scoring & Instant Reply → HubSpot

**Leads go cold in 5 minutes. This system replies in about 5 seconds.** It captures leads from a web form, email and WhatsApp. It researches and scores each one with AI, syncs everything to **HubSpot**, and sends every lead a personal reply on the channel they used. Hot leads get a booking link, and sales gets a Telegram alert. Follow-ups run until the lead replies. It is built on self-hosted **n8n**, **OpenAI**, **Gmail**, the **Meta WhatsApp Cloud API**, **Postgres** and **HubSpot's free CRM**.

> Demo business: **BrightPath Digital** (fictional), a marketing agency selling website and ads packages from $1k to $10k.

## 📚 Documentation

| Document | What's inside |
|---|---|
| **[docs/architecture.md](docs/architecture.md)** | Flow diagram, design decisions, data model, workflow list |
| **[docs/setup.md](docs/setup.md)** | Settings, credentials, one-time steps, Gmail filter, WhatsApp, tests, plug-in points |
| **[prompts/](prompts/)** | [business facts](prompts/business.md) · [scoring rubric](prompts/scoring.md) · [first reply](prompts/reply.md) · [conversation](prompts/conversation.md) · [enrichment](prompts/enrich.md) |
| **[tests/leads.json](tests/leads.json)** | 15 realistic sample leads (5 hot, 5 warm, 5 cold, 2 duplicates, 1 spam) |

---

## The problem

Inbound leads are expensive, and most businesses answer them hours later, by which time the lead has booked someone else. Sales teams also waste time on tyre-kickers while hot leads wait in an inbox.

## What it does

| | Step | Details |
|---|---|---|
| 📥 | **Captures** | Web form (honeypot and rate limit), a Gmail sales inbox (skips newsletters, no-reply senders, bounces and auto-replies), and WhatsApp |
| 🧹 | **Dedupes** | On the message or submission id, then by email, then phone, both locally and in HubSpot. Resubmissions add a note, never a duplicate contact or deal |
| 🔎 | **Enriches (free)** | Fetches the lead's own homepage, and the AI writes a 3-line company summary with industry and size |
| 🎯 | **Scores** | 0–100 with hot, warm or cold, intent, budget, urgency, reasons and red flags. Strict JSON, temperature 0, with the arithmetic shown |
| ✉️ | **Replies in seconds** | Personal, in the lead's language, under 90 words, mentions their own detail. **Hot:** booking link. **Warm:** one qualifying question. **Cold:** a helpful next step |
| 🗂️ | **Syncs HubSpot** | Contact and company, 7 custom AI properties, an AI summary note. **Hot:** a deal in the default pipeline and a call task due in 2 hours |
| 🔥 | **Alerts sales** | Telegram message for hot leads, with score, reason, response time, the HubSpot record link and a mailto / wa.me link |
| 🔁 | **Follows up** | Day 1 and day 3, only between 09:00 and 20:00 in the lead's timezone. Stops immediately on a reply, booking or STOP |
| 💬 | **Continues the conversation** | AI answers using the last 10 messages, asks the next qualifying question, offers the call, and updates HubSpot status and notes |
| 🛑 | **Respects opt-outs** | STOP or unsubscribe (English or Hindi): one confirmation, then never contacted again on any channel |
| 📊 | **Weekly report** | Monday 09:00 on Telegram: leads by source, tier split, median response time, replies, booked calls |

## Measured results (test run with [`tests/leads.json`](tests/leads.json))

| Metric | Result |
|---|---|
| Time to first personal reply | **3–6 s** (web form and email) |
| Tier accuracy on the 15-lead set | **15 / 15** after rubric tuning (5 hot, 5 warm, 5 cold) |
| Duplicates | resubmission → same contact, same deal, note appended · repeated WhatsApp message → ignored |
| Spam | honeypot → dropped silently · backlink pitch → flagged by AI, no reply, no CRM write |
| HubSpot down | lead saved, **reply still sent**, error alert, synced automatically after the token was restored |

## Stack

| Purpose | Tool |
|---|---|
| Orchestration | **n8n** (self-hosted) |
| CRM | **HubSpot** free CRM, App Token credential, REST API v3/v4 through n8n's HTTP node |
| LLM | **OpenAI** `gpt-5.4-nano` (env `OPENAI_MODEL`), structured outputs |
| Web form | Static page at `/forms/` served by Caddy, posting to an n8n Webhook |
| Email | **Gmail** (OAuth): trigger on label `leads`, replies in the same thread |
| WhatsApp | **Meta WhatsApp Cloud API**, directly |
| State | **Postgres**, schema `leads`: dedup, follow-up queue, conversation history, metrics |
| Alerts | **Telegram** |

## How it works

```
web form ─┐
email ────┼─▶ intake ─▶ new lead? ── yes ─▶ dedup → enrich → score → reply (≈5 s) → HubSpot → 🔥 alert → queue follow-ups
WhatsApp ─┘               │
                          └─ known lead ─▶ cancel follow-ups → STOP? → AI conversation → reply → HubSpot note/status
every 15 min: due follow-ups (09–20 local, once only) + retry failed HubSpot syncs · Monday: weekly report
```

The full Mermaid diagram is in **[docs/architecture.md](docs/architecture.md)**.

## Quick start

```bash
bash scripts/apply-sql.sh        # Postgres schema `leads` + functions
bash scripts/hubspot-setup.sh    # 7 custom HubSpot properties (idempotent)
bash scripts/setup-server.sh     # settings → n8n, publish /forms page
python scripts/deploy.py         # build + deploy + activate the workflows
bash tests/run.sh                # fire the 15 sample leads, print tier / score / HubSpot id
```

Then add one Gmail filter, *to: you+leads@gmail.com → label `leads`*. See **[docs/setup.md](docs/setup.md)**.

## Design decisions: what I deliberately did not use

- **Paid enrichment (Apollo, Clearbit, ZoomInfo).** The demo is free: it uses the lead's own homepage plus an LLM summary. There is a marked plug-in point in WF-04 for a client's own provider key.
- **The Facebook Lead Ads trigger.** It needs Meta app review and a live ad account. It's an add-on: any new intake just calls WF-04.
- **Zapier, Make, Twilio, or unofficial WhatsApp libraries.** Everything is self-hosted on n8n with Meta's official Cloud API: no per-task fees, no ban risk.
- **HubSpot workflows or sequences.** Those need paid tiers. Follow-ups run in n8n, so everything works on the **free CRM**.
- **Auto-replying to newsletters, no-reply senders, bounces or our own mail.** These are filtered by headers (`List-Unsubscribe`, `Precedence`, `Auto-Submitted`), sender patterns and our own addresses.
- **Any message after a reply, a booking or an unsubscribe.** Follow-ups are cancelled the moment a lead replies, and they are re-checked when they're picked up for sending.

## Reliability

- **No lost leads:** every lead is saved to Postgres first. If HubSpot is down, the reply still goes out and the lead is re-synced by the retry job (backoff 10 min × attempts).
- **Fast webhooks:** they answer immediately, and processing runs after the response.
- **Idempotent:** a re-run never duplicates a contact, deal, task, reply or follow-up (unique keys plus stored HubSpot ids).
- **Retries with backoff** on OpenAI, Gmail, WhatsApp and Telegram (3 attempts) and HubSpot (4 attempts, for 429 rate limits).
- **Error workflow on every workflow:** a Telegram alert and a row in `event_log`.
- **No secrets in the workflow JSON:** booking URL, sender name, company name and our email domain all come from env vars.

## Acceptance tests

| # | Scenario | Result |
|---|---|---|
| 1 | Web form "website + Google Ads for my dental clinic, $3–5k, this month" | ✅ hot (80–85), reply email in 4–7 s, contact + company + deal + task + note, Telegram alert |
| 2 | Same person submits again | ✅ same contact and deal, second note appended |
| 3 | Gmail address: "just exploring prices" | ✅ warm, reply asks one qualifying question, follow-ups queued |
| 4 | WhatsApp "Hi, do you do Instagram ads?" | ✅ contact created with the phone number only · ⏳ the WhatsApp reply waits for the second Meta app |
| 5 | Lead replies | ✅ follow-ups cancelled, AI answers and asks the next question, HubSpot → CONNECTED + note |
| 6 | Fast-forward `due_at` | ✅ day-1 sent once only, inside 09:00–20:00; a lead in a night-time timezone moved to 09:00 local |
| 7 | "STOP" | ✅ unsubscribed, one confirmation, later messages and form submissions ignored, HubSpot → UNQUALIFIED |
| 8 | Newsletter / no-reply email | ✅ the filter code is verified against 8 sample emails · live Gmail needs the label filter (setup) |
| 9 | Honeypot filled | ✅ dropped, no lead, no HubSpot write |
| 10 | HubSpot token revoked | ✅ lead saved, reply sent, error alert, synced by the retry job after the token was restored |

## Project layout

| Path | Contents |
|---|---|
| [`workflows/`](workflows/) | 10 n8n workflows (generated by [`scripts/build_workflows.py`](scripts/build_workflows.py)) |
| [`sql/001_schema.sql`](sql/001_schema.sql) | Schema `leads`: lead, lead_event, lead_message, followup_queue, event_log, form_hit |
| [`sql/002_functions.sql`](sql/002_functions.sql) | Intake/dedup, replies and STOP, follow-up claiming, HubSpot payloads, rate limit, weekly report |
| [`prompts/`](prompts/) | Business facts, scoring rubric, first reply, conversation, enrichment |
| [`site/index.html`](site/index.html) | The lead form (name, email, phone, website, need, budget, timeline, honeypot) |
| [`infra/forms.caddy`](infra/forms.caddy) | Caddy route for `/forms/` |
| [`scripts/hubspot-setup.sh`](scripts/hubspot-setup.sh) | Creates the custom HubSpot properties idempotently |
| [`scripts/deploy.py`](scripts/deploy.py), [`scripts/setup-server.sh`](scripts/setup-server.sh), [`scripts/apply-sql.sh`](scripts/apply-sql.sh) | Deploy workflows, server settings, database |
| [`tests/leads.json`](tests/leads.json), [`tests/run.sh`](tests/run.sh) | 15 sample leads and the runner |

## Add-ons a client can buy

Facebook / Instagram Lead Ads intake · paid enrichment (Apollo / Clearbit) · a Cal.com webhook that marks booked calls automatically · round-robin owner assignment · SMS fallback · a lead dashboard (like Project 01's) · AI call summaries pushed to HubSpot · multi-language reply templates · A/B-tested follow-up copy.
