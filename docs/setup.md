> 📚 [README](../README.md) · [Architecture](architecture.md) · **Setup**

# Setup

Runs on the same n8n, Postgres (database `app`, schema `leads`) and Caddy as Project 01. See [`00-setup-guide.md`](../../00-setup-guide.md).

## 1. Settings (`.env` one folder up)

| Variable | Example | Used for |
|---|---|---|
| `COMPANY_NAME` | `"BrightPath Digital"` | replies, prompts, report (quote values with spaces) |
| `SENDER_NAME` | `Abhishek` | signature and Gmail sender name |
| `BOOKING_URL` | `https://cal.com/you/strategy-call` | hot-lead CTA. **Currently a placeholder: set your real link.** |
| `OUR_EMAILS` | `you@gmail.com` | emails from these addresses (and their `+tags`) are never treated as leads |
| `OUR_EMAIL_DOMAIN` | `brightpath.com` | same, for a whole company domain (empty for Gmail) |
| `LEADS_INBOX_ADDRESS` | `you+leads@gmail.com` | Reply-To on every email we send, so replies come back labelled |
| `LEADS_GMAIL_LABEL_ID` | `Label_2` | Gmail label id of `leads` (WF-02 watches it) |
| `LEADS_WA_PHONE_NUMBER_ID` | *(empty)* | WhatsApp sending for Project 02. Empty = WhatsApp off |
| `LEADS_WA_TEMPLATE`, `LEADS_WA_TEMPLATE_LANG` | `lead_followup`, `en` | follow-ups outside the 24 h window |
| `HUBSPOT_PORTAL_ID`, `HUBSPOT_UI_DOMAIN` | `246238489`, `app-na2.hubspot.com` | record links in alerts |
| `HUBSPOT_OWNER_ID` | *(empty)* | optional owner for hot-lead tasks (the token needs `crm.objects.owners.read` to look one up) |
| `HUBSPOT_TOKEN` | `pat-…` | `scripts/hubspot-setup.sh` |
| `TEST_EMAIL` | `you@gmail.com` | test leads use `you+tag@gmail.com`, so replies land in your inbox |

Push them to the server with `bash scripts/setup-server.sh`. It also publishes the form and Caddy route, and restarts n8n and Caddy.

## 2. Credentials in n8n (shared with Project 01)

| Name | Type | Notes |
|---|---|---|
| Gmail account | Gmail OAuth2 | the sales inbox |
| HubSpot Service Key account | HubSpot App Token | scopes: contacts, companies, deals read/write, `crm.schemas.contacts.write`, plus tasks and notes |
| OpenAI | OpenAI | model from env `OPENAI_MODEL` (`gpt-5.4-nano`) |
| Telegram Alerts | Telegram | chat from env `TELEGRAM_ALERT_CHAT_ID` |
| Clinic Postgres (app) | Postgres | database `app` |
| Clinic Test Webhook | Header Auth `X-Test-Secret` | test entry point |
| WhatsApp account | WhatsApp API | sending (token must have access to the second WABA) |
| **WhatsApp OAuth (leads)** | WhatsApp OAuth | **create when the second Meta app exists** (App ID + App Secret) |

## 3. One-time steps

```bash
bash scripts/apply-sql.sh        # schema `leads` + functions (idempotent)
bash scripts/hubspot-setup.sh    # 7 custom contact properties (idempotent)
bash scripts/setup-server.sh     # env → n8n, /forms page + Caddy route
python scripts/deploy.py         # build + deploy + activate (WF-03 is skipped until its credential exists)
```

**Gmail filter (manual, 30 seconds).** In Gmail, go to Settings → Filters → Create a filter:
- **To:** `you+leads@gmail.com`
- **Then:** Apply label **leads**, and tick **Never send it to Spam**

Publish `you+leads@gmail.com` as the sales address. Lead replies come back to it because of the Reply-To header, so new leads and replies both get the label, and the bot never reads the rest of your inbox.

**WhatsApp (when ready).** Create a second Meta app with its own test number. Assign its WABA to the same system user (or create a new token), and create the n8n credential **WhatsApp OAuth (leads)** with that app's ID and secret. Set `LEADS_WA_PHONE_NUMBER_ID` in `.env`, run `setup-server.sh` and `deploy.py`, and subscribe the WABA:
`curl -X POST "https://graph.facebook.com/v23.0/<WABA_ID>/subscribed_apps" -H "Authorization: Bearer <token>"`.

**Booking webhook (optional).** `select leads.fn_mark_booked('<email>')` marks a lead booked and stops follow-ups. Point a Cal.com webhook at a small workflow that calls it.

## 4. Test

```bash
bash tests/run.sh             # 15 sample leads → prints tier / score / response time / HubSpot id
bash tests/run.sh h1 s1       # selected tags only
```

The test entry point is `POST /webhook/lead-test-intake` (header `X-Test-Secret`), with body `{"lead": {channel, name, email|phone, message, …}}`. Known leads are routed to reply handling.

To run follow-ups right away: `update leads.followup_queue set due_at = now() where lead_id = <id>;`, then wait for the next quarter-hour.

## Plug-in points

- **Paid enrichment (Apollo / Clearbit):** in WF-04, replace *Fetch Homepage → Site Text → Enrich* with an HTTP call to the provider. Keep the output shape `{summary, industry, size_estimate, company_name}`.
- **Facebook Lead Ads:** add an intake workflow (Facebook Lead Ads trigger, which needs Meta app review) that calls WF-04 with `channel: "web_form"`.
- **Other channels:** any intake only needs to call WF-04 with `{channel, name, email, phone, company, website, message, external_id}`.
