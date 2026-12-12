#!/usr/bin/env bash
# Creates the custom HubSpot contact properties used by the lead system. Idempotent: safe to run again.
#   bash scripts/hubspot-setup.sh
# Needs HUBSPOT_TOKEN in ../.env (private-app token with crm.schemas.contacts.write + contacts read/write).
set -euo pipefail
cd "$(dirname "$0")/.."
TOKEN=$(grep -E '^HUBSPOT_TOKEN=' ../.env | cut -d= -f2- | tr -d '\r ')
[[ -n "$TOKEN" ]] || { echo "HUBSPOT_TOKEN missing in ../.env"; exit 1; }
API="https://api.hubapi.com/crm/v3/properties/contacts"
PY=python3; command -v python3 >/dev/null && python3 -c "" 2>/dev/null || PY=python

opts() { # "a,b,c" -> JSON options array
  $PY -c 'import json,sys; print(json.dumps([{"label":o.replace("_"," ").title(),"value":o,"displayOrder":i} for i,o in enumerate(sys.argv[1].split(","))]))' "$1"; }

ensure() { # name label type fieldType [options]
  local name=$1 label=$2 type=$3 field=$4 options=${5:-}
  local code; code=$(curl -s -o /dev/null -w "%{http_code}" "$API/$name" -H "Authorization: Bearer $TOKEN")
  local body
  body=$($PY -c 'import json,sys
n,l,t,f,o=sys.argv[1:6]
d={"name":n,"label":l,"type":t,"fieldType":f,"groupName":"contactinformation","description":"Set by the n8n AI lead system"}
if o: d["options"]=json.loads(o)
print(json.dumps(d))' "$name" "$label" "$type" "$field" "${options:+$(opts "$options")}")
  if [[ "$code" == "200" ]]; then
    if [[ -n "$options" ]]; then   # keep enumeration options in sync
      curl -s -o /dev/null -X PATCH "$API/$name" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
        -d "$($PY -c 'import json,sys; d=json.loads(sys.argv[1]); print(json.dumps({"options":d["options"]}))' "$body")"
    fi
    echo "exists   $name"
  else
    local r; r=$(curl -s -w "\n%{http_code}" -X POST "$API" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d "$body")
    [[ "$(tail -1 <<<"$r")" == "201" ]] && echo "created  $name" || { echo "FAILED   $name: $(head -1 <<<"$r")"; exit 1; }
  fi
}

ensure ai_lead_score          "AI lead score"           number      number
ensure ai_lead_tier           "AI lead tier"            enumeration select   "hot,warm,cold"
ensure ai_score_reasons       "AI score reasons"        string      textarea
ensure ai_summary             "AI summary"              string      textarea
ensure lead_channel           "Lead channel"            enumeration select   "web_form,email,whatsapp"
ensure first_response_seconds "First response (seconds)" number     number
ensure followup_stage         "Follow-up stage"         enumeration select   "none,day1,day3,done"

echo "hs_lead_status options: $(curl -s "$API/hs_lead_status" -H "Authorization: Bearer $TOKEN" | $PY -c 'import json,sys; print(",".join(o["value"] for o in json.load(sys.stdin).get("options",[])))')"
echo "deal pipeline 'default' first stage: $(curl -s https://api.hubapi.com/crm/v3/pipelines/deals/default -H "Authorization: Bearer $TOKEN" | $PY -c 'import json,sys; print(json.load(sys.stdin)["stages"][0]["id"])')"
