# hermes-hub — minimal JupyterHub → per-user Hermes containers

```
browser ──▶ nginx :8080 ─┬─ /user/<name>/... ─▶ hermes-<name>:9120   (X-Forwarded-Prefix injected)
                         └─ everything else ─▶ hub:8000             (JupyterHub login + spawn UI)
```

Four files. No custom auth code:

- **Login screen** = JupyterHub **shared-password authenticator** (first-party, entry point `shared-password`, JupyterHub ≥ 5.3). One shared **user password** (`HERMES_DEMO_PASSWORD`, min 8) — anyone knowing it logs in as **any username**, first login creates the user (no Linux accounts, no user database to manage) — plus a separate **admin password** (`HERMES_ADMIN_PASSWORD`, min 32, must differ) restricted to names in `admin_users`. Honest caveat, straight from their docstring: plaintext at rest, users are *not* protected from each other — right-sized for a small low-stakes hub; OAuth/OIDC remains the upgrade path if that ever changes. **Rebranded**: `templates/` forks the stock JupyterHub 6.3.0 HTML → "Hermes" wordmark navbar, retitled pages, charcoal buttons (no Jupyter orange), inline-SVG favicon, HTTPS warning reworded. Template search path puts ours first; stock dir still serves spawn/error pages. Image tag pinned to 6.3.0 so the fork can't drift silently — if you bump it, re-diff. (Internal CSS class names like `.btn-jupyter` remain in markup but render charcoal.)
- **Spawn** = DockerSpawner launches `nousresearch/hermes-agent` per user,
  named `hermes-<username>` on network `hermes-net`.
- **Per-user sign-in inside Hermes** = bundled basic-auth plugin, credentials
  injected as env vars (`{username}` templating): username auto-matches the
  container user, password from `HERMES_DEMO_PASSWORD`.
- **Sub-path routing** works because Hermes natively honours
  `X-Forwarded-Prefix` (when `dashboard.trusted_proxies` lists nginx's subnet —
  seeded automatically into each user's fresh config.yaml).

## Run it (Linux server target)

```bash
cd ~/dev/hermes-hub
mkdir -p ~/hermes-homes
export HERMES_HOMES_DIR=$HOME/hermes-homes
export HUB_ORIGIN=http://<server-host-or-ip>:8080     # must match what browsers type
export HERMES_DEMO_PASSWORD='***'        # shared USER login (min 8 chars)
export HERMES_ADMIN_PASSWORD="$(openssl rand -base64 32)"   # admin (min 32 chars)
export HERMES_AUTH_SECRET="$(openssl rand -hex 32)"
docker compose up -d --build
```

Then: open `HUB_ORIGIN` → log in with **any username** + the user password (the
first login creates that user) → *Start My Server* → Hermes appears at
`/user/<you>/`. Admin view: log in as a name listed in `admin_users`
(default `admin` — edit in `jupyterhub_config.py`) with the admin password.
First boot pulls `nousresearch/hermes-agent` (large image); subsequent spawns
are fast. Each user's data persists under `$HERMES_HOMES_DIR/<username>`
(= the container's `/opt/data`).

## Runs anywhere Docker runs — including your Mac

Login has no PAM/`/etc/shadow` dependency, so a laptop shape-test behaves
identically to a Linux server.

## Voice transcription (whisper) — built to survive

The stock image already ships **ffmpeg** (pm-managed, build-time verified), but no ASR engine. And the Mac stack (mlx-whisper, large-v3-turbo) is Apple-Silicon/Metal-only — it cannot run in a Linux container. The container answer is **faster-whisper** (CTranslate2), baked in via `hub-image/`:

```bash
docker build -t hermes-agent-voice hub-image/
export HERMES_AGENT_IMAGE=hermes-agent-voice   # then (re)start the hub
```

Model weights deliberately do NOT go in the image: `HERMES_MODEL_DIR` (default `/var/lib/hermes-models`) is mounted into **every** user container at `/opt/hermes/models`, and `HF_HOME` points there — the first transcription downloads the model once (~1.5 GB for `medium`), every user reuses it. CPU server → default to `medium` (or `small`); `large-v3-turbo` only with a GPU or patience. One porting note: any local transcription skill's script paths may be Mac-specific (anaconda + mlx); a ~20-line faster-whisper variant belongs in the image when container voice notes get wired up.

## Voice transcription — a persistent endpoint OUTSIDE the containers (recommended)

Better than baking whisper into every user image: one **persistent ASR service** (`asr` in compose — speaches, OpenAI-compatible) that outlives any user container, keeps the model warm, and is reachable two ways:

```bash
# from inside any user container (Docker DNS):
curl http://asr:8000/v1/audio/transcriptions -F file=@note.m4a -F model=medium
# from anywhere that can reach the hub (nginx route):
curl $HUB_ORIGIN/asr/v1/audio/transcriptions -F file=@note.m4a -F model=medium
```

OpenAI SDKs work as-is (`base_url=http://asr:8000/v1` or `$HUB_ORIGIN/asr/v1`). Model: `WHISPER__MODEL` env (default `Systran/faster-whisper-medium`, int8 — right-sized for CPU; `large-v3` needs GPU). Weights land in the SAME shared cache dir (`HERMES_MODEL_DIR`) — downloaded once for the whole system. The `hub-image/` faster-whisper build above becomes optional: a per-container fallback for when the service is down, not the primary path. A local mlx-whisper on the operator's Mac stays as-is (fastest on Apple Silicon); optionally the endpoint can become the single ASR brain for every machine later.

## MS Teams — per-user, via the hub's own nginx

Hermes ships a core Teams platform plugin (Bot Framework adapter). Each user runs **their own bot registration** — one shared bot across containers would route messages chaotically — and the hub routes Microsoft's webhook to the right container:

```
Azure Bot endpoint:  https://<hub>/teams/<username>/api/messages
        └─ nginx strips /teams/<username> ─▶ hermes-<username>:3978/api/messages
```

Per user (in their container, self-serve):
1. Azure portal → App registration → client secret; enable the Teams/Bot channel.
2. Put in **their** `/opt/data/config.yaml` (config beats env in the adapter — verified in `plugins/platforms/teams/adapter.py`):
```yaml
gateway:
  platforms:
    teams:
      enabled: true
      extra:
        client_id: "<their app id>"
        client_secret: "***"
        tenant_id: "<their tenant>"
        # port: 3978            # adapter default
        # allowed_users: "you@yourfirm.com"   # strongly recommended
```
3. Restart the gateway (webapp UI) → DM the bot in Teams.

**Reality checks (bigger than any code):**
• Azure requires the messaging endpoint to be **HTTPS** — the TLS-front hardening item below stops being optional the day Teams turns on.
• The host must be **reachable from Microsoft's side**: corporate firewalls often block inbound → you'd need an outbound tunnel (cloudflared / Tailscale Funnel) or an IT-approved port. Check with IT before anything else — custom bots may also need tenant admin consent.
• `TEAMS_ALLOWED_USERS` (or `allowed_users` in extra) gates who can wake the bot; card actions are rejected without it.
• Meeting summaries are a separate optional plugin (`hermes plugins install teams-pipeline`, Graph-backed) — not part of this minimal setup.

## Microsoft 365 mail — read + DRAFT only (`scripts/m365_mail.py`)

The core `email` plugin (IMAP/SMTP) is a chat *channel*, and Exchange Online retired basic-auth IMAP/SMTP — so M365 mail is a small stdlib-only Graph tool, copied into **every user's PATH at spawn** as `m365-mail`. The design rule — the human sends; the agent reads and drafts — is enforced **at the token level**: the tool requests only `Mail.Read` + `Mail.ReadWrite`, never `Mail.Send`. The agent can read and draft; sending is impossible, not just discouraged.

One-time setup (hub-level; a public client has **no secret**):
1. Entra admin center → App registrations → New:
   - Supported account types: *Accounts in this organizational directory only*
   - **Allow public client flows: Yes** (device code requires it)
2. API permissions → Microsoft Graph → **Delegated**: `Mail.Read`, `Mail.ReadWrite` (do NOT add Mail.Send). Tenant policy may require admin consent.
3. `export M365_TENANT_ID=... M365_CLIENT_ID=...` before `docker compose up` — the hub injects both into every container.

Per user, once, inside their container:
```bash
m365-mail auth      # prints URL + code; approve in a browser; token caches
                    # in /opt/data (persisted, chmod 600), auto-refreshes
m365-mail status
m365-mail read --limit 5
m365-mail read --search "elevator" --drafts
m365-mail show <message-id>
m365-mail draft --to someone@example.com --subject "Dinner?" --body "7pm?"
```

Caveats:
• Refresh tokens expire/get revoked — `m365-mail status` says so; re-run `auth`.
• `--search` uses Graph `$search` (index-dependent; some properties lag).
• Device code = delegated per-user consent: each person authorizes their OWN mailbox. No shared/admin mailbox access, by design.

## Production hardening (before anyone else logs in)

1. **Passwords:** the demo injects ONE shared password. For real use, generate
   a per-user password in the pre-spawn hook (or swap the env var for a hash:
   `HERMES_DASHBOARD_BASIC_AUTH_PASSWORD_HASH`, format
   `scrypt$n$r$p$<salt>$<dk>`), and show it once at spawn.
2. **TLS:** put Cloudflare Tunnel / Caddy / certbot in front of nginx. Set
   `HUB_ORIGIN=https://hub.example.com` so sign-in callbacks and Host/Origin
   checks match. Never port-forward 9120 or 8080 raw to the internet.
3. **trusted_proxies CIDR:** keep `172.28.0.0/24` bounded — Hermes rejects
   `*`/`0.0.0.0/0` by design.
4. Containers are **webapp-only**: they don't carry your Signal identity (one
   Signal account can't back N containers). Channel creds would be per-user.

## Verified vs. live-untested

**Source-verified** (local Hermes checkout + dockerspawner 14 + JupyterHub 6.3.0 source): prefix handling (`hermes_cli/dashboard_auth/prefix.py`), trusted_proxies gate, basic-auth env keys (`plugins/dashboard_auth/basic`), DockerSpawner `{username}` templating of env/volumes, image CMD=[] ⇒ explicit `cmd=["gateway","run"]`, Teams adapter credential precedence (config `extra` > env; port 3978; bind-all default), `shared-password` entry point + validation, and the absence of any mail/Graph/M365 plugin in core or the official catalog (34 entries checked).

**Exercised for real:** `nginx -t` through nginx:alpine (all routes — and it caught a static-upstream bug) · `docker compose config` interpolation · all 4 user-facing JupyterHub pages Jinja-rendered with zero visible jupyter refs · `py_compile` on config + tool · `m365-mail status` + a **live AAD device-code probe** (Microsoft's real endpoint answered `AADSTS700038` for the dummy client, parsed cleanly — endpoint URL, request shape, and error handling proven; a real app registration is the only missing piece).

**Live-untested:** the full stack (`docker compose up` + first spawn), the Teams webhook round-trip, and a real M365 tenant sign-in. First real run is the acceptance test.

## License

Apache License 2.0 — see [LICENSE](LICENSE).
