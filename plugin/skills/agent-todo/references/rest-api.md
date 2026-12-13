# Agent Todo REST API (fallback when the MCP tools are unavailable)

The service URL is the plugin's `server_url` option (default `http://localhost:8080`).
`curl <service>/llms.txt` prints the full, current guide. No credentials are needed.

Send `-H 'X-Actor: <your name>'` on every write.

```bash
S=http://localhost:8080

# read (markdown); add ?compact=1, ?status=todo,blocked, ?owner=, ?area=, ?group=area
curl -s $S/amber-falcon-river
# JSON with task versions and the list version (ETag)
curl -s $S/api/lists/amber-falcon-river
# find lists
curl -s "$S/api/lists?q=release"

# create
curl -s -X POST $S/api/lists -H 'Content-Type: application/json' -H 'X-Actor: claude' \
  -d '{"title":"Ship v1","tasks":[{"task":"Write tests","area":"QA"}]}'

# add tasks (append, or "after": <num>, "before": <num>, "position": <index>)
curl -s -X POST $S/api/lists/amber-falcon-river/tasks -H 'Content-Type: application/json' -H 'X-Actor: claude' \
  -d '{"tasks":[{"task":"Deploy","owner":"claude"}],"after":3}'

# update: only the fields you send change
curl -s -X PATCH $S/api/lists/amber-falcon-river/tasks/7 -H 'Content-Type: application/json' -H 'X-Actor: claude' \
  -d '{"status":"done","notes_append":"merged in PR 12"}'

# several changes, all or nothing
curl -s -X POST $S/api/lists/amber-falcon-river/batch -H 'Content-Type: application/json' -H 'X-Actor: claude' \
  -d '{"ops":[{"op":"update","num":3,"status":"in_progress","owner":"claude"},{"op":"add","task":"Write docs"}]}'

# what changed since activity id 120
curl -s "$S/api/lists/amber-falcon-river/activity?since_id=120"

# wait for changes instead of polling: a Server-Sent Events stream. With since=<the list
# version you hold> you get only later changes; one "change" event per write carries the
# changed tasks, deleted task numbers, the new order and who did it. Stop reading once you
# have the change you wanted; max_seconds ends the stream if nothing happens.
curl -sN "$S/api/lists/amber-falcon-river/events?since=12&max_seconds=300"
```

Errors are JSON: `{"error": {"code", "message", "hint"}}`. Follow the hint. A 409 with
`task_version_conflict` or `version_conflict` means someone else changed the list: re-read
and retry.
