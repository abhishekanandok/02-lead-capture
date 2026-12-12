#!/usr/bin/env bash
# Fires the sample leads in tests/leads.json and prints score / tier / HubSpot id for each.
#   bash tests/run.sh            # all leads
#   bash tests/run.sh h1 w2 s1   # only these tags
#
# • Web-form and email leads go through the test entry point (/webhook/lead-test-intake), which runs the same
#   core workflow as the real channels. The spam lead goes through the PUBLIC form (/webhook/lead-form), so it
#   tests the honeypot.
# • Lead emails use plus-addresses of TEST_EMAIL, so every reply lands in your own inbox.
# • Hot leads send Telegram alerts and every lead creates or updates a HubSpot contact. Use a test HubSpot portal.
# Needs: ../.env (N8N_HOST, TEST_WEBHOOK_SECRET, TEST_EMAIL), ssh access to the box for DB reads, python.
set -uo pipefail
cd "$(dirname "$0")/.."
export PYTHONIOENCODING=utf-8
PY=python3; command -v python3 >/dev/null && python3 -c "" 2>/dev/null || PY=python
SSH_TARGET="${SSH_TARGET:-ec2-user@54.163.193.44}"
SSH_KEY="${SSH_KEY:-$HOME/.ssh/anand-n8n.pem}"
sql() { ssh -i "$SSH_KEY" -o LogLevel=ERROR "$SSH_TARGET" 'cd ~/n8n && sudo docker compose exec -T postgres psql -U n8n -d app -At -F " | "' <<<"$1" 2>/dev/null; }

$PY - "$@" <<'PY' || exit 1
import json, re, sys, time, urllib.request, pathlib
root = pathlib.Path('.')
env = {}
for line in (root.resolve().parent / '.env').read_text(encoding='utf8').splitlines():
    m = re.match(r'\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*$', line)
    if m: env[m.group(1)] = m.group(2).strip('"\'')
user, dom = env['TEST_EMAIL'].split('@')
leads = json.loads((root / 'tests' / 'leads.json').read_text(encoding='utf8'))
only = set(sys.argv[1:])
run_id = str(int(time.time()))
ext = {}
for L in leads:
    if only and L['tag'] not in only: continue
    lead = {k: v for k, v in L.items() if k not in ('tag', 'expect', 'duplicate_of', 'same_external_id', 'spam')}
    if 'email' in lead:
        lead['email'] = re.sub(r'\{\{TEST_EMAIL:(\w+)\}\}', lambda m: f"{user}+{m.group(1)}.{run_id}@{dom}", lead['email'])
    if L.get('same_external_id'):
        lead['external_id'] = ext.get(L['duplicate_of'], 'test:dup')
    else:
        lead['external_id'] = f"test:{run_id}:{L['tag']}"
    ext[L['tag']] = lead['external_id']
    if L.get('spam'):
        url, headers, body = f"https://{env['N8N_HOST']}/webhook/lead-form", {}, lead
    else:
        url, headers, body = f"https://{env['N8N_HOST']}/webhook/lead-test-intake", {'X-Test-Secret': env['TEST_WEBHOOK_SECRET']}, {'lead': lead}
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method='POST', headers={'Content-Type': 'application/json', **headers})
    with urllib.request.urlopen(req, timeout=30) as r:
        print(f"sent {L['tag']:<3} {L['channel']:<9} expect {L['expect']:<16} → HTTP {r.status}")
    time.sleep(8 if L['tag'] in ('h1', 'w2') else 3)   # give originals a head start before their duplicates
open('tests/.last-run', 'w').write(run_id)
PY

echo "waiting 60 s for processing…"; sleep 60
RUN=$(cat tests/.last-run)
echo
echo "tag | channel | tier | score | status | replied | hubspot_contact_id"
sql "select coalesce(substring(email from '\+(\w+)\.'), phone), channel, coalesce(tier,'-'), coalesce(score::text,'-'), status,
            case when first_response_at is not null then round(extract(epoch from first_response_at-first_seen_at))||' s' else 'no' end,
            coalesce(hubspot_contact_id,'-')
     from leads.lead where email like '%.$RUN@%' or (phone like '+9190000002%' or phone like '+9190000003%') order by id;"
echo
echo "duplicates: d1 must not create a second lead for h1; d2 (same WhatsApp message id) must be ignored."
sql "select 'h1 leads: ' || count(*) from leads.lead where email like '%+h1.$RUN@%';
     select 'h1 notes (2 = appended): ' || count(*) from leads.lead_message m join leads.lead l on l.id=m.lead_id where l.email like '%+h1.$RUN@%' and m.direction='in';
     select 'w2 inbound messages (1 = dedup worked): ' || count(*) from leads.lead_message m join leads.lead l on l.id=m.lead_id where l.phone='+919000000202' and m.direction='in' and m.ts > now() - interval '5 minutes';
     select 'spam leads created: ' || count(*) from leads.lead where email = 'bot@spam.example';"
