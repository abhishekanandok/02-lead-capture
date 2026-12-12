#!/usr/bin/env bash
# Idempotent server setup for Project 02:
#  - copies Project 02 settings from ../.env into ~/n8n/.env and passes them to the n8n container
#  - mounts ~/n8n/forms (lead form) and ~/n8n/caddy.d (extra Caddy routes) into Caddy
#  - publishes site/index.html and infra/forms.caddy, recreates n8n + caddy
set -euo pipefail
cd "$(dirname "$0")/.."
SSH_TARGET="${SSH_TARGET:-ec2-user@54.163.193.44}"
SSH_KEY="${SSH_KEY:-$HOME/.ssh/anand-n8n.pem}"
VARS="COMPANY_NAME SENDER_NAME BOOKING_URL OUR_EMAILS OUR_EMAIL_DOMAIN LEADS_INBOX_ADDRESS LEADS_WA_PHONE_NUMBER_ID LEADS_WA_TEMPLATE LEADS_WA_TEMPLATE_LANG HUBSPOT_PORTAL_ID HUBSPOT_UI_DOMAIN HUBSPOT_OWNER_ID"
ENVLINES=""
for v in $VARS; do ENVLINES+="$(grep -E "^$v=" ../.env | head -1 || echo "$v=")"$'\n'; done
ssh -i "$SSH_KEY" -o LogLevel=ERROR "$SSH_TARGET" "mkdir -p ~/n8n/forms ~/n8n/caddy.d"
scp -q -i "$SSH_KEY" -o LogLevel=ERROR site/index.html "$SSH_TARGET:~/n8n/forms/index.html"
scp -q -i "$SSH_KEY" -o LogLevel=ERROR infra/forms.caddy "$SSH_TARGET:~/n8n/caddy.d/forms.caddy"
ssh -i "$SSH_KEY" -o LogLevel=ERROR "$SSH_TARGET" "VARS='$VARS' bash -s" <<REMOTE
set -euo pipefail
cd ~/n8n
cat > /tmp/p2env <<'ENVEOF'
$ENVLINES
ENVEOF
for v in \$VARS; do sed -i "/^\$v=/d" .env; done
grep -v '^\s*$' /tmp/p2env >> .env; rm -f /tmp/p2env
python3 - <<'PY'
import os
p = 'docker-compose.yml'; s = open(p).read()
vars_ = os.environ['VARS'].split()
missing = [v for v in vars_ if f'- {v}=' not in s]
if missing:
    add = ''.join(f'      - {v}=\${{{v}}}\n' for v in missing)
    s = s.replace('      - N8N_BLOCK_ENV_ACCESS_IN_NODE=false\n', '      - N8N_BLOCK_ENV_ACCESS_IN_NODE=false\n' + add, 1)
for vol in ('./forms:/srv/forms:ro', './caddy.d:/etc/caddy/conf.d:ro'):
    if vol not in s:
        s = s.replace('      - ./Caddyfile:/etc/caddy/Caddyfile:ro\n', '      - ./Caddyfile:/etc/caddy/Caddyfile:ro\n      - ' + vol + '\n', 1)
open(p, 'w').write(s)
PY
sudo docker compose config -q && echo "compose ok"
sudo docker compose up -d n8n caddy </dev/null 2>&1 | tail -2
until sudo docker compose logs --since 2m n8n </dev/null | grep -q 'Editor is now accessible'; do sleep 3; done
sudo docker compose exec -T caddy caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile </dev/null 2>&1 | tail -1
REMOTE
echo "server ready: https://n8n.abhishekanandok.com/forms/"
