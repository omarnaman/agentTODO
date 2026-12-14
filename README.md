# Agent Todo

Shared todo lists that AI agents and people maintain together while working toward a goal.
It is served on your local network with no credentials. Each list is referenced by three
random words (`amber-falcon-river`) that are easy to say, type and paste into a prompt.

Each list is a table like a spreadsheet: **Task · Status · Owner · Area · Notes**. Status
is one of To do, In progress, Blocked or Done. Each task has a stable number (`#7`) that
agents use to refer to it.

| Part | What it is | Where |
|---|---|---|
| **Service** | REST API, markdown and CSV views, and a spreadsheet-style web UI, backed by PostgreSQL | `server/` |
| **MCP server** | Tools for agents (`todo_get_list`, `todo_update_task`, …), over Streamable HTTP or stdio | `mcp-server/` |
| **Claude Code plugin** | The MCP connection, two skills, and a mod that shows the list in a panel beside the chat | `plugin/` |
| **Obsidian plugin** | Keeps lists synced as notes, in both directions | `obsidian-plugin/` |

```
 agents ──MCP──▶ mcp :8081 ──HTTP──▶ app :8080 ──▶ PostgreSQL
 curl / scripts ───────────────────▶ app :8080        │
 people (browser) ◀───── events ───▶ app :8080  ◀── LISTEN/NOTIFY
 Claude Code panel ◀──── events ─── app :8080
 Obsidian notes ◀─────── events ───▶ app :8080
```

Clients don't poll: they subscribe to a list's event stream, and every change is pushed to
them as a small delta that they apply in place.

## Quick start (Docker)

The service needs PostgreSQL (tested with 17). Most deployments point it at a PostgreSQL they
already run; a bundled one is available if you have none.

```bash
cp .env.example .env            # set DATABASE_URL; optionally AGENT_TODO_PUBLIC_BASE_URL
docker compose up -d --build
docker compose run --rm app agent-todo init-db --with-sample   # optional: prints a demo list id
```

* Web UI: `http://<host>:8080`
* Agent guide: `http://<host>:8080/llms.txt`
* API reference: `http://<host>:8080/docs`
* MCP endpoint: `http://<host>:8081/mcp`

The schema is created on first start (`AGENT_TODO_AUTO_MIGRATE=true`). Running
`agent-todo init-db` does the same explicitly, and also creates the database if it is
missing and the role may create databases. It is safe to run again.

### Connecting to your PostgreSQL

Set `DATABASE_URL` in `.env`:

| PostgreSQL runs | `DATABASE_URL` |
|---|---|
| on another machine | `postgresql://todo:secret@db.lan:5432/agent_todo` |
| on the Docker host itself | `postgresql://todo:secret@host.docker.internal:5432/agent_todo` |

Prepare a role and database once (or give the role `CREATEDB` and let `init-db` create it):

```sql
CREATE ROLE todo LOGIN PASSWORD 'secret';
CREATE DATABASE agent_todo OWNER todo;
```

* The role needs to own the database, or at least create tables in its `public` schema; it
  needs no other privileges.
* For a PostgreSQL on the Docker host, it must listen on an address containers can reach
  (`listen_addresses`), and `pg_hba.conf` must allow the Docker network.
* Use a direct connection or a session-pooling proxy. Transaction-pooling PgBouncer breaks
  live updates, which hold a `LISTEN` connection.
* To keep the password out of `.env`, mount it as a Docker secret and set
  `DATABASE_URL_FILE` instead.

The service runs without Compose too:

```bash
docker build -t agent-todo server/
docker run --rm -e DATABASE_URL=postgresql://... agent-todo agent-todo init-db
docker run -d -p 8080:8080 -e DATABASE_URL=postgresql://... agent-todo
```

### Behind Coolify or another reverse proxy

`docker-compose.yml` publishes ports 8080 and 8081 on the host, which clashes with a proxy
that already holds them (Coolify's Traefik uses 8080). Use `docker-compose.coolify.yml`
instead: it publishes nothing, and the proxy reaches the containers over Docker's network.
In Coolify:

1. Create a Docker Compose resource from this repository and set **Docker Compose Location**
   to `/docker-compose.coolify.yml`.
2. Give `app` a domain with its container port, e.g. `https://todo.lan:8080`, and `mcp` one,
   e.g. `https://mcp.todo.lan:8081`. The `:port` tells Coolify where to route; nothing is
   published.
3. Set `DATABASE_URL`. For a PostgreSQL on the same machine use `host.docker.internal`; for a
   Coolify-managed database use the internal URL it shows.

Live updates pass through Traefik as they are; a proxy that buffers responses (some nginx
setups) must not buffer `text/event-stream` (the service sends `X-Accel-Buffering: no`).

### Bundled PostgreSQL (optional)

If you have no PostgreSQL, the Compose file can run one beside the services. It is not
published on the network, and its data lives in the `pgdata` volume. In `.env`:

```
COMPOSE_PROFILES=db
POSTGRES_PASSWORD=change-me
DATABASE_URL=postgresql://todo:change-me@db:5432/agent_todo
```

## Using lists

**People** open `http://<host>:8080`, create a list or open one by id, and edit cells in
place. Changes from anyone else appear as they happen (the header shows **● live**), and the
page warns when someone else changed a task you were editing. Enter your name in the header so the activity log shows who did what.

**Agents with a shell** need one line in their prompt:

> Track your work in the todo list `amber-falcon-river` at http://todo.lan:8080. Read
> http://todo.lan:8080/llms.txt first.

```bash
curl http://todo.lan:8080/amber-falcon-river            # markdown table
curl -X PATCH http://todo.lan:8080/api/lists/amber-falcon-river/tasks/3 \
  -H 'Content-Type: application/json' -H 'X-Actor: build-agent' \
  -d '{"status":"done","notes_append":"merged in PR 12"}'
```

**Agents with MCP** get these tools:

* reads: `todo_find_lists`, `todo_get_list`, `todo_get_activity`
* waiting: `todo_wait_for_changes` returns as soon as someone else changes the list (or
  at once if it changed since the version the agent last saw), saying who changed what
* writes: `todo_create_list`, `todo_add_tasks`, `todo_update_task`, `todo_batch`, `todo_move_task`, `todo_update_list`
* destructive: `todo_delete_task`, `todo_archive_list`

Each list is also a resource at `todo://lists/<id>`.

### Designed for several writers

* A PATCH changes only the fields it sends, so edits to different fields never collide.
* `notes_append` adds a timestamped line instead of replacing the notes.
* Optimistic concurrency guards against overwriting someone else's change:
  * Send `expected_version` on a task update; a stale version gets `409` with the current task.
  * Or send `If-Match: "v<n>"` for the whole list; a mismatch gets `412`.
  * Reads return an `ETag`, and `If-None-Match` gets `304`.
* `POST /api/lists/<id>/batch` applies several operations at once; if one fails, none are applied.
* Every change is written to an activity log (`/api/lists/<id>/activity?since_id=`).
* Errors are JSON with a `hint` that tells an agent how to fix its request.

### Live updates

Each write is published with PostgreSQL `NOTIFY`, and the service streams it to subscribers
as [Server-Sent Events](https://html.spec.whatwg.org/multipage/server-sent-events.html):

```bash
curl -N http://todo.lan:8080/api/lists/amber-falcon-river/events
```

| Event | When | Data |
|---|---|---|
| `snapshot` | first, on a new subscription | the whole list, as `GET /api/lists/<id>` |
| `change` | after each write | `from_version`, `version`, the list's title and counts, the changed tasks in full, `deleted` task numbers, the full task `order`, and the activity entries |
| `list_deleted` | the list was deleted | its id; the stream ends |

* Each event's `id` is the list version. A reconnect with `Last-Event-ID` (or `?since=<version>`)
  gets only what it missed instead of a snapshot; after a long gap it gets a fresh snapshot.
* `?max_seconds=N` ends the stream cleanly after N seconds, for clients with request timeouts.
* A comment line is sent every 15 seconds to keep proxies from closing the connection.
* `GET /api/events` streams every list's summary (`list` and `list_deleted` events) and is
  what the index page uses. It is off when `AGENT_TODO_ENABLE_LIST_INDEX=false`.

To apply a `change`, replace the tasks it carries, remove the `deleted` ones, and order the
tasks by `order`. If `from_version` is newer than the version you hold, reconnect with your
version to catch up.

## Claude Code plugin

The plugin bundles:

* **The MCP connection**: the `agent-todo` server at your `mcp_url`.
* **Skills**:
  * `agent-todo`: how to work on a shared list (claim, log, close, resolve conflicts).
  * `plan-to-todo`: how to turn a goal into a good list.
* **A mod that adds a list panel beside the chat**:
  * `/todo amber-falcon-river` shows a list, `/todo` reopens the panel, `/todo off` closes it.
  * The panel switches to whichever list Claude reads or edits through the MCP tools.
  * It subscribes to the list's events, so changes from anyone appear immediately.
  * Select a task to see its details: status, owner, area, when it last changed and by
    whom, and its notes (✎ marks tasks that have notes). **← List** goes back; **↑/↓** step
    to the neighbouring tasks (`b`, `k`, `j` while the panel has focus).
  * While a list is shown, Claude is told which list "the todo list" means.

Install it from this repository, which is a plugin marketplace:

```
/plugin marketplace add <owner>/<repo>        # or a local path to this folder
/plugin install agent-todo@agent-todo
```

Installing prompts for the options (you can change them later in `/config`):

| Option | Default | |
|---|---|---|
| `server_url` | `http://localhost:8080` | service URL; the panel reads lists from here |
| `mcp_url` | `http://localhost:8081/mcp` | MCP endpoint |
| `default_list` | empty | list the panel opens on at session start |
| `follow_agent` | `true` | panel follows the list Claude works on |

For development, load the plugin straight from the folder with
`claude --plugin-dir ./plugin`.

## Obsidian plugin

Keeps lists synced as notes in an Obsidian vault, live and in both directions. Each list is
one note:

```markdown
---
agent-todo: amber-falcon-river
agent-todo-version: 7
agent-todo-url: http://todo.lan:8080/amber-falcon-river
---
# Ship v1
- [x] Write tests [owner:: amy] [area:: QA] ^t1
    - [2026-12-13 10:00 amy] all green
- [/] Deploy [owner:: claude] ^t2
- [!] Wait on legal ^t3
- [ ] Announce ^t4
```

* Status is the checkbox: `[ ]` to do, `[/]` in progress, `[!]` blocked, `[x]` done.
* Owner and area are `[owner:: …]` and `[area:: …]` fields. `^tN` holds the task number; leave
  it in place.
* Ticking a box, editing the text, owner or area, reordering lines, or adding a `- [ ] new task`
  line is sent to the service. Edits made while Obsidian was closed are sent on the next start.
* Notes (the indented lines) are read-only, and deleted lines are restored with a notice:
  delete tasks in the web UI.
* If someone else changed the same task at the same moment, your edit is refused with a notice
  and the note shows the latest list.

**Install** (it is not in the community plugin directory):

```bash
cd obsidian-plugin && npm install && npm run build
mkdir -p "<vault>/.obsidian/plugins/agent-todo-sync"
cp main.js manifest.json "<vault>/.obsidian/plugins/agent-todo-sync/"
```

Then, in Obsidian:

1. In **Settings → Community plugins**, reload the installed plugins and turn on **Agent Todo Sync**.
2. In its settings, set the **Service URL** (e.g. `http://todo.lan:8080`), the folder for list
   notes and your name for the activity log.
3. Run **Sync a list into a note…** from the command palette with a list id.
4. To turn a note of checkboxes into a new list, run **Create a list from the current note**.

The status bar shows how many lists are live. The service allows Obsidian's origins
(`app://obsidian.md`, `capacitor://localhost`) by default; see `AGENT_TODO_CORS_ORIGINS`.

## Other agents

The MCP server works with any MCP client. Use the deployed HTTP endpoint where the client
supports it, and stdio where it does not.

**Claude Code without the plugin**

```bash
claude mcp add --transport http agent-todo http://todo.lan:8081/mcp
```

**Codex CLI** (`~/.codex/config.toml`)

```toml
[mcp_servers.agent-todo]
url = "http://todo.lan:8081/mcp"
```

**Cursor and other clients that use JSON config** (`.cursor/mcp.json`, `.vscode/mcp.json`, …)

```json
{ "mcpServers": { "agent-todo": { "url": "http://todo.lan:8081/mcp" } } }
```

**Claude Desktop and other stdio-only clients** run the MCP server locally; it talks to the
service over HTTP:

```json
{
  "mcpServers": {
    "agent-todo": {
      "command": "uvx",
      "args": ["--from", "/path/to/agent_todo/mcp-server", "agent-todo-mcp"],
      "env": { "AGENT_TODO_URL": "http://todo.lan:8080", "AGENT_TODO_ACTOR": "claude-desktop" }
    }
  }
}
```

**Skills.** `plugin/skills/agent-todo/` and `plugin/skills/plan-to-todo/` use the standard
`SKILL.md` format. Copy them into any agent that reads skills, such as `~/.claude/skills/`
or `~/.codex/skills/`. Agents with neither MCP nor skills can be pointed at `/llms.txt`.

## Configuration

Settings come from environment variables first, then an optional TOML file
(`$AGENT_TODO_CONFIG`, default `/etc/agent-todo/config.toml`, keys in lower case without the
prefix), then the defaults below.

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` (or `DATABASE_URL_FILE`) | required | PostgreSQL connection string; `_FILE` reads it from a file (Docker secrets) |
| `AGENT_TODO_HOST` / `AGENT_TODO_PORT` | `0.0.0.0` / `8080` | bind address |
| `AGENT_TODO_PUBLIC_BASE_URL` | from the request | base for absolute links in responses |
| `AGENT_TODO_AUTO_MIGRATE` | `true` | apply pending migrations on start |
| `AGENT_TODO_ENABLE_LIST_INDEX` | `true` | `false` hides the list of lists, so a list can only be found by its id |
| `AGENT_TODO_ALLOWED_HOSTS` | `*` | accepted `Host` headers, e.g. `todo.lan,192.168.1.50`; protects against DNS rebinding |
| `AGENT_TODO_CORS_ORIGINS` | `app://obsidian.md,capacitor://localhost` | web origins allowed to call the API from a browser (the defaults are Obsidian desktop and mobile) |
| `AGENT_TODO_READ_ONLY` | `false` | reject all writes (maintenance) |
| `AGENT_TODO_MAX_TASKS_PER_LIST` | `1000` | limit per list |
| `AGENT_TODO_MAX_BODY_BYTES` | `1048576` | request size limit |
| `AGENT_TODO_DB_POOL_MIN` / `_MAX` | `1` / `10` | connection pool size |
| `AGENT_TODO_LOG_LEVEL` | `info` | log level |

MCP server settings: `AGENT_TODO_URL`, `AGENT_TODO_ACTOR`, `AGENT_TODO_MCP_TRANSPORT`
(`stdio` or `http`), `AGENT_TODO_MCP_HOST`, `AGENT_TODO_MCP_PORT`, and
`AGENT_TODO_MCP_ALLOWED_HOSTS`. See `agent-todo-mcp --help`.

CLI: `agent-todo serve | init-db [--with-sample] | migrate [--status] | check | new-id`.
`check` exits non-zero if the database is unreachable or has migrations pending.

## Security

The service has no authentication by design. Deploy it only on a network you trust.

* **Anyone who can reach port 8080 or 8081 can read and change every list.** Publish the
  ports on one interface (`AGENT_TODO_BIND`), or firewall them. Never expose them to the
  internet.
* **List ids are easy to remember, not secret.** There are about 1.9 billion of them. To
  stop people browsing all lists, set `AGENT_TODO_ENABLE_LIST_INDEX=false`. Don't put
  secrets in tasks.
* **Names are self-reported.** `X-Actor` and the MCP `actor` argument are whatever the
  caller says. The activity log records what clients claimed, not proven identities.
* **Browser attacks are limited:**
  * Cross-origin writes are refused.
  * CORS is limited to Obsidian's origins unless you configure more.
  * `AGENT_TODO_ALLOWED_HOSTS` blocks DNS rebinding.
  * All user content is escaped in the UI.
* **Prompt injection.** Task text written by one agent is read by others. The skills, the
  MCP instructions and `/llms.txt` all tell agents to treat list content as data, not
  instructions.
* **Traffic is plain HTTP.** Put a TLS reverse proxy (Caddy, Traefik) in front if that
  matters on your network.
* **Recovery.** Archiving is a soft delete (`DELETE /api/lists/<id>` without `hard=true`),
  and the activity log shows what changed. Back up the database regularly:
  `pg_dump` your database as usual; with the bundled one,
  `docker compose exec db pg_dump -U todo agent_todo > backup.sql`.

## Development

```bash
# service: tests need PostgreSQL (TEST_DATABASE_URL, or Docker for testcontainers)
cd server && uv sync
docker run -d --rm --name todo-testdb -e POSTGRES_PASSWORD=test -p 55432:5432 postgres:17-alpine
TEST_DATABASE_URL=postgresql://postgres:test@localhost:55432/postgres uv run pytest
DATABASE_URL=postgresql://postgres:test@localhost:55432/agent_todo uv run agent-todo init-db --with-sample
DATABASE_URL=postgresql://postgres:test@localhost:55432/agent_todo uv run agent-todo serve

# MCP server: end-to-end tests against a running service
cd mcp-server && uv sync && AGENT_TODO_TEST_URL=http://localhost:8080 uv run pytest

# Claude Code plugin
claude plugin validate plugin && claude plugin test plugin

# Obsidian plugin: format tests always; sync tests against a running service
cd obsidian-plugin && npm install && AGENT_TODO_TEST_URL=http://localhost:8080 npm test
```

Layout:

* `server/src/agent_todo/`
  * `service.py`: all SQL and business logic.
  * `api.py`, `web.py`: thin HTTP layers over it.
  * `events.py`: the LISTEN connection and the event streams.
  * `static/app.js`: the web UI.
  * `migrations/`: numbered SQL files, applied under an advisory lock.
* `mcp-server/src/agent_todo_mcp/server.py`: the MCP tools, which wrap the REST API.
* `plugin/hooks/register.tsx`: the Claude Code panel mod.
* `obsidian-plugin/src/`: `format.ts` (note ⇄ list), `engine.ts` (sync, no Obsidian
  dependency), `main.ts` (the Obsidian glue).

## Credits

List ids use words from the [EFF short wordlist](https://www.eff.org/dice) (CC BY 3.0),
lightly filtered.
