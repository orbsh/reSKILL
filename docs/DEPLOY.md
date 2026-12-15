# Deploying reSKILL

One process, one port, one working directory. There is no broker, no sidecar and no migration step: the SQLite files are created on first use.

## What the process serves

Measured on a real server (`app.make_server(0, host="127.0.0.1")`):

| path | answer |
| --- | --- |
| `GET /` | `200 text/html` — the page |
| `GET /static/reflux.js` | `200 text/javascript` — reflux's assets under `www/static/`, including the fluxen runtime and the `g2chart` addon module |
| `GET /ws` | WebSocket upgrade — the frame channel |
| `GET /internal/views` | `405` (a GET is not a write); `403` from a peer not on the allow list |
| `GET /nope` | `200 text/html` — unknown paths fall back to the page, so client-side routing owns them |

## Running it

```
uv run python -m reskill --host 127.0.0.1 --port 8000
```

`--host` defaults to `127.0.0.1` and `--port` to `8000`. Keep the host at loopback unless you have a reason otherwise: it is the guarantee the allow list only repeats.

**The working directory is the state.** Run from a dedicated directory, because everything reSKILL writes lands beside it:

- `.reskill/channels.sqlite3` — channels and messages (including each message's `views` rows)
- `.reskill/rbac.sqlite3` — the permission table the RBAC backend keeps
- `.reskill/skills_tree.sqlite3` — the skill catalog index
- `.reskill-settings.json` — the settings page's uplink

Backing up that directory backs up the app; moving it to another machine moves the app.

**Skills** come from `skills.path`, default `["."]` — a subdirectory of a root that holds `skill.py` or `SKILL.md` is a skill, anything else is ignored. For a deployment, set it explicitly:

```kdl
skills {
    path "/srv/reskill/skills"
}
```

**Configuration** is `config.kdl` / `config.toml` / `config.yaml` in the working directory (override the name with `SKILLFORGE_CONFIG`), or environment variables with the `SKILLFORGE__` prefix and `__` for nesting (e.g. `SKILLFORGE__SKILLS__PATH`). Environment wins over the file.

## systemd

```ini
[Unit]
Description=reSKILL
After=network.target

[Service]
User=reskill
WorkingDirectory=/srv/reskill
ExecStart=/srv/reskill/.venv/bin/python -m reskill --host 127.0.0.1 --port 8000
Environment=RESKILL_INGRESS_ALLOW=127.0.0.1/32,::1/128
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

## Reverse proxy

Two rules carry the security of this layout; everything else is plumbing.

1. **The app listens on loopback only.** That, not the allow list, is what keeps `/internal/*` off the network.
2. **The proxy refuses `/internal/`.** The allow list reads `Request.peer` — the socket's address — so a same-host proxy looks exactly like the loopback and would be admitted. Forwarding `/internal/` by accident is the failure this rule prevents.

```nginx
server {
    listen 443 ssl;
    server_name reskill.example.com;

    # Never forwarded: a same-host proxy would otherwise be "the loopback" to the allow list.
    location /internal/ { return 404; }

    location /ws {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_read_timeout 3600s;   # the socket is long-lived; the server's own heartbeat is 10s
    }

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

`X-Forwarded-*` are for logs only: nothing in reSKILL trusts a forwarded header for access, so a forged one cannot buy a write. There is no sub-path deployment — the page, `/static/` and `/ws` are all root-absolute; use a subdomain.

If a skill subprocess runs on *another* machine and must write nodes, widen the list for exactly that network — never to `0.0.0.0/0`:

```
RESKILL_INGRESS_ALLOW=127.0.0.1/32,::1/128,10.12.0.0/24
```

## Health check

`GET /` → `200 text/html` is the cheap check, or a WebSocket handshake on `/ws`. Do not point it at `/internal/views`: a GET there is `405` by design, and a wrong peer or body is `403`/`400`, so a monitor would read a healthy server as broken.

## Backup, restore, rollback

- **Backup**: stop the service, copy the working directory. The SQLite files are the whole of it.
- **Restore**: put the directory back, start the service.
- **Rollback** is the same operation in the other direction: stop, switch the code/venv to the previous build, start. Schema changes in this project add columns with defaults (for example `channel_messages.views`); a build that predates a column reads the table by explicit column names and ignores it, so an older build runs against the same database. Memory data is not in this directory — rolling reSKILL back does not touch it.

## Memory (optional)

The `memory_pg` extension (`src/reskill/extensions/memory_pg/`) claims `memory.open`, `memory.task.gate`, and `llm.tools`. Enable it in `[extensions] enabled = [..., "memory_pg"]`, set `[memory] enabled = true`, and configure `[postgres]` (or override with `[extension.memory_pg]`, including `dsn`). Install the driver with `uv sync --extra memory-pg`. Tables such as `session_messages` and `session_checkpoints` belong to the memory database.

## Migrating SkillForge history

```bash
uv run reskill-migrate --dsn postgresql:///skillforge --sqlite .reskill/channels.sqlite3 --dry-run
uv run reskill-migrate --dsn postgresql:///skillforge --sqlite .reskill/channels.sqlite3
```

`--dry-run` reads and counts without writing; `--channel-dsn` targets a PostgreSQL channel store; `--json` prints the machine-readable report. A failed block is listed with message, index, kind, and reason while the message text is kept; invariance checks compare copied sessions and source memory-table counts.

## Authentication

`build_app()` has `auth=True` by default: the login surface and token table belong to reflux, and the reSKILL auth extension supplies the verifier (`core/config.py`, `AuthConfig` — token endpoint, extractor, response path). `auth=False` exists for tests and for a trusted single-user machine; a deployment that is reachable from outside should not use it.
