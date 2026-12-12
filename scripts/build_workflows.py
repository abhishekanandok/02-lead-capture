#!/usr/bin/env python3
"""Generates every n8n workflow JSON in ../workflows (BrightPath speed-to-lead system).

Run:  python scripts/build_workflows.py
Prompts in prompts/*.md are embedded at build time.
Placeholders resolved by scripts/deploy.py:
  __CRED:<name>__  credential id      __WF:<name>__  workflow id      __ENV:<VAR>__  value from ../.env
"""
import json
import pathlib
import uuid

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "workflows"
NS = uuid.UUID("2b7e3c1d-4f5a-4e6b-9c8d-1a2b3c4d5e6f")

WF = {
    "test": "Leads WF-00 test-intake",
    "form": "Leads WF-01 intake-webform",
    "email": "Leads WF-02 intake-email",
    "wa": "Leads WF-03 intake-whatsapp",
    "core": "Leads WF-04 process-new-lead",
    "reply": "Leads WF-05 handle-lead-reply",
    "followup": "Leads WF-06 followup-runner",
    "report": "Leads WF-07 weekly-report",
    "errors": "Leads WF-08 error-handler",
    "hubspot": "Leads WF-09 hubspot-sync",
}
FILES = {k: f"wf-{v.split()[1][3:].lower()}-{v.split()[2]}.json" for k, v in WF.items()}

CRED_PG = "Clinic Postgres (app)"            # same `app` database, schema `leads`
CRED_OPENAI = "OpenAI"
CRED_TG = "Telegram Alerts"
CRED_GMAIL = "Gmail account"
CRED_HUBSPOT = "HubSpot Service Key account"  # hubspotAppToken
CRED_WA = "WhatsApp account"                  # whatsAppApi (token) — used for sending
CRED_WA_TRIGGER = "WhatsApp OAuth (leads)"    # whatsAppTriggerApi of the SECOND Meta app (optional)
CRED_TEST_HOOK = "Clinic Test Webhook"        # httpHeaderAuth X-Test-Secret

OPTIONAL_CREDS = {CRED_WA_TRIGGER}
OPTIONAL_WORKFLOWS = {"wa": CRED_WA_TRIGGER}  # deployed only when that credential exists


def cred(kind, name):
    return {kind: {"id": f"__CRED:{name}__", "name": name}}


def wfref(key):
    return {"__rl": True, "mode": "id", "value": f"__WF:{WF[key]}__", "cachedResultName": WF[key]}


RETRY = {"retryOnFail": True, "maxTries": 3, "waitBetweenTries": 2000}
RETRY_HS = {"retryOnFail": True, "maxTries": 4, "waitBetweenTries": 3000}   # HubSpot 429s: wait and retry
CONTINUE = {"onError": "continueRegularOutput"}
GRAPH = "https://graph.facebook.com/{{ $env.WA_GRAPH_VERSION || 'v23.0' }}"
HS = "https://api.hubapi.com"


class Workflow:
    def __init__(self, key):
        self.key, self.name, self.nodes, self.connections = key, WF[key], [], {}

    def node(self, name, ntype, version, params, pos, creds=None, **extra):
        n = {"id": str(uuid.uuid5(NS, f"{self.key}/{name}")), "name": name, "type": ntype,
             "typeVersion": version, "position": list(pos), "parameters": params}
        if creds:
            n["credentials"] = creds
        n.update(extra)
        self.nodes.append(n)
        return name

    def connect(self, src, dst, out=0, kind="main"):
        outs = self.connections.setdefault(src, {}).setdefault(kind, [])
        while len(outs) <= out:
            outs.append([])
        outs[out].append({"node": dst, "type": kind, "index": 0})

    def chain(self, *names):
        for a, b in zip(names, names[1:]):
            self.connect(a, b)

    def to_json(self, error_workflow=True):
        s = {"executionOrder": "v1", "timezone": "Asia/Kolkata", "saveManualExecutions": True,
             "callerPolicy": "workflowsFromSameOwner"}
        if error_workflow:
            s["errorWorkflow"] = f"__WF:{WF['errors']}__"
        return {"name": self.name, "nodes": self.nodes, "connections": self.connections, "settings": s}


# ------------------------------------------------------------------ node helpers
def pg(wf, name, query, params_expr, pos, **extra):
    p = {"operation": "executeQuery", "query": query, "options": {}}
    if params_expr:
        p["options"]["queryReplacement"] = "={{ " + params_expr + " }}"
    return wf.node(name, "n8n-nodes-base.postgres", 2.6, p, pos, cred("postgres", CRED_PG), **extra)


def code(wf, name, js, pos, per_item=False):
    p = {"jsCode": js}
    if per_item:
        p["mode"] = "runOnceForEachItem"
    return wf.node(name, "n8n-nodes-base.code", 2, p, pos)


def cond_if(wf, name, expr, pos):
    return wf.node(name, "n8n-nodes-base.if", 2.2, {
        "conditions": {
            "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "loose", "version": 2},
            "conditions": [{"id": str(uuid.uuid5(NS, f"{wf.key}/{name}/c")), "leftValue": "={{ " + expr + " }}",
                            "rightValue": "", "operator": {"type": "boolean", "operation": "true", "singleValue": True}}],
            "combinator": "and"},
        "looseTypeValidation": True, "options": {}}, pos)


def switch_expr(wf, name, n_out, expr, pos):
    return wf.node(name, "n8n-nodes-base.switch", 3.2,
                   {"mode": "expression", "numberOutputs": n_out, "output": "={{ " + expr + " }}"}, pos)


def telegram(wf, name, text_expr, pos, **extra):
    return wf.node(name, "n8n-nodes-base.telegram", 1.2, {
        "resource": "message", "operation": "sendMessage", "chatId": "={{ $env.TELEGRAM_ALERT_CHAT_ID }}",
        "text": "={{ " + text_expr + " }}",
        "additionalFields": {"appendAttribution": False, "disable_web_page_preview": True}},
        pos, cred("telegramApi", CRED_TG), **RETRY, **extra)


def http(wf, name, method, url, pos, body_expr=None, cred_type=None, cred_name=None, timeout=None, **extra):
    p = {"method": method, "url": url, "options": {}}
    if cred_type:
        p.update({"authentication": "predefinedCredentialType", "nodeCredentialType": cred_type})
    if body_expr:
        p.update({"sendBody": True, "specifyBody": "json", "jsonBody": "={{ " + body_expr + " }}"})
    if timeout:
        p["options"]["timeout"] = timeout
    return wf.node(name, "n8n-nodes-base.httpRequest", 4.2, p, pos,
                   cred(cred_type, cred_name) if cred_type else None, **extra)


def openai(wf, name, pos, **extra):
    """POSTs $json.req to OpenAI chat completions (structured output)."""
    return http(wf, name, "POST", "https://api.openai.com/v1/chat/completions", pos, "JSON.stringify($json.req)",
                "openAiApi", CRED_OPENAI, timeout=60000, **extra)


def hubspot(wf, name, method, url_expr, pos, body_expr=None, **extra):
    return http(wf, name, method, url_expr, pos, body_expr, "hubspotAppToken", CRED_HUBSPOT, timeout=30000,
                **RETRY_HS, **extra)


def sub_trigger(wf, name, fields, pos=(0, 0)):
    return wf.node(name, "n8n-nodes-base.executeWorkflowTrigger", 1.1, {
        "inputSource": "workflowInputs",
        "workflowInputs": {"values": [{"name": f, "type": t} for f, t in fields]}}, pos)


def call_wf(wf, name, key, values, pos, wait=True, **extra):
    """Execute Workflow node passing `values` (field -> expression) to a sub-workflow."""
    return wf.node(name, "n8n-nodes-base.executeWorkflow", 1.2, {
        "source": "database", "workflowId": wfref(key),
        "workflowInputs": {
            "mappingMode": "defineBelow", "value": values, "matchingColumns": [],
            "schema": [{"id": f, "displayName": f, "required": False, "defaultMatch": False, "display": True,
                        "canBeUsedToMatch": True, "type": "object" if f in ("lead", "msg") else "string",
                        "removed": False} for f in values],
            "attemptToConvertTypes": True, "convertFieldsToString": False},
        "mode": "each", "options": {"waitForSubWorkflow": wait}}, pos, **extra)


def prompt(name):
    return (ROOT / "prompts" / f"{name}.md").read_text(encoding="utf8")


JS_LIB = r"""
const ENV = {
  company: $env.COMPANY_NAME || 'BrightPath Digital',
  sender: $env.SENDER_NAME || 'The BrightPath team',
  booking: $env.BOOKING_URL || 'https://cal.com/brightpath-digital/strategy-call',
  model: $env.OPENAI_MODEL || 'gpt-5.4-nano',
};
function render(tpl, vals) {
  return tpl.replace(/\{\{(\w+)\}\}/g, (_, k) => (vals[k] === undefined || vals[k] === null || vals[k] === '' ? '—' : String(vals[k])));
}
function oai(system, user, schemaName, schema, temperature) {
  return { model: ENV.model, temperature, messages: [{ role: 'system', content: system }, { role: 'user', content: user }],
           response_format: { type: 'json_schema', json_schema: { name: schemaName, strict: true, schema } } };
}
function parseOai(j) {
  try { return JSON.parse(j.choices[0].message.content); } catch (e) { return null; }
}
const str = { type: 'string' };
const strArr = { type: 'array', items: { type: 'string' } };
function obj(props) { return { type: 'object', additionalProperties: false, required: Object.keys(props), properties: props }; }
"""

BUSINESS = prompt("business")


def senders(wf, compose, x, y):
    """Switch on $json.send_via → Gmail reply / Gmail send / WhatsApp text / WhatsApp template / none,
    then 'Send Result' (one item per message: ok, external_id, error). Returns the result node name."""
    sw = switch_expr(wf, "Send Via", 5,
                     "(i => i < 0 ? 4 : i)(['gmail_reply', 'gmail_send', 'wa_text', 'wa_template', 'none'].indexOf($json.send_via))", (x, y))
    gmail_opts = {"appendAttribution": False, "senderName": "={{ $env.SENDER_NAME }}",
                  "replyTo": "={{ $env.LEADS_INBOX_ADDRESS }}"}
    wf.node("Gmail Reply", "n8n-nodes-base.gmail", 2.1, {
        "resource": "message", "operation": "reply", "messageId": "={{ $json.email_message_id }}",
        "emailType": "text", "message": "={{ $json.body }}",
        "options": {**gmail_opts, "replyToSenderOnly": True}},
        (x + 240, y - 240), cred("gmailOAuth2", CRED_GMAIL), **RETRY, **CONTINUE)
    wf.node("Gmail Send", "n8n-nodes-base.gmail", 2.1, {
        "resource": "message", "operation": "send", "sendTo": "={{ $json.email }}", "subject": "={{ $json.subject }}",
        "emailType": "text", "message": "={{ $json.body }}", "options": gmail_opts},
        (x + 240, y - 120), cred("gmailOAuth2", CRED_GMAIL), **RETRY, **CONTINUE)
    http(wf, "WhatsApp Text", "POST", "=" + GRAPH + "/{{ $env.LEADS_WA_PHONE_NUMBER_ID }}/messages", (x + 240, y),
         "JSON.stringify({ messaging_product: 'whatsapp', to: $json.wa_to, type: 'text', text: { preview_url: false, body: $json.body } })",
         "whatsAppApi", CRED_WA, **RETRY, **CONTINUE)
    http(wf, "WhatsApp Template", "POST", "=" + GRAPH + "/{{ $env.LEADS_WA_PHONE_NUMBER_ID }}/messages", (x + 240, y + 120),
         "JSON.stringify({ messaging_product: 'whatsapp', to: $json.wa_to, type: 'template', template: { name: $env.LEADS_WA_TEMPLATE || 'lead_followup', "
         "language: { code: $env.LEADS_WA_TEMPLATE_LANG || 'en' }, components: [{ type: 'body', parameters: ["
         "{ type: 'text', text: $json.first_name || 'there' }, { type: 'text', text: $json.topic || 'your enquiry' }] }] } })",
         "whatsAppApi", CRED_WA, **RETRY, **CONTINUE)
    code(wf, "No Channel", "return $input.all().map(i => ({ json: { error: 'no channel available to reply (no email, WhatsApp disabled)', skipped: true } }));",
         (x + 240, y + 240))
    code(wf, "Send Result", f"""
const src = $('{compose}').item.json;
const j = $json;
const err = j.error ? (typeof j.error === 'string' ? j.error : (j.error.message || JSON.stringify(j.error))) : null;
const extId = j.id || (j.messages && j.messages[0] && j.messages[0].id) || null;
return {{ json: {{ ...src, sent_ok: !err && !!extId, external_id: extId, thread_id: j.threadId || null,
                  send_error: err, skipped: !!j.skipped,
                  sent_channel: String(src.send_via).startsWith('gmail') ? 'email' : 'whatsapp' }} }};
""", (x + 480, y), per_item=True)
    for i, n in enumerate(["Gmail Reply", "Gmail Send", "WhatsApp Text", "WhatsApp Template", "No Channel"]):
        wf.connect(sw, n, i)
        wf.connect(n, "Send Result")
    return sw, "Send Result"


def send_via_js(kind):
    """JS snippet computing send_via for a lead object `L` (kind: first reply / conversation)."""
    return r"""
function sendVia(L) {
  const waOn = !!$env.LEADS_WA_PHONE_NUMBER_ID;
  if (L.channel_in === 'whatsapp' || (L.channel === 'whatsapp' && !L.email)) return waOn && L.wa_to ? 'wa_text' : 'none';
  if (L.email && L.email_message_id && (L.channel_in || L.channel) === 'email') return 'gmail_reply';
  if (L.email) return 'gmail_send';
  if (L.wa_to) return waOn ? (L.in_wa_window ? 'wa_text' : 'wa_template') : 'none';
  return 'none';
}
"""


# ================================================================== WF-09 hubspot-sync
def hubspot_sync():
    wf = Workflow("hubspot")
    sub_trigger(wf, "When called", [("lead_id", "string"), ("mode", "string"), ("note", "string"), ("followup_stage", "string")])
    pg(wf, "Payload", "select leads.fn_hubspot_payload($1::int, $2, $3, $4) as p",
       "[$json.lead_id, $json.mode || 'new', $json.note || null, $json.followup_stage || null]", (220, 0))
    cond_if(wf, "Phone-only?", "!$json.p.contact_req", (440, 0))
    hubspot(wf, "Search By Phone", "POST", HS + "/crm/v3/objects/contacts/search", (660, -120), "JSON.stringify($json.p.phone_search)")
    code(wf, "Contact Request", f"""
const p = $('Payload').first().json.p;
let req = p.contact_req;
if (!req) {{
  const found = $json.results && $json.results[0] && $json.results[0].id;
  req = found ? {{ method: 'PATCH', url: '{HS}/crm/v3/objects/contacts/' + found, body: {{ properties: p.properties }}, kind: 'patch' }}
              : {{ method: 'POST', url: '{HS}/crm/v3/objects/contacts', body: {{ properties: p.properties }}, kind: 'create' }};
}}
return [{{ json: {{ req }} }}];
""", (880, 0))
    wf.node("Upsert Contact", "n8n-nodes-base.httpRequest", 4.2, {
        "method": "={{ $json.req.method }}", "url": "={{ $json.req.url }}",
        "authentication": "predefinedCredentialType", "nodeCredentialType": "hubspotAppToken",
        "sendBody": True, "specifyBody": "json", "jsonBody": "={{ JSON.stringify($json.req.body) }}",
        "options": {"timeout": 30000}}, (1100, 0), cred("hubspotAppToken", CRED_HUBSPOT), **RETRY_HS)
    code(wf, "Contact Id", """
const id = ($json.results && $json.results[0] && $json.results[0].id) || $json.id;
if (!id) throw new Error('HubSpot did not return a contact id: ' + JSON.stringify($json).slice(0, 300));
return [{ json: { contact_id: String(id) } }];
""", (1320, 0))

    cond_if(wf, "Has Company?", "!!$('Payload').first().json.p.company", (1540, 0))
    cond_if(wf, "Company Known?", "!!$('Payload').first().json.p.company.id", (1760, -160))
    hubspot(wf, "Find Company", "POST", HS + "/crm/v3/objects/companies/search", (1980, -80),
            "JSON.stringify($('Payload').first().json.p.company.search)")
    cond_if(wf, "Company Found?", "!!($json.results && $json.results.length)", (2200, -80))
    hubspot(wf, "Create Company", "POST", HS + "/crm/v3/objects/companies", (2420, 0),
            "JSON.stringify($('Payload').first().json.p.company.create)")
    code(wf, "Company Id", """
const p = $('Payload').first().json.p;
const id = ($json.results && $json.results[0] && $json.results[0].id) || ($json.properties && $json.id) || p.company.id;
return [{ json: { company_id: String(id) } }];
""", (2640, -160))
    hubspot(wf, "Associate Company", "PUT",
            "=" + HS + "/crm/v4/objects/contact/{{ $('Contact Id').first().json.contact_id }}/associations/default/company/{{ $('Company Id').first().json.company_id }}",
            (2860, -160))

    cond_if(wf, "Link Company?", "$('Company Id').isExecuted", (2860, 0))
    cond_if(wf, "Has Note?", "!!$('Payload').first().json.p.note", (3080, 0))
    hubspot(wf, "Add Note", "POST", HS + "/crm/v3/objects/notes", (3300, -80),
            "JSON.stringify({ ...$('Payload').first().json.p.note, associations: [{ to: { id: $('Contact Id').first().json.contact_id }, "
            "types: [{ associationCategory: 'HUBSPOT_DEFINED', associationTypeId: 202 }] }] })")
    cond_if(wf, "Needs Deal?", "$('Payload').first().json.p.needs_deal === true", (3520, 0))
    hubspot(wf, "Create Deal", "POST", HS + "/crm/v3/objects/deals", (3740, -80),
            "JSON.stringify({ ...$('Payload').first().json.p.deal, associations: ["
            "{ to: { id: $('Contact Id').first().json.contact_id }, types: [{ associationCategory: 'HUBSPOT_DEFINED', associationTypeId: 3 }] }]"
            ".concat($('Company Id').isExecuted ? [{ to: { id: $('Company Id').first().json.company_id }, types: [{ associationCategory: 'HUBSPOT_DEFINED', associationTypeId: 5 }] }] : []) })")
    hubspot(wf, "Create Task", "POST", HS + "/crm/v3/objects/tasks", (3960, -80),
            "JSON.stringify({ properties: { ...$('Payload').first().json.p.task.properties, "
            "...($env.HUBSPOT_OWNER_ID ? { hubspot_owner_id: $env.HUBSPOT_OWNER_ID } : {}) }, associations: ["
            "{ to: { id: $('Contact Id').first().json.contact_id }, types: [{ associationCategory: 'HUBSPOT_DEFINED', associationTypeId: 204 }] },"
            "{ to: { id: $('Create Deal').first().json.id }, types: [{ associationCategory: 'HUBSPOT_DEFINED', associationTypeId: 216 }] }] })")
    pg(wf, "Save Ids", "select leads.fn_set_hubspot($1::int, $2, $3, $4, $5, $6, $7, $8) as r",
       "[$('Payload').first().json.p.lead_id, $('Contact Id').first().json.contact_id, "
       "$('Company Id').isExecuted ? $('Company Id').first().json.company_id : null, "
       "$('Create Deal').isExecuted ? String($('Create Deal').first().json.id) : null, "
       "$('Create Task').isExecuted ? String($('Create Task').first().json.id) : null, "
       "$('Payload').first().json.p.lifecycle_set, $env.HUBSPOT_PORTAL_ID, $env.HUBSPOT_UI_DOMAIN]", (4180, 0), **RETRY)
    code(wf, "Result", "return [{ json: $json.r }];", (4400, 0))

    # Company first: if it already exists when the contact is created, HubSpot's own
    # "auto-create companies" setting links to it instead of creating a duplicate.
    wf.chain("When called", "Payload", "Has Company?")
    wf.connect("Has Company?", "Company Known?", 0)
    wf.connect("Has Company?", "Phone-only?", 1)
    wf.connect("Company Known?", "Company Id", 0)
    wf.connect("Company Known?", "Find Company", 1)
    wf.connect("Find Company", "Company Found?")
    wf.connect("Company Found?", "Company Id", 0)
    wf.connect("Company Found?", "Create Company", 1)
    wf.connect("Create Company", "Company Id")
    wf.connect("Company Id", "Phone-only?")
    wf.connect("Phone-only?", "Search By Phone", 0)
    wf.connect("Phone-only?", "Contact Request", 1)
    wf.chain("Search By Phone", "Contact Request", "Upsert Contact", "Contact Id", "Link Company?")
    wf.connect("Link Company?", "Associate Company", 0)
    wf.connect("Link Company?", "Has Note?", 1)
    wf.connect("Associate Company", "Has Note?")
    wf.connect("Has Note?", "Add Note", 0)
    wf.connect("Has Note?", "Needs Deal?", 1)
    wf.connect("Add Note", "Needs Deal?")
    wf.connect("Needs Deal?", "Create Deal", 0)
    wf.connect("Needs Deal?", "Save Ids", 1)
    wf.chain("Create Deal", "Create Task", "Save Ids", "Result")
    return wf


# ================================================================== WF-04 process-new-lead (core)
SCORE_SCHEMA_JS = """obj({ score_math: str, score: { type: 'integer' }, tier: { type: 'string', enum: ['hot', 'warm', 'cold'] }, intent: str,
  budget_signal: str, urgency: str, fit_reasons: strArr, red_flags: strArr, suggested_reply_angle: str, language: str,
  is_spam: { type: 'boolean' } })"""


def core():
    wf = Workflow("core")
    sub_trigger(wf, "When called", [("lead", "object")])
    pg(wf, "Intake", "select leads.fn_intake($1::jsonb || jsonb_build_object('exec_id', $2::text)) as r",
       "[JSON.stringify($json.lead || {}), $execution.id]", (220, 0), **RETRY)
    cond_if(wf, "Process?", "$json.r.ok === true && !$json.r.duplicate && !$json.r.unsubscribed", (440, 0))

    # --- enrichment (free: their own homepage + LLM)
    cond_if(wf, "Has Website?", "!!$json.r.domain", (660, -160))
    http(wf, "Fetch Homepage", "GET", "=https://{{ $json.r.domain }}", (880, -240), timeout=5000,
         **CONTINUE, alwaysOutputData=True)
    wf.nodes[-1]["parameters"]["options"].update({"response": {"response": {"responseFormat": "text", "outputPropertyName": "html"}},
                                                  "redirect": {"redirect": {"maxRedirects": 3}}})
    code(wf, "Site Text", """
const html = typeof $json.html === 'string' ? $json.html : (typeof $json.data === 'string' ? $json.data : '');
const text = html.replace(/<script[\\s\\S]*?<\\/script>/gi, ' ').replace(/<style[\\s\\S]*?<\\/style>/gi, ' ')
  .replace(/<[^>]+>/g, ' ').replace(/&nbsp;/g, ' ').replace(/&amp;/g, '&').replace(/\\s+/g, ' ').trim().slice(0, 6000);
return [{ json: { site_text: text, ok: text.length > 200 } }];
""", (1100, -240))
    cond_if(wf, "Enough Text?", "$json.ok", (1320, -240))
    code(wf, "Build Enrich Request", JS_LIB + "const TPL = " + json.dumps(prompt("enrich")) + ";\n" + """
const r = $('Intake').first().json.r;
const sys = render(TPL, { domain: r.domain, site_text: $json.site_text });
return [{ json: { req: oai(sys, 'Summarise this company.', 'company_research',
  obj({ summary: str, industry: str, size_estimate: str, company_name: str }), 0) } }];
""", (1540, -320))
    openai(wf, "Enrich", (1760, -320), **RETRY, **CONTINUE)
    code(wf, "Parse Enrichment", JS_LIB + "const e = parseOai($json); return [{ json: { enrichment: e } }];", (1980, -320))

    # --- scoring (structured output, temp 0, retry once, fallback warm)
    code(wf, "Build Score Request", JS_LIB + "const TPL = " + json.dumps(prompt("scoring")) + ";\nconst BUSINESS = " + json.dumps(BUSINESS) + ";\n" + """
const r = $('Intake').first().json.r;
const enr = $('Parse Enrichment').isExecuted ? $('Parse Enrichment').first().json.enrichment : null;
const vals = { company_name: ENV.company, booking_url: ENV.booking };
const sys = render(TPL, { ...vals, business: render(BUSINESS, vals), channel: r.channel_in, name: r.name, email: r.email,
  free_mail: r.free_mail, phone: r.phone, company: r.company, domain: r.domain, budget: r.budget, timeline: r.timeline,
  enrichment: enr ? `${enr.company_name}: ${enr.summary} (${enr.industry}, ${enr.size_estimate})` : 'none', message: r.message });
return [{ json: { req: oai(sys, 'Score this lead now.', 'lead_score', """ + SCORE_SCHEMA_JS + """, 0), enrichment: enr } }];
""", (2200, 0))
    openai(wf, "Score", (2420, 0), **RETRY, **CONTINUE)
    VALIDATE = JS_LIB + """
const s = parseOai($json);
const valid = !!s && Number.isInteger(s.score) && s.score >= 0 && s.score <= 100 && ['hot', 'warm', 'cold'].includes(s.tier);
return [{ json: { valid, score: s } }];
"""
    code(wf, "Validate Score", VALIDATE, (2640, 0))
    cond_if(wf, "Valid?", "$json.valid", (2860, 0))
    wf.node("Score Retry", "n8n-nodes-base.httpRequest", 4.2, {
        "method": "POST", "url": "https://api.openai.com/v1/chat/completions",
        "authentication": "predefinedCredentialType", "nodeCredentialType": "openAiApi",
        "sendBody": True, "specifyBody": "json", "jsonBody": "={{ JSON.stringify($('Build Score Request').first().json.req) }}",
        "options": {"timeout": 60000}}, (3080, 120), cred("openAiApi", CRED_OPENAI), **RETRY, **CONTINUE)
    code(wf, "Validate Retry", VALIDATE.replace("return [{ json: { valid, score: s } }];",
         "return [{ json: { valid: true, score: valid ? s : { score: 50, tier: 'warm', intent: 'unclear', budget_signal: 'unknown', "
         "urgency: 'unknown', fit_reasons: [], red_flags: ['AI scoring failed; fallback'], suggested_reply_angle: 'ask what they need', "
         "language: 'English', is_spam: false, fallback: true } } }];"), (3300, 120))
    pg(wf, "Save Score", "select leads.fn_save_score($1::int, $2::jsonb, $3::jsonb) as lead",
       "[$('Intake').first().json.r.lead_id, JSON.stringify($json.score), "
       "JSON.stringify($('Build Score Request').first().json.enrichment || null)]", (3520, 0), **RETRY)
    cond_if(wf, "Spam?", "$json.lead.score_json && $json.lead.score_json.is_spam === true", (3740, 0))
    pg(wf, "Log Spam", "select leads.fn_log('process-new-lead', 'warn', $1::int, 'AI flagged as spam; no reply, no CRM sync')",
       "[$json.lead.lead_id]", (3960, -140))

    # --- personal reply on the same channel
    code(wf, "Build Reply Request", JS_LIB + "const TPL = " + json.dumps(prompt("reply")) + ";\nconst BUSINESS = " + json.dumps(BUSINESS) + ";\n" + """
const L = $json.lead; const r = $('Intake').first().json.r; const s = L.score_json || {};
const vals = { company_name: ENV.company, booking_url: ENV.booking, sender_name: ENV.sender };
const ch = r.channel_in === 'whatsapp' || (!L.email && L.phone) ? 'whatsapp' : 'email';
const sys = render(TPL, { ...vals, business: render(BUSINESS, vals), channel: ch, name: L.name, company: L.company,
  tier: L.tier, score: L.score, intent: s.intent, angle: s.suggested_reply_angle, message: r.message });
return [{ json: { req: oai(sys, 'Write the reply now.', 'first_reply', obj({ subject: str, body: str }), 0.4) } }];
""", (3960, 100))
    openai(wf, "Write Reply", (4180, 100), **RETRY, **CONTINUE)
    code(wf, "Compose Reply", JS_LIB + send_via_js("first") + """
const L = $('Save Score').first().json.lead; const r = $('Intake').first().json.r;
const out = parseOai($json) || {};
const first = L.first_name || 'there';
const fallback = {
  hot: `Hi ${first},\\n\\nThanks for reaching out about ${(L.score_json || {}).intent || 'your project'}. The quickest next step is a free 20-minute strategy call: ${ENV.booking}\\n\\n${ENV.sender}\\n${ENV.company}`,
  warm: `Hi ${first},\\n\\nThanks for getting in touch! To point you in the right direction, what budget range and timeline do you have in mind?\\n\\n${ENV.sender}\\n${ENV.company}`,
  cold: `Hi ${first},\\n\\nThanks for your message. Happy to help whenever you're ready; just reply with what you're working on.\\n\\n${ENV.sender}\\n${ENV.company}`,
}[L.tier || 'warm'];
const lead = { ...L, channel_in: r.channel_in, email_message_id: r.email_message_id || L.email_message_id };
const subject = r.subject ? (r.subject.startsWith('Re:') ? r.subject : 'Re: ' + r.subject) : (out.subject || `Your enquiry with ${ENV.company}`);
return [{ json: { ...lead, send_via: sendVia(lead), subject, body: (out.body || fallback).trim(),
                  topic: (L.score_json || {}).intent || 'your enquiry', ai_reply: !!out.body } }];
""", (4400, 100))
    sw, result = senders(wf, "Compose Reply", 4620, 100)
    cond_if(wf, "Sent?", "$json.sent_ok", (5340, 100))
    pg(wf, "Record Reply", "select leads.fn_record_outbound($1::int, $2, $3, $4, $5) as o",
       "[$json.lead_id, $json.sent_channel, $json.body, $json.external_id, $json.thread_id]", (5560, 0), **RETRY)
    pg(wf, "Log Send Failure", "select leads.fn_log('process-new-lead', $1, $2::int, $3, $4::jsonb)",
       "[$json.skipped ? 'warn' : 'error', $json.lead_id, $json.skipped ? 'no reply channel available' : 'first reply failed', "
       "JSON.stringify({ send_via: $json.send_via, error: $json.send_error })]", (5560, 200))
    telegram(wf, "Alert Send Failure",
             "'⚠️ Could not send the first reply to lead #' + $('Send Result').first().json.lead_id + ' (' + "
             "($('Send Result').first().json.email || $('Send Result').first().json.phone) + ') via ' + $('Send Result').first().json.send_via + "
             "'\\n' + ($('Send Result').first().json.send_error || '')", (5780, 200), **CONTINUE)

    # --- CRM sync (never blocks the reply; failures are retried by WF-06)
    call_wf(wf, "Sync HubSpot", "hubspot", {"lead_id": "={{ $('Send Result').first().json.lead_id }}", "mode": "new",
                                             "note": "", "followup_stage": ""}, (6000, 100), **CONTINUE)
    code(wf, "After Sync", """
const ok = !!($json.contact_id && $json.url);
const err = ok ? null : (typeof $json.error === 'string' ? $json.error : JSON.stringify($json.error || $json).slice(0, 400));
return [{ json: { hubspot_ok: ok, hubspot_url: $json.url || null, contact_id: $json.contact_id || null, hubspot_error: err } }];
""", (6220, 100))
    cond_if(wf, "HubSpot Failed?", "!$json.hubspot_ok", (6440, 100))
    pg(wf, "Mark HubSpot Pending", "select leads.fn_hubspot_failed($1::int, $2)",
       "[$('Send Result').first().json.lead_id, $json.hubspot_error]", (6660, 220), **RETRY)
    cond_if(wf, "Hot?", "$('Send Result').first().json.tier === 'hot'", (6880, 100))
    telegram(wf, "Hot Lead Alert", """(() => {
  const L = $('Send Result').first().json; const s = L.score_json || {}; const a = $('After Sync').first().json;
  const fr = $('Record Reply').isExecuted ? $('Record Reply').first().json.o.first_response_seconds : null;
  return '🔥 HOT lead (' + L.score + '/100): ' + (L.name || L.email || L.phone) + (L.company ? ' · ' + L.company : '') + '\\n'
    + 'Wants: ' + (s.intent || '?') + (s.budget_signal ? ' · budget: ' + s.budget_signal : '') + (s.urgency ? ' · ' + s.urgency : '') + '\\n'
    + 'Why: ' + ((s.fit_reasons || [])[0] || '-') + '\\n'
    + 'Source: ' + L.channel_in + (fr !== null ? ' · replied in ' + fr + ' s' : ' · reply NOT sent') + '\\n'
    + 'HubSpot: ' + (a.hubspot_url || 'not synced yet (will retry)') + '\\n'
    + (L.email ? 'Email: mailto:' + L.email + '\\n' : '') + (L.wa_to ? 'WhatsApp: https://wa.me/' + L.wa_to : '');
})()""", (7100, 0), **CONTINUE)
    pg(wf, "Queue Follow-ups",
       "select case when $2::boolean then leads.fn_queue_followups($1::int) else 0 end as queued",   # no reply sent → no follow-ups
       "[$('Send Result').first().json.lead_id, $('Send Result').first().json.sent_ok === true]", (7320, 100), **RETRY)
    code(wf, "Summary", """
const L = $('Send Result').first().json; const a = $('After Sync').first().json;
return [{ json: { lead_id: L.lead_id, tier: L.tier, score: L.score, replied_via: L.sent_ok ? L.send_via : null,
  hubspot_contact_id: a.contact_id, hubspot_url: a.hubspot_url, followups_queued: $json.queued } }];
""", (7540, 100))

    wf.chain("When called", "Intake", "Process?")
    wf.connect("Process?", "Has Website?", 0)
    wf.connect("Has Website?", "Fetch Homepage", 0)
    wf.connect("Has Website?", "Build Score Request", 1)
    wf.chain("Fetch Homepage", "Site Text", "Enough Text?")
    wf.connect("Enough Text?", "Build Enrich Request", 0)
    wf.connect("Enough Text?", "Build Score Request", 1)
    wf.chain("Build Enrich Request", "Enrich", "Parse Enrichment", "Build Score Request", "Score", "Validate Score", "Valid?")
    wf.connect("Valid?", "Save Score", 0)
    wf.connect("Valid?", "Score Retry", 1)
    wf.chain("Score Retry", "Validate Retry", "Save Score", "Spam?")
    wf.connect("Spam?", "Log Spam", 0)
    wf.connect("Spam?", "Build Reply Request", 1)
    wf.chain("Build Reply Request", "Write Reply", "Compose Reply", sw)
    wf.connect(result, "Sent?")
    wf.connect("Sent?", "Record Reply", 0)
    wf.connect("Sent?", "Log Send Failure", 1)
    wf.connect("Log Send Failure", "Alert Send Failure")
    wf.connect("Record Reply", "Sync HubSpot")
    wf.connect("Alert Send Failure", "Sync HubSpot")
    wf.chain("Sync HubSpot", "After Sync", "HubSpot Failed?")
    wf.connect("HubSpot Failed?", "Mark HubSpot Pending", 0)
    wf.connect("HubSpot Failed?", "Hot?", 1)
    wf.connect("Mark HubSpot Pending", "Hot?")
    wf.connect("Hot?", "Hot Lead Alert", 0)
    wf.connect("Hot?", "Queue Follow-ups", 1)
    wf.connect("Hot Lead Alert", "Queue Follow-ups")
    wf.connect("Queue Follow-ups", "Summary")
    return wf


# ================================================================== WF-05 handle-lead-reply
def reply():
    wf = Workflow("reply")
    sub_trigger(wf, "When called", [("msg", "object")])
    pg(wf, "Reply Intake", "select leads.fn_reply_intake($1::jsonb || jsonb_build_object('exec_id', $2::text)) as r",
       "[JSON.stringify($json.msg || {}), $execution.id]", (220, 0), **RETRY)
    switch_expr(wf, "Action", 3, "({ converse: 0, unsubscribe: 1 })[$json.r.action] ?? 2", (440, 0))   # 2 = duplicate/ignored/unknown: stop quietly
    code(wf, "Build Conversation Request", JS_LIB + "const TPL = " + json.dumps(prompt("conversation")) + ";\nconst BUSINESS = " + json.dumps(BUSINESS) + ";\n" + """
const r = $json.r; const s = r.score_json || {};
const vals = { company_name: ENV.company, booking_url: ENV.booking, sender_name: ENV.sender };
const history = (r.history || []).map(m => `${m.role}: ${String(m.body || '').slice(0, 600)}`).join('\\n');
const ch = $('When called').first().json.msg.channel === 'whatsapp' ? 'whatsapp' : 'email';
const sys = render(TPL, { ...vals, business: render(BUSINESS, vals), name: r.name, company: r.company, channel: ch,
  tier: r.tier, intent: s.intent, budget: r.budget || s.budget_signal, timeline: r.timeline || s.urgency, history, message: r.message });
return [{ json: { req: oai(sys, 'Write your reply now.', 'conversation_reply',
  obj({ reply: str, status_hint: { type: 'string', enum: ['engaged', 'booked', 'not_interested'] }, note: str }), 0.3) } }];
""", (660, -100))
    openai(wf, "Converse", (880, -100), **RETRY, **CONTINUE)
    COMPOSE_COMMON = JS_LIB + send_via_js("conv") + """
const r = $('Reply Intake').first().json.r; const m = $('When called').first().json.msg;
const lead = { ...r, channel_in: m.channel, email_message_id: m.email_message_id || r.email_message_id };
const subj = m.subject ? (m.subject.startsWith('Re:') ? m.subject : 'Re: ' + m.subject) : ('Re: ' + (r.email_subject || 'Your enquiry with ' + ENV.company));
"""
    code(wf, "Compose", COMPOSE_COMMON + """
const out = parseOai($json) || {};
const body = (out.reply || `Thanks ${r.first_name || ''}! ${ENV.sender} from our team will get back to you shortly. If it's easier, grab a time here: ${ENV.booking}`).trim();
const hint = out.status_hint || 'engaged';
return [{ json: { ...lead, send_via: sendVia(lead), subject: subj, body, new_status: hint === 'booked' ? 'booked' : (hint === 'not_interested' ? 'closed' : null),
  hubspot_note: `<b>Lead replied (${m.channel}):</b> ${String(r.message || '').slice(0, 1000)}<br><b>AI replied:</b> ${body}<br><b>Note:</b> ${out.note || '-'}` } }];
""", (1100, -100))
    code(wf, "Compose Opt-out", COMPOSE_COMMON + """
const body = m.channel === 'whatsapp' ? "You're unsubscribed. We won't message you again. Thanks!"
  : `Hi ${r.first_name || 'there'},\\n\\nYou're unsubscribed. We won't contact you again. If that was a mistake, just reply.\\n\\n${ENV.sender}\\n${ENV.company}`;
return [{ json: { ...lead, send_via: sendVia(lead), subject: subj, body, new_status: null,
  hubspot_note: `<b>Lead unsubscribed</b> via ${m.channel}: "${String(r.message || '').slice(0, 200)}". No further messages will be sent.` } }];
""", (880, 120))
    # both branches share one sender block; 'Send Result' reads whichever compose node ran
    sw, result = senders(wf, "Compose", 1320, 0)
    for n in wf.nodes:
        if n["name"] == "Send Result":
            n["parameters"]["jsCode"] = n["parameters"]["jsCode"].replace(
                "const src = $('Compose').item.json;",
                "const src = $('Compose').isExecuted ? $('Compose').item.json : $('Compose Opt-out').item.json;")
    cond_if(wf, "Sent?", "$json.sent_ok", (2040, 0))
    pg(wf, "Record Reply", "select leads.fn_record_outbound($1::int, $2, $3, $4, $5) as o",
       "[$json.lead_id, $json.sent_channel, $json.body, $json.external_id, $json.thread_id]", (2260, -100), **RETRY)
    pg(wf, "Log Send Failure", "select leads.fn_log('handle-lead-reply', 'error', $1::int, 'reply failed', $2::jsonb)",
       "[$json.lead_id, JSON.stringify({ send_via: $json.send_via, error: $json.send_error })]", (2260, 100))
    pg(wf, "Update Status", "select leads.fn_set_status($1::int, $2, 'ai conversation') as l",
       "[$('Send Result').first().json.lead_id, $('Send Result').first().json.new_status || 'keep']", (2480, 0), **RETRY)
    call_wf(wf, "Sync HubSpot", "hubspot", {"lead_id": "={{ $('Send Result').first().json.lead_id }}", "mode": "reply",
                                             "note": "={{ $('Send Result').first().json.hubspot_note }}", "followup_stage": ""},
            (2700, 0), **CONTINUE)
    code(wf, "After Sync", """
const ok = !!$json.contact_id;
return [{ json: { hubspot_ok: ok, error: ok ? null : JSON.stringify($json.error || $json).slice(0, 300) } }];
""", (2920, 0))
    cond_if(wf, "HubSpot Failed?", "!$json.hubspot_ok", (3140, 0))
    pg(wf, "Mark HubSpot Pending", "select leads.fn_hubspot_failed($1::int, $2)",
       "[$('Send Result').first().json.lead_id, $json.error]", (3360, 80))

    wf.chain("When called", "Reply Intake", "Action")
    wf.connect("Action", "Build Conversation Request", 0)
    wf.connect("Action", "Compose Opt-out", 1)
    wf.chain("Build Conversation Request", "Converse", "Compose", sw)
    wf.connect("Compose Opt-out", sw)
    wf.connect(result, "Sent?")
    wf.connect("Sent?", "Record Reply", 0)
    wf.connect("Sent?", "Log Send Failure", 1)
    wf.connect("Record Reply", "Update Status")
    wf.connect("Log Send Failure", "Update Status")
    wf.chain("Update Status", "Sync HubSpot", "After Sync", "HubSpot Failed?")
    wf.connect("HubSpot Failed?", "Mark HubSpot Pending", 0)
    return wf


# ================================================================== WF-06 followup-runner (+ HubSpot retry job)
def followup():
    wf = Workflow("followup")
    wf.node("Every 15 Minutes", "n8n-nodes-base.scheduleTrigger", 1.2,
            {"rule": {"interval": [{"field": "cronExpression", "expression": "*/15 * * * *"}]}}, (0, 100))
    pg(wf, "Claim Due Follow-ups", "select f from jsonb_array_elements(leads.fn_followups_claim($1, $2, $3)) f",
       "[$env.BOOKING_URL || 'https://cal.com/brightpath-digital/strategy-call', $env.SENDER_NAME || 'The BrightPath team', $env.COMPANY_NAME || 'BrightPath Digital']",
       (220, 0), **RETRY)
    code(wf, "Prepare Follow-up", """
const waOn = !!$env.LEADS_WA_PHONE_NUMBER_ID;
return $input.all().map(i => {
  const f = i.json.f;
  let via = f.send_via;
  if (via.startsWith('wa_') && !waOn) via = 'none';
  return { json: { ...f, send_via: via } };
});
""", (440, 0))
    sw, result = senders(wf, "Prepare Follow-up", 660, 0)
    pg(wf, "Record Follow-up", "select leads.fn_followup_result($1::int, $2::boolean, $3, $4, $5) as r",
       "[$json.followup_id, $json.sent_ok, $json.body, $json.external_id, $json.send_error]", (1380, 0), **RETRY)
    cond_if(wf, "Sent?", "!!$json.r.followup_stage", (1600, 0))
    call_wf(wf, "Update HubSpot Stage", "hubspot", {"lead_id": "={{ $json.r.lead_id }}", "mode": "followup",
                                                   "note": "", "followup_stage": "={{ $json.r.followup_stage }}"},
            (1820, -60), **CONTINUE)

    pg(wf, "HubSpot Retry Due", "select (x->>'lead_id')::int as lead_id from jsonb_array_elements(leads.fn_hubspot_retry_due()) x",
       None, (220, 300), **RETRY)
    call_wf(wf, "Retry HubSpot Sync", "hubspot", {"lead_id": "={{ $json.lead_id }}", "mode": "retry", "note": "",
                                                 "followup_stage": ""}, (440, 300), **CONTINUE)
    code(wf, "Retry Result", """
const src = $('HubSpot Retry Due').item.json;
return { json: { lead_id: src.lead_id, ok: !!$json.contact_id, error: $json.contact_id ? null : JSON.stringify($json.error || $json).slice(0, 300) } };
""", (660, 300), per_item=True)
    cond_if(wf, "Still Failing?", "!$json.ok", (880, 300))
    pg(wf, "Count Failure", "select leads.fn_hubspot_failed($1::int, $2)", "[$json.lead_id, $json.error]", (1100, 380))

    wf.connect("Every 15 Minutes", "Claim Due Follow-ups")
    wf.connect("Every 15 Minutes", "HubSpot Retry Due")
    wf.chain("Claim Due Follow-ups", "Prepare Follow-up", sw)
    wf.chain(result, "Record Follow-up", "Sent?")
    wf.connect("Sent?", "Update HubSpot Stage", 0)
    wf.chain("HubSpot Retry Due", "Retry HubSpot Sync", "Retry Result", "Still Failing?")
    wf.connect("Still Failing?", "Count Failure", 0)
    return wf


# ================================================================== intake workflows
def form():
    wf = Workflow("form")
    wf.node("Lead Form", "n8n-nodes-base.webhook", 2,
            {"httpMethod": "POST", "path": "lead-form", "responseMode": "responseNode", "options": {}},
            (0, 0), webhookId=str(uuid.uuid5(NS, "form/webhook")))
    code(wf, "Validate", r"""
const b = $json.body || {}; const h = $json.headers || {};
const s = v => String(v ?? '').trim().slice(0, 2000);
const email = s(b.email).toLowerCase(); const phone = s(b.phone);
const ip = String(h['x-forwarded-for'] || h['x-real-ip'] || '').split(',')[0].trim() || 'unknown';
let reason = null;
if (s(b.fax_number)) reason = 'honeypot';                                  // hidden field only bots fill
else if (!email && !phone) reason = 'email or phone required';
else if (email && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) reason = 'invalid email';
else if (!s(b.message)) reason = 'message required';
else if (Number(b.elapsed_ms || 0) > 0 && Number(b.elapsed_ms) < 2500) reason = 'too fast (bot)';
// submission id from the page (protects against double clicks); fallback: hash of fields + minute
let h32 = 2166136261; const key = [email, phone, s(b.message), Math.floor(Date.now() / 60000)].join('|');
for (let i = 0; i < key.length; i++) { h32 ^= key.charCodeAt(i); h32 = Math.imul(h32, 16777619) >>> 0; }
const external_id = 'form:' + (s(b.submission_id).replace(/[^\w-]/g, '').slice(0, 64) || h32.toString(16));
return [{ json: { ip, valid: !reason, reason, lead: {
  channel: 'web_form', name: s(b.name), email, phone, company: s(b.company), website: s(b.website),
  message: s(b.message), budget: s(b.budget), timeline: s(b.timeline), external_id,
  received_at: new Date().toISOString(), raw: { ...b, ip } } } }];
""", (220, 0))
    pg(wf, "Gate (rate limit + log)", "select leads.fn_form_gate($1, $2::boolean, $3) as g",
       "[$json.ip, $json.valid, $json.reason]", (440, 0), **RETRY)
    wf.node("Respond", "n8n-nodes-base.respondToWebhook", 1.1, {
        "respondWith": "json",
        "responseBody": "={{ JSON.stringify((() => { const g = $json.g; const v = $('Validate').first().json;"
                        " if (g.accept || v.reason === 'honeypot' || v.reason === 'too fast (bot)') return { ok: true, message: 'Thanks! We\\'ll get back to you within a minute.' };"
                        " if (g.reason === 'rate_limited') return { ok: false, message: 'Too many submissions. Please try again in a few minutes.' };"
                        " return { ok: false, message: 'Please check the form: ' + v.reason + '.' }; })()) }}",
        "options": {"responseCode": "={{ $json.g.accept || ['honeypot', 'too fast (bot)'].includes($('Validate').first().json.reason) ? 200 : ($json.g.reason === 'rate_limited' ? 429 : 400) }}"},
    }, (660, 0))
    cond_if(wf, "Accepted?", "$('Gate (rate limit + log)').first().json.g.accept", (880, 0))
    call_wf(wf, "Process Lead", "core", {"lead": "={{ $('Validate').first().json.lead }}"}, (1100, -60), wait=False)
    wf.chain("Lead Form", "Validate", "Gate (rate limit + log)", "Respond", "Accepted?")
    wf.connect("Accepted?", "Process Lead", 0)
    return wf


def email():
    wf = Workflow("email")
    wf.node("Gmail: label 'leads'", "n8n-nodes-base.gmailTrigger", 1.2, {
        "pollTimes": {"item": [{"mode": "everyMinute"}]}, "simple": False,
        "filters": {"labelIds": ["__ENV:LEADS_GMAIL_LABEL_ID__"]}, "options": {}},
        (0, 0), cred("gmailOAuth2", CRED_GMAIL))
    code(wf, "Filter & Normalize", r"""
// Skip automated mail: no-reply senders, bounces, bulk/list mail, auto-replies, and our own messages.
const ours = String($env.OUR_EMAILS || '').toLowerCase().split(',').map(s => s.trim()).filter(Boolean);
const ourDomain = String($env.OUR_EMAIL_DOMAIN || '').toLowerCase().trim();
const base = a => a.replace(/\+[^@]*@/, '@');
return $input.all().map(i => {
  const j = i.json;
  const H = {};
  const raw = j.headers || {};
  for (const [k, v] of Object.entries(raw)) {
    const val = String(Array.isArray(v) ? v[0] : v);
    H[k.toLowerCase()] = val.replace(new RegExp('^' + k + ':\\s*', 'i'), '');
  }
  const fromObj = (j.from && j.from.value && j.from.value[0]) || {};
  let fromAddr = String(fromObj.address || '').toLowerCase();
  let fromName = fromObj.name || '';
  if (!fromAddr && H.from) { const m = H.from.match(/<([^>]+)>/); fromAddr = (m ? m[1] : H.from).trim().toLowerCase(); fromName = H.from.replace(/<[^>]+>/, '').replace(/"/g, '').trim(); }
  const subject = j.subject || H.subject || '';
  let text = String(j.text || '').replace(/\r/g, '');
  const cut = text.search(/\n(On .{5,200}wrote:|-{2,}\s*Original Message|From: .+\n)/i);
  if (cut > 0) text = text.slice(0, cut);
  text = text.split('\n').filter(l => !l.startsWith('>')).join('\n').trim().slice(0, 4000);
  const precedence = (H.precedence || '').toLowerCase();
  const auto = (H['auto-submitted'] || 'no').toLowerCase();
  let ignore = null;
  if (!fromAddr) ignore = 'no sender';
  else if (/(^|[._-])(no-?reply|do-?not-?reply|mailer-daemon|postmaster|bounce[s]?|notifications?)([._+-]|@)/.test(fromAddr)) ignore = 'automated sender';
  else if (ours.includes(base(fromAddr)) || ours.includes(fromAddr) || (ourDomain && fromAddr.endsWith('@' + ourDomain))) ignore = 'our own mail';
  else if (H['list-unsubscribe'] || H['list-id']) ignore = 'newsletter / list mail';
  else if (['bulk', 'list', 'junk'].includes(precedence)) ignore = 'bulk mail';
  else if (auto !== 'no') ignore = 'auto-submitted';
  else if (/^(out of office|automatic reply|auto[- ]?reply|undeliverable|delivery status)/i.test(subject)) ignore = 'auto-reply';
  else if (!text) ignore = 'empty body';
  const domain = fromAddr.split('@')[1] || '';
  return { json: { ignore, from: fromAddr, subject, msg: {
    channel: 'email', name: fromName, email: fromAddr, message: text, subject,
    external_id: 'gmail:' + j.id, email_message_id: j.id, email_thread_id: j.threadId,
    website: domain, received_at: new Date().toISOString(), raw: { from: fromAddr, subject } } } };
});
""", (220, 0))
    cond_if(wf, "Ignore?", "!!$json.ignore", (440, 0))
    pg(wf, "Log Ignored", "select leads.fn_log('intake-email', 'info', null, 'email ignored: ' || $1, $2::jsonb)",
       "[$json.ignore, JSON.stringify({ from: $json.from, subject: $json.subject })]", (660, -120))
    pg(wf, "Known Lead?", "select leads.fn_lookup($1, null) as l", "[$json.msg.email]", (660, 100), **RETRY)
    cond_if(wf, "Existing Lead?", "!!$json.l.lead_id", (880, 100))
    call_wf(wf, "Handle Reply", "reply", {"msg": "={{ $('Filter & Normalize').item.json.msg }}"}, (1100, 20))
    call_wf(wf, "Process New Lead", "core", {"lead": "={{ $('Filter & Normalize').item.json.msg }}"}, (1100, 180))
    wf.chain("Gmail: label 'leads'", "Filter & Normalize", "Ignore?")
    wf.connect("Ignore?", "Log Ignored", 0)
    wf.connect("Ignore?", "Known Lead?", 1)
    wf.connect("Known Lead?", "Existing Lead?")
    wf.connect("Existing Lead?", "Handle Reply", 0)
    wf.connect("Existing Lead?", "Process New Lead", 1)
    return wf


def whatsapp():
    wf = Workflow("wa")
    wf.node("WhatsApp Trigger", "n8n-nodes-base.whatsAppTrigger", 1,
            {"updates": ["messages"], "options": {"messageStatusUpdates": []}},
            (0, 0), cred("whatsAppTriggerApi", CRED_WA_TRIGGER), webhookId=str(uuid.uuid5(NS, "wa/trigger")))
    code(wf, "Normalize", r"""
const out = [];
for (const i of $input.all()) {
  const v = i.json;
  for (const m of (v.messages || [])) {
    const digits = String(m.from || '').replace(/\D/g, '');
    const c = (v.contacts || []).find(x => x.wa_id === m.from);
    let text = m.type === 'text' ? (m.text && m.text.body) : m.type === 'button' ? (m.button && m.button.text)
             : m.type === 'interactive' ? ((m.interactive.button_reply || m.interactive.list_reply || {}).title) : `[${m.type} message]`;
    out.push({ json: { msg: { channel: 'whatsapp', name: c && c.profile ? c.profile.name : '', phone: '+' + digits,
      message: String(text || '').slice(0, 4000), external_id: 'wa:' + m.id, received_at: new Date().toISOString(),
      raw: { type: m.type } } } });
  }
}
return out;
""", (220, 0))
    pg(wf, "Known Lead?", "select leads.fn_lookup(null, $1) as l", "[$json.msg.phone]", (440, 0), **RETRY)
    cond_if(wf, "Existing Lead?", "!!$json.l.lead_id", (660, 0))
    call_wf(wf, "Handle Reply", "reply", {"msg": "={{ $('Normalize').item.json.msg }}"}, (880, -80))
    call_wf(wf, "Process New Lead", "core", {"lead": "={{ $('Normalize').item.json.msg }}"}, (880, 80))
    wf.chain("WhatsApp Trigger", "Normalize", "Known Lead?", "Existing Lead?")
    wf.connect("Existing Lead?", "Handle Reply", 0)
    wf.connect("Existing Lead?", "Process New Lead", 1)
    return wf


def test_intake():
    wf = Workflow("test")
    wf.node("Test Intake", "n8n-nodes-base.webhook", 2,
            {"httpMethod": "POST", "path": "lead-test-intake", "authentication": "headerAuth",
             "responseMode": "onReceived", "options": {}},
            (0, 0), cred("httpHeaderAuth", CRED_TEST_HOOK), webhookId=str(uuid.uuid5(NS, "test/webhook")))
    code(wf, "Normalize", """
const b = $json.body || {}; const l = b.lead || b;
return [{ json: { msg: { ...l, external_id: l.external_id || ('test:' + Date.now() + ':' + Math.random().toString(36).slice(2, 8)),
  received_at: new Date().toISOString() } } }];
""", (220, 0))
    pg(wf, "Known Lead?", "select leads.fn_lookup($1, $2) as l", "[$json.msg.email || null, $json.msg.phone || null]", (440, 0))
    cond_if(wf, "Reply?", "!!$json.l.lead_id && $('Normalize').first().json.msg.channel !== 'web_form'", (660, 0))
    call_wf(wf, "Handle Reply", "reply", {"msg": "={{ $('Normalize').first().json.msg }}"}, (880, -80))
    call_wf(wf, "Process New Lead", "core", {"lead": "={{ $('Normalize').first().json.msg }}"}, (880, 80))
    wf.chain("Test Intake", "Normalize", "Known Lead?", "Reply?")
    wf.connect("Reply?", "Handle Reply", 0)
    wf.connect("Reply?", "Process New Lead", 1)
    return wf


# ================================================================== report + errors
def report():
    wf = Workflow("report")
    wf.node("Monday 09:00 IST", "n8n-nodes-base.scheduleTrigger", 1.2,
            {"rule": {"interval": [{"field": "cronExpression", "expression": "0 9 * * 1"}]}}, (0, 0))
    pg(wf, "Build Report", "select leads.fn_weekly_report() as text", None, (220, 0))
    telegram(wf, "Send Report", "$json.text", (440, 0))
    wf.chain("Monday 09:00 IST", "Build Report", "Send Report")
    return wf


def errors():
    wf = Workflow("errors")
    wf.node("Error Trigger", "n8n-nodes-base.errorTrigger", 1, {}, (0, 0))
    code(wf, "Extract", r"""
const e = $json.execution || {}; const t = $json.trigger || {}; const err = e.error || t.error || {};
return [{ json: { workflow: ($json.workflow && $json.workflow.name) || 'unknown', exec_id: e.id ? String(e.id) : null,
  url: e.url || null, node: e.lastNodeExecuted || (err.node && err.node.name) || null,
  message: String(err.message || err.description || 'Unknown error').slice(0, 800) } }];
""", (220, 0))
    pg(wf, "Log", "select leads.fn_log_error($1, $2, $3, $4, $5::jsonb) as r",
       "[$json.workflow, $json.node, $json.message, $json.exec_id, JSON.stringify($json)]", (440, 0))
    telegram(wf, "Alert", "'🚨 ' + $('Extract').item.json.workflow + ' failed\\nNode: ' + ($('Extract').item.json.node || '?') + "
             "'\\nError: ' + $('Extract').item.json.message + ($json.r.lead_id ? '\\nLead #' + $json.r.lead_id + ' is saved in Postgres; nothing is lost.' : '') + "
             "($('Extract').item.json.url ? '\\n' + $('Extract').item.json.url : '')", (660, 0))
    wf.chain("Error Trigger", "Extract", "Log", "Alert")
    return wf


BUILDERS = {"hubspot": hubspot_sync, "core": core, "reply": reply, "followup": followup, "form": form,
            "email": email, "wa": whatsapp, "test": test_intake, "report": report, "errors": errors}


def main():
    OUT.mkdir(exist_ok=True)
    for key, fn in BUILDERS.items():
        wf = fn()
        (OUT / FILES[key]).write_text(json.dumps(wf.to_json(error_workflow=(key != "errors")), indent=2, ensure_ascii=False) + "\n",
                                      encoding="utf8")
        print(f"wrote workflows/{FILES[key]}  ({len(wf.nodes)} nodes)")


if __name__ == "__main__":
    main()
