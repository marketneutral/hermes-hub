"""Minimal JupyterHub -> per-user Hermes containers.

Data plane (nginx.conf):
  /user/<name>/...  -> hermes-<name>:9120  (injects X-Forwarded-Prefix: /user/<name>)
  everything else   -> hub:8000            (JupyterHub login + spawn UI)

Control plane (this file):
  DockerSpawner launches one `nousresearch/hermes-agent` container per user,
  named hermes-<username>, on the shared `hermes-net` network, with a
  per-user persisted HERMES_HOME at <HOMES_DIR>/<username> -> /opt/data.
"""
import os
import shutil

# Everything tunable comes from the environment (set in docker-compose.yml).
HUB_ORIGIN = os.environ.get("HUB_ORIGIN", "http://localhost:8080")  # URL the BROWSER uses
NET_CIDR = os.environ.get("HERMES_NET_CIDR", "172.28.0.0/24")       # hermes-net subnet; must match compose
HOMES_DIR = os.environ.get("HERMES_HOMES_DIR", "/var/lib/hermes-homes")
AGENT_IMAGE = os.environ.get("HERMES_AGENT_IMAGE", "nousresearch/hermes-agent")
MODEL_DIR = os.environ.get("HERMES_MODEL_DIR", "/var/lib/hermes-models")
DEMO_PW = os.environ.get("HERMES_DEMO_PASSWORD", "change-me-hermes-demo")
ADMIN_PW = os.environ.get("HERMES_ADMIN_PASSWORD", "change-me-admin-password-0123456789abcdef")
AUTH_SECRET = os.environ.get("HERMES_AUTH_SECRET", "change-me-stable-secret")
# Optional: Microsoft 365 mail tooling (m365-mail). Public-client app id +
# tenant id are NOT secrets; per-user device-code auth caches into their volume.
M365_TENANT_ID = os.environ.get("M365_TENANT_ID", "")
M365_CLIENT_ID = os.environ.get("M365_CLIENT_ID", "")
SCRIPTS_DIR = "/etc/jupyterhub/scripts"  # ./scripts mounted read-only by compose

# --- Login screen: simple password auth --------------------------------------
# First-party SharedPasswordAuthenticator (JupyterHub >= 5.3, entry point
# "shared-password").
#   - user_password:  anyone knowing it logs in as ANY username (first login
#                     creates the user; no Linux accounts, no user database)
#   - admin_password: 32+ chars, must differ; only usernames in admin_users
# Honest caveat (their own docstring): plaintext passwords, users are NOT
# protected from each other — fine for a small low-stakes hub; revisit
# OAuth/OIDC if that ever changes.
c.JupyterHub.authenticator_class = "shared-password"
c.Authenticator.user_password = DEMO_PW        # HERMES_DEMO_PASSWORD (min 8 chars)
c.Authenticator.admin_password = ADMIN_PW      # HERMES_ADMIN_PASSWORD (min 32 chars)
c.Authenticator.admin_users = {"admin"}        # EDIT: your hub admin name(s)
c.Authenticator.allow_all = True               # any username + user_password = in

# --- Branding: no Jupyter scent ----------------------------------------------
# Our rebranded page.html / login.html / home.html live in ./templates (mounted
# at /etc/jupyterhub/templates). FIRST in the search path = ours win; the stock
# dir supplies everything else (spawn.html, error pages, ...). Templates were
# forked from JupyterHub 6.3.0 -> image tag pinned in hub/Dockerfile.
c.JupyterHub.template_paths = [
    "/etc/jupyterhub/templates",
    "/usr/local/share/jupyterhub/templates",
]

# --- One Hermes container per user -------------------------------------------
c.JupyterHub.spawner_class = "dockerspawner.DockerSpawner"
c.DockerSpawner.image = AGENT_IMAGE  # set HERMES_AGENT_IMAGE=hermes-agent-voice for the whisper build
c.DockerSpawner.cmd = ["gateway", "run"]  # image ENTRYPOINT dispatches these args
c.DockerSpawner.port = 9120               # webapp port inside the container
c.DockerSpawner.container_name_template = "hermes-{username}"  # nginx resolves this via Docker DNS
c.DockerSpawner.network_name = "hermes-net"  # shared with hub + nginx (compose)
c.DockerSpawner.volumes = {
    HOMES_DIR + "/{username}": "/opt/data",  # per-user HERMES_HOME, persisted
    MODEL_DIR: "/opt/hermes/models",         # SHARED model cache (whisper etc.):
}                                            # first user populates, everyone reuses
c.DockerSpawner.environment = {  # DockerSpawner renders {username} in these values
    "HERMES_DASHBOARD_BASIC_AUTH_USERNAME": "{username}",
    "HERMES_DASHBOARD_BASIC_AUTH_PASSWORD": "***",  # TODO prod: per-user creds, shown once at spawn
    "HERMES_DASHBOARD_BASIC_AUTH_SECRET": AUTH_SECRET,  # stable => logins survive container restarts
    "HF_HOME": "/opt/hermes/models",  # ASR models land in the shared cache, not the container
    "M365_TENANT_ID": M365_TENANT_ID,  # empty until configured; m365-mail says so politely
    "M365_CLIENT_ID": M365_CLIENT_ID,
}


# --- Seed each user's config.yaml before first boot ---------------------------
async def seed_webapp(spawner):
    """Write the webapp block a fresh HERMES_HOME needs (gateway reads it at boot).

    - host 0.0.0.0 is REQUIRED inside a container.
    - public_url tells Hermes the address the browser uses (sign-in callback base
      + allowed Host/Origin), including the /user/<name> path.
    - trusted_proxies is what makes Hermes honour X-Forwarded-Prefix at all.
    """
    name = spawner.user.name
    home = f"{HOMES_DIR}/{name}"
    os.makedirs(home, exist_ok=True)

    # 1) Install shared tools into the user's PATH (persisted in their volume;
    #    /opt/data/.local/bin is on PATH inside the container image).
    #    m365_mail.py -> m365-mail (runnable via its #!/usr/bin/env python3 shebang).
    bindir = os.path.join(home, ".local", "bin")
    os.makedirs(bindir, exist_ok=True)
    if os.path.isdir(SCRIPTS_DIR):
        for fn in sorted(os.listdir(SCRIPTS_DIR)):
            if fn.endswith(".py"):
                dst = os.path.join(bindir, fn[:-3].replace("_", "-"))
                shutil.copy2(os.path.join(SCRIPTS_DIR, fn), dst)
                os.chmod(dst, 0o755)

    # 2) Seed config.yaml for a fresh HERMES_HOME (gateway reads it at boot).
    path = f"{home}/config.yaml"
    try:
        existing = open(path).read()
    except OSError:
        existing = ""
    if "webapp:" in existing:
        return  # user already configured it; respect their file
    seed = "\n# --- seeded by jupyterhub_config.py (don't duplicate these keys) ---\n"
    seed += "webapp:\n"
    seed += "  enabled: true\n"
    seed += "  host: 0.0.0.0\n"
    seed += "  port: 9120\n"
    seed += f"  public_url: {HUB_ORIGIN}/user/{name}\n"
    if "dashboard:" not in existing:
        # Only safe to append when the user has no dashboard block of their own;
        # otherwise add `dashboard.trusted_proxies: [<NET_CIDR>]` manually.
        seed += "dashboard:\n"
        seed += "  trusted_proxies:\n"
        seed += f"    - {NET_CIDR}\n"
    with open(path, "a") as fh:
        fh.write(seed)


c.Spawner.pre_spawn_hook = seed_webapp
