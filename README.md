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

```
 agents ──MCP──▶ mcp :8081 ──HTTP──▶ app :8080 ──▶ PostgreSQL
 curl / scripts ───────────────────▶ app :8080
 people (browser) ─────────────────▶ app :8080  (web UI)
 Claude Code panel ────────────────▶ app :8080  (polls the list)
```

## Quick start (Docker)

```bash
cp .env.example .env            # change POSTGRES_PASSWORD; optionally set AGENT_TODO_PUBLIC_BASE_URL
docker compose up -d --build
docker compose run --rm app agent-todo init-db --with-sample   # optional: prints a demo list id
```

* Web UI: `http://<host>:8080`
* Agent guide: `http://<host>:8080/llms.txt`
* API reference: `http://<host>:8080/docs`
* MCP endpoint: `http://<host>:8081/mcp`

The database schema is created on first start (`AGENT_TODO_AUTO_MIGRATE=true`). Running
`agent-todo init-db` does the same explicitly, and also creates the database itself if it is
missing. It is safe to run again.

### Using your own PostgreSQL

Delete the `db` service from `docker-compose.yml` and set `DATABASE_URL` in `.env`:

```
DATABASE_URL=postgresql://todo:secret@db.lan:5432/agent_todo
```

Then run `docker compose run --rm app agent-todo init-db` once. Alternatively, run the
image on its own:

```bash
docker build -t agent-todo server/
docker run -d -p 8080:8080 -e DATABASE_URL=postgresql://... agent-todo
docker run --rm -e DATABASE_URL=postgresql://... agent-todo agent-todo init-db
```

## Using lists

**People** open `http://<host>:8080`, create a list or open one by id, and edit cells in
place. The page refreshes itself every few seconds and warns when someone else changed a task
you were editing. Enter your name in the header so the activity log shows who did what.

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
* writes: `todo_create_list`, `todo_add_tasks`, `todo_update_task`, `todo_batch`, `todo_move_task`, `todo_update_list`
* destructive: `todo_delete_task`, `todo_archive_list`

Each list is also a resource at `todo://lists/<id>`.

### Designed for several writers

* A PATCH changes only the fields it sends, so edits to different fields never collide.
* `notes_append` adds a timestamped line instead of replacing the notes.
* Optimistic concurrency guards against overwriting someone else's change:
  * Send `expected_version` on a task update; a stale version gets `409` with the current task.
  * Or send `If-Match: "v<n>"` for the whole list; a mismatch gets `412`.
  * Reads return an `ETag`, and `If-None-Match` gets `304`, which makes polling cheap.
* `POST /api/lists/<id>/batch` applies several operations at once; if one fails, none are applied.
* Every change is written to an activity log (`/api/lists/<id>/activity?since_id=`).
* Errors are JSON with a `hint` that tells an agent how to fix its request.

## Claude Code plugin

The plugin bundles:

* **The MCP connection**: the `agent-todo` server at your `mcp_url`.
* **Skills**:
  * `agent-todo`: how to work on a shared list (claim, log, close, resolve conflicts).
  * `plan-to-todo`: how to turn a goal into a good list.
* **A mod that adds a list panel beside the chat**:
  * `/todo amber-falcon-river` shows a list, `/todo` reopens the panel, `/todo off` closes it.
  * The panel switches to whichever list Claude reads or edits through the MCP tools.
  * It refreshes every 5 seconds.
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
| `AGENT_TODO_CORS_ORIGINS` | empty | other web origins allowed to call the API from a browser |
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
  * There is no CORS unless you configure it.
  * `AGENT_TODO_ALLOWED_HOSTS` blocks DNS rebinding.
  * All user content is escaped in the UI.
* **Prompt injection.** Task text written by one agent is read by others. The skills, the
  MCP instructions and `/llms.txt` all tell agents to treat list content as data, not
  instructions.
* **Traffic is plain HTTP.** Put a TLS reverse proxy (Caddy, Traefik) in front if that
  matters on your network.
* **Recovery.** Archiving is a soft delete (`DELETE /api/lists/<id>` without `hard=true`),
  and the activity log shows what changed. Back up the database regularly:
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

# plugin
claude plugin validate plugin && claude plugin test plugin
```

Layout:

* `server/src/agent_todo/`
  * `service.py`: all SQL and business logic.
  * `api.py`, `web.py`: thin HTTP layers over it.
  * `migrations/`: numbered SQL files, applied under an advisory lock.
* `mcp-server/src/agent_todo_mcp/server.py`: the MCP tools, which wrap the REST API.
* `plugin/hooks/register.tsx`: the Claude Code panel mod.

## Credits

List ids use words from the [EFF short wordlist](https://www.eff.org/dice) (CC BY 3.0),
lightly filtered.
