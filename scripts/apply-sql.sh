#!/usr/bin/env bash
# Applies sql/*.sql (in order) to the `app` database on the n8n box. All files are idempotent.
#   bash scripts/apply-sql.sh
set -euo pipefail
cd "$(dirname "$0")/.."
SSH_TARGET="${SSH_TARGET:-ec2-user@54.163.193.44}"
SSH_KEY="${SSH_KEY:-$HOME/.ssh/anand-n8n.pem}"
for f in sql/0*.sql; do
  echo "applying $f"
  ssh -i "$SSH_KEY" -o LogLevel=ERROR "$SSH_TARGET" \
    'cd ~/n8n && sudo docker compose exec -T postgres psql -q -v ON_ERROR_STOP=1 -U n8n -d app' < "$f"
done
echo "done"
