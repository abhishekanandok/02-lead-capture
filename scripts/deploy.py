#!/usr/bin/env python3
"""Deploys workflows/*.json to n8n through its public API (upsert by name, then activate).

  python scripts/deploy.py              # build + deploy + activate
  python scripts/deploy.py --no-activate

Reads ../.env (or ENV_FILE): N8N_HOST, N8N_API_KEY, LEADS_GMAIL_LABEL_ID.
Credentials must already exist in n8n (they are shared with Project 01, see docs/setup.md).
WF-03 (WhatsApp intake) is skipped until the credential "WhatsApp OAuth (leads)" exists.
"""
import json
import os
import pathlib
import re
import sys
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import build_workflows as B  # noqa: E402

DEPLOY_ORDER = ["errors", "hubspot", "core", "reply", "followup", "form", "email", "wa", "test", "report"]
ACTIVATE = {"form", "email", "wa", "test", "followup", "report"}


def load_env():
    env = {}
    for line in pathlib.Path(os.environ.get("ENV_FILE", ROOT.parent / ".env")).read_text(encoding="utf8").splitlines():
        m = re.match(r"\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*$", line)
        if m and not line.lstrip().startswith("#"):
            env[m.group(1)] = m.group(2).strip("\"'")
    return env


class N8n:
    def __init__(self, host, key):
        self.base, self.key = f"https://{host}/api/v1", key

    def req(self, method, path, body=None):
        r = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                   method=method, headers={"X-N8N-API-KEY": self.key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=60) as resp:
                t = resp.read().decode()
                return json.loads(t) if t else {}
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{method} {path} -> {e.code}: {e.read().decode()[:600]}") from None

    def list_all(self, path):
        items, cursor = [], None
        while True:
            page = self.req("GET", f"{path}?limit=100" + (f"&cursor={cursor}" if cursor else ""))
            items += page.get("data", [])
            cursor = page.get("nextCursor")
            if not cursor:
                return items


def main():
    activate = "--no-activate" not in sys.argv
    env = load_env()
    api = N8n(env["N8N_HOST"], env["N8N_API_KEY"])
    print("Building workflow JSON…")
    B.main()

    creds = {c["name"]: c["id"] for c in api.list_all("/credentials")}
    wf_ids = {w["name"]: w["id"] for w in api.list_all("/workflows")}

    def resolve(obj):
        txt = json.dumps(obj, ensure_ascii=False)

        def c(m):
            if m.group(1) not in creds:
                raise SystemExit(f"Credential '{m.group(1)}' not found in n8n (see docs/setup.md).")
            return creds[m.group(1)]

        def w(m):
            if m.group(1) not in wf_ids:
                raise SystemExit(f"Workflow '{m.group(1)}' referenced before it was deployed")
            return wf_ids[m.group(1)]

        def e(m):
            if not env.get(m.group(1)):
                raise SystemExit(f"{m.group(1)} missing in .env")
            return env[m.group(1)]

        txt = re.sub(r"__CRED:(.+?)__", c, txt)
        txt = re.sub(r"__WF:(.+?)__", w, txt)
        txt = re.sub(r"__ENV:([A-Z0-9_]+)__", e, txt)
        return json.loads(txt)

    deployed = []
    print("Workflows…")
    for key in DEPLOY_ORDER:
        need = B.OPTIONAL_WORKFLOWS.get(key)
        if need and need not in creds:
            print(f"  skipped  {B.WF[key]}  (create credential '{need}' first)")
            continue
        body = resolve(json.loads((B.OUT / B.FILES[key]).read_text(encoding="utf8")))
        body = {k: body[k] for k in ("name", "nodes", "connections", "settings")}
        if body["name"] in wf_ids:
            api.req("PUT", f"/workflows/{wf_ids[body['name']]}", body)
            print(f"  updated  {body['name']}")
        else:
            wf_ids[body["name"]] = api.req("POST", "/workflows", body)["id"]
            print(f"  created  {body['name']}  ({wf_ids[body['name']]})")
        deployed.append(key)

    if activate:
        print("Activating…")
        for key in deployed:
            try:
                api.req("POST", f"/workflows/{wf_ids[B.WF[key]]}/activate")
                print(f"  active   {B.WF[key]}")
            except RuntimeError as e:
                if key in ACTIVATE:
                    raise
                print(f"  (sub-workflow, not activated: {B.WF[key]}: {str(e)[:120]})")

    (B.OUT / ".deployed-ids.json").write_text(
        json.dumps({k: wf_ids[B.WF[k]] for k in deployed}, indent=2) + "\n", encoding="utf8")
    print("Done.")


if __name__ == "__main__":
    main()
