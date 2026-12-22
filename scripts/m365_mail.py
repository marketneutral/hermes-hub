#!/usr/bin/env python3
"""m365-mail — Microsoft 365 mail read + DRAFT for Hermes agents. Stdlib only.

Design rule: the human sends; the agent reads and drafts. This tool can read mail
and create drafts. It deliberately never requests the Mail.Send scope, so
sending is impossible at the token level — not just forbidden by policy.

One-time setup (per hub, not per user — a public client has no secret):
  1. Entra admin center -> App registrations -> New registration
     - Supported account types: Accounts in this organizational directory only
     - Allow public client flows: YES (required for device code)
  2. API permissions -> Microsoft Graph -> Delegated: Mail.Read, Mail.ReadWrite
     (do NOT add Mail.Send). Tenant policy may require admin consent.
  3. Hub env: M365_TENANT_ID + M365_CLIENT_ID (spawner injects into containers).
Per user (once):  m365-mail auth   -> prints a code + URL; approve in browser.
Token caches to $HERMES_HOME/m365-token.json (mode 600) and auto-refreshes.

Commands:
  auth                 device-code sign-in (opens nothing; prints URL + code)
  status               token expiry / configured?
  read [--limit N] [--search S] [--folder F] [--drafts]
                       list newest messages (or drafts with --drafts)
  show <id>            full message body (base64-decoded)
  draft --to A[@b] [--cc C] --subject S (--body B | --body-file F)
                       create a DRAFT (POST /me/messages). Never sends.
"""
import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

TENANT = os.environ.get("M365_TENANT_ID", "")
CLIENT = os.environ.get("M365_CLIENT_ID", "")
HOME = os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
TOKEN_PATH = os.path.join(HOME, "m365-token.json")
AUTH_BASE = f"https://login.microsoftonline.com/{TENANT}/oauth2/v2.0"
GRAPH = "https://graph.microsoft.com/v1.0"
SCOPES = ("https://graph.microsoft.com/Mail.Read "
          "https://graph.microsoft.com/Mail.ReadWrite offline_access")


def die(msg: str, code: int = 1):
    print(f"m365-mail: {msg}", file=sys.stderr)
    sys.exit(code)


def _post(url: str, data: dict) -> dict:
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")
        try:
            detail = json.loads(detail).get("error_description", detail)
        except Exception:
            pass
        die(f"token endpoint {e.code}: {detail}")


def cmd_auth(_args):
    if not TENANT or not CLIENT:
        die("M365_TENANT_ID / M365_CLIENT_ID not set (hub-level env).")
    dc = _post(f"{AUTH_BASE}/devicecode",
               {"client_id": CLIENT, "scope": SCOPES})
    print(f"\n1. Open:  {dc['verification_uri']}\n2. Enter code:  {dc['user_code']}\n"
          f"(expires in {dc.get('expires_in', 900)}s — poll starting…)\n", flush=True)
    interval = int(dc.get("interval", 5))
    deadline = time.time() + int(dc.get("expires_in", 900))
    while time.time() < deadline:
        time.sleep(interval)
        tok = _post(f"{AUTH_BASE}/token",
                    {"grant_type": "device_code",
                     "client_id": CLIENT,
                     "device_code": dc["device_code"]})
        if tok.get("error"):
            if tok["error"] in ("authorization_pending", "authorization_declined"):
                if tok["error"] == "authorization_declined":
                    die("authorization declined in browser.")
                continue
            die(f"{tok['error']}: {tok.get('error_description', '')}")
        _save_token(tok)
        print(f"Authenticated. Token cached at {TOKEN_PATH}")
        return
    die("device code expired — run `m365-mail auth` again.")


def _save_token(tok: dict):
    tok["_saved_at"] = int(time.time())
    tok["_expires_at"] = int(time.time()) + int(tok.get("expires_in", 3600))
    os.makedirs(os.path.dirname(TOKEN_PATH), exist_ok=True)
    fd = os.open(TOKEN_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(tok, fh)


def _load_token() -> dict:
    try:
        with open(TOKEN_PATH) as fh:
            return json.load(fh)
    except OSError:
        die("not authenticated — run `m365-mail auth` first.")
        return {}


def _refresh(tok: dict) -> dict:
    if not TENANT or not CLIENT or not tok.get("refresh_token"):
        die("cannot refresh (missing config or refresh_token) — run `m365-mail auth`.")
    new = _post(f"{AUTH_BASE}/token",
                {"client_id": CLIENT, "grant_type": "refresh_token",
                 "refresh_token": tok["refresh_token"], "scope": SCOPES})
    if new.get("refresh_token") is None:  # AAD may omit; keep old
        new["refresh_token"] = tok["refresh_token"]
    _save_token(new)
    return new


def _get(path: str, params: dict | None = None) -> dict:
    tok = _load_token()
    if tok.get("_expires_at", 0) < time.time() + 60:
        tok = _refresh(tok)
    url = f"{GRAPH}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok['access_token']}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        if e.code == 401:
            _save_token(_refresh(tok))
            return _get(path, params)
        detail = e.read().decode(errors="replace")
        die(f"Graph {e.code} on {path}: {detail[:300]}")
        return {}


def _fmt_msg(m: dict) -> str:
    frm = (m.get("from") or {}).get("emailAddress", {})
    who = f"{frm.get('name', '?')} <{frm.get('address', '?')}>"
    subj = m.get("subject") or "(no subject)"
    preview = (m.get("bodyPreview") or "").replace("\n", " ")[:120]
    flag = " [DRAFT]" if m.get("isDraft") else ""
    return f"{m.get('receivedDateTime', '?')}  {who}\n    {subj}{flag}\n    {preview}\n    id: {m.get('id')}"


def cmd_status(_args):
    if not TENANT or not CLIENT:
        print("config: MISSING (M365_TENANT_ID / M365_CLIENT_ID)")
    else:
        print(f"config: ok (tenant {TENANT[:8]}…, client {CLIENT[:8]}…)")
    try:
        with open(TOKEN_PATH) as fh:
            tok = json.load(fh)
        exp = tok.get("_expires_at", 0)
        state = "valid" if exp > time.time() else "access expired (refresh_token retained)"
        print(f"token: {state}; refresh_token: {'yes' if tok.get('refresh_token') else 'NO'}")
    except OSError:
        print("token: none — run `m365-mail auth`")


def cmd_read(args):
    if args.drafts:
        data = _get("/me/mailFolders/drafts/messages",
                    {"$top": args.limit, "$orderby": "lastModifiedDateTime desc",
                     "$select": "id,subject,from,receivedDateTime,lastModifiedDateTime,bodyPreview,isDraft"})
    else:
        params = {"$top": args.limit, "$orderby": "receivedDateTime desc",
                  "$select": "id,subject,from,receivedDateTime,bodyPreview,isDraft"}
        if args.search:
            params["$search"] = f'"{args.search}"'
        if args.folder:
            data = _get(f"/me/mailFolders('{args.folder}')/messages", params)
        else:
            data = _get("/me/messages", params)
    msgs = data.get("value", [])
    print(f"({len(msgs)} message(s))")
    for m in msgs:
        print(_fmt_msg(m))


def cmd_show(args):
    m = _get(f"/me/messages/{args.id}", {"$select": "subject,from,toRecipients,body,receivedDateTime"})
    body = (m.get("body") or {}).get("content", "")
    if (m.get("body") or {}).get("contentType") == "html":
        import re
        body = re.sub(r"<[^>]+>", " ", body)
    print(f"From: {(m.get('from') or {}).get('emailAddress', {})}")
    print(f"To: {[r['emailAddress']['address'] for r in m.get('toRecipients', [])]}")
    print(f"Subject: {m.get('subject')}\nDate: {m.get('receivedDateTime')}\n")
    print(body)


def cmd_draft(args):
    if not args.to:
        die("--to is required (comma-separated ok).")
    if bool(args.body) == bool(args.body_file):
        die("give exactly one of --body / --body-file.")
    content = args.body if args.body else open(args.body_file).read()
    msg = {
        "subject": args.subject or "(no subject)",
        "body": {"contentType": "Text", "content": content},
        "toRecipients": [{"emailAddress": {"address": a.strip()}}
                         for a in args.to.split(",") if a.strip()],
    }
    if args.cc:
        msg["ccRecipients"] = [{"emailAddress": {"address": a.strip()}}
                               for a in args.cc.split(",") if a.strip()]
    data = _post_graph_json("/me/messages", msg)  # POST /me/messages == CREATE DRAFT
    print(f"Draft created: id {data.get('id')}")
    print("It sits in the Drafts folder. Sending remains the human's job — "
          "this tool has no Mail.Send scope by design.")


def _post_graph_json(path: str, payload: dict) -> dict:
    tok = _load_token()
    if tok.get("_expires_at", 0) < time.time() + 60:
        tok = _refresh(tok)
    req = urllib.request.Request(
        f"{GRAPH}{path}", data=json.dumps(payload).encode(), method="POST",
        headers={"Authorization": f"Bearer {tok['access_token']}",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        if e.code == 401:
            _save_token(_refresh(tok))
            return _post_graph_json(path, payload)
        die(f"Graph {e.code} on {path}: {e.read().decode(errors='replace')[:300]}")
        return {}


def main():
    p = argparse.ArgumentParser(prog="m365-mail", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("auth").set_defaults(fn=cmd_auth)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    r = sub.add_parser("read")
    r.add_argument("--limit", type=int, default=10)
    r.add_argument("--search")
    r.add_argument("--folder")
    r.add_argument("--drafts", action="store_true")
    r.set_defaults(fn=cmd_read)
    s = sub.add_parser("show")
    s.add_argument("id")
    s.set_defaults(fn=cmd_show)
    d = sub.add_parser("draft")
    d.add_argument("--to", required=True)
    d.add_argument("--cc")
    d.add_argument("--subject")
    d.add_argument("--body")
    d.add_argument("--body-file")
    d.set_defaults(fn=cmd_draft)
    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
