import concurrent.futures

import psycopg

from agent_todo import migrate, wordids
from agent_todo import service as service_mod

from .conftest import make_client

# ---------------------------------------------------------------- lists


def test_create_and_get(client, new_list):
    data = new_list("Ship v1", ["Write tests", {"task": "Deploy", "status": "In progress", "owner": "ops"}])
    assert wordids.is_from_wordlist(data["id"])
    assert data["version"] == 1
    assert [t["num"] for t in data["tasks"]] == [1, 2]
    assert data["tasks"][1]["status"] == "in_progress"
    assert data["tasks"][1]["status_label"] == "In progress"
    assert data["counts"] == {"todo": 1, "in_progress": 1, "blocked": 0, "done": 0, "total": 2}
    assert data["urls"]["md"].endswith(f"/{data['id']}.md")

    r = client.get(f"/api/lists/{data['id']}")
    assert r.status_code == 200
    assert r.headers["etag"] == '"v1"'
    assert r.json()["title"] == "Ship v1"


def test_lookup_tolerates_spacing_and_case(client, new_list):
    lid = new_list()["id"]
    assert client.get(f"/api/lists/{lid.replace('-', ' ').upper()}").json()["id"] == lid


def test_unknown_and_malformed_ids(client):
    r = client.get("/api/lists/amber-falcon-river")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "list_not_found"
    assert "hint" in r.json()["error"]
    assert client.get("/api/lists/not_an_id").status_code == 404


def test_client_chosen_id_and_conflict(client, new_list):
    new_list(id="Release Plan Alpha")
    r = client.post("/api/lists", json={"title": "dup", "id": "release-plan-alpha"})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "list_id_taken"
    r = client.post("/api/lists", json={"title": "bad", "id": "two-words"})
    assert r.status_code == 422


def test_id_collision_retries(client, new_list, monkeypatch):
    taken = new_list()["id"]
    seq = iter([taken, taken, "fresh-brook-cedar"] + ["x"] * 10)
    monkeypatch.setattr(service_mod.wordids, "generate", lambda: next(seq))
    assert new_list()["id"] == "fresh-brook-cedar"


def test_id_retry_gives_up(client, new_list, monkeypatch):
    taken = new_list()["id"]
    monkeypatch.setattr(service_mod.wordids, "generate", lambda: taken)
    r = client.post("/api/lists", json={"title": "x"})
    assert r.status_code == 503


def test_find_lists(client, new_list):
    new_list("Alpha launch")
    new_list("Beta cleanup", ["a", {"task": "b", "status": "done"}])
    items = client.get("/api/lists", params={"q": "beta"}).json()
    assert [i["title"] for i in items] == ["Beta cleanup"]
    assert items[0]["counts"]["done"] == 1
    assert len(client.get("/api/lists").json()) == 2


def test_list_index_can_be_disabled(clean):
    with make_client(clean, enable_list_index=False) as c:
        assert c.get("/api/lists").status_code == 403


def test_update_archive_restore_delete(client, new_list):
    lid = new_list()["id"]
    r = client.patch(f"/api/lists/{lid}", json={"title": "Renamed", "description": "Goal"})
    assert r.json()["title"] == "Renamed" and r.json()["version"] == 2
    r = client.delete(f"/api/lists/{lid}")
    assert r.json()["archived"] is True
    assert lid not in [i["id"] for i in client.get("/api/lists").json()]
    r = client.post(f"/api/lists/{lid}/tasks", json={"tasks": [{"task": "x"}]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "list_archived"
    assert client.post(f"/api/lists/{lid}/restore").json()["archived"] is False
    assert client.delete(f"/api/lists/{lid}", params={"hard": "true"}).status_code == 204
    assert client.get(f"/api/lists/{lid}").status_code == 404


# ---------------------------------------------------------------- tasks


def test_add_placement(client, new_list):
    lid = new_list(tasks=["a", "b"])["id"]
    client.post(f"/api/lists/{lid}/tasks", json={"tasks": [{"task": "c"}], "after": 1})
    client.post(f"/api/lists/{lid}/tasks", json={"tasks": [{"task": "d"}], "before": 1})
    client.post(f"/api/lists/{lid}/tasks", json={"tasks": [{"task": "e"}, {"task": "f"}], "position": 99})
    tasks = client.get(f"/api/lists/{lid}").json()["tasks"]
    assert [t["task"] for t in tasks] == ["d", "a", "c", "b", "e", "f"]
    assert [t["position"] for t in tasks] == list(range(6))
    r = client.post(f"/api/lists/{lid}/tasks", json={"tasks": [{"task": "g"}], "after": 42})
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_anchor"


def test_patch_partial_and_activity(client, new_list):
    lid = new_list(tasks=[{"task": "a", "owner": "amy", "notes": "keep"}])["id"]
    r = client.patch(f"/api/lists/{lid}/tasks/1", json={"status": "done"}, headers={"X-Actor": "bot-1"})
    assert r.status_code == 200
    t = r.json()
    assert t["status"] == "done" and t["owner"] == "amy" and t["notes"] == "keep"
    assert t["version"] == 2 and t["updated_by"] == "bot-1" and t["list_version"] == 2
    act = client.get(f"/api/lists/{lid}/activity").json()
    assert act[0]["action"] == "task.update"
    assert act[0]["actor"] == "bot-1"
    assert act[0]["changes"] == {"status": ["todo", "done"]}
    newer = client.get(f"/api/lists/{lid}/activity", params={"since_id": act[0]["id"]}).json()
    assert newer == []


def test_noop_patch_does_not_bump(client, new_list):
    lid = new_list(tasks=["a"])["id"]
    r = client.patch(f"/api/lists/{lid}/tasks/1", json={"status": "todo"})
    assert r.json()["version"] == 1 and r.json()["list_version"] == 1


def test_notes_append(client, new_list):
    lid = new_list(tasks=["a"])["id"]
    client.patch(f"/api/lists/{lid}/tasks/1", json={"notes_append": "first"}, headers={"X-Actor": "a1"})
    client.patch(f"/api/lists/{lid}/tasks/1", json={"notes_append": "second"}, headers={"X-Actor": "a2"})
    notes = client.get(f"/api/lists/{lid}/tasks/1").json()["notes"].splitlines()
    assert len(notes) == 2
    assert notes[0].endswith("a1] first") and notes[1].endswith("a2] second")


def test_delete_and_move_keep_positions_contiguous(client, new_list):
    lid = new_list(tasks=["a", "b", "c", "d"])["id"]
    assert client.delete(f"/api/lists/{lid}/tasks/2").json()["deleted"] == 2
    r = client.post(f"/api/lists/{lid}/tasks/4/move", json={"position": 0})
    tasks = r.json()["tasks"]
    assert [t["task"] for t in tasks] == ["d", "a", "c"]
    assert [t["position"] for t in tasks] == [0, 1, 2]
    client.post(f"/api/lists/{lid}/tasks/4/move", json={"after": 3})
    assert [t["task"] for t in client.get(f"/api/lists/{lid}").json()["tasks"]] == ["a", "c", "d"]
    # nums are never reused
    r = client.post(f"/api/lists/{lid}/tasks", json={"tasks": [{"task": "e"}]})
    assert r.json()["tasks"][0]["num"] == 5


def test_task_not_found(client, new_list):
    lid = new_list()["id"]
    r = client.patch(f"/api/lists/{lid}/tasks/9", json={"status": "done"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "task_not_found"


def test_validation_error_envelope(client, new_list):
    lid = new_list(tasks=["a"])["id"]
    r = client.patch(f"/api/lists/{lid}/tasks/1", json={"status": "someday"})
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "validation_error" and "status" in err["message"] and err["hint"]
    r = client.patch(f"/api/lists/{lid}/tasks/1", json={"bogus": 1})
    assert r.status_code == 422


# ---------------------------------------------------------------- concurrency


def test_task_expected_version_conflict(client, new_list):
    lid = new_list(tasks=["a"])["id"]
    client.patch(f"/api/lists/{lid}/tasks/1", json={"status": "in_progress"})
    r = client.patch(f"/api/lists/{lid}/tasks/1", json={"status": "done", "expected_version": 1})
    assert r.status_code == 409
    err = r.json()["error"]
    assert err["code"] == "task_version_conflict"
    assert err["current"]["status"] == "in_progress" and err["current"]["version"] == 2


def test_if_match_and_if_none_match(client, new_list):
    lid = new_list(tasks=["a"])["id"]
    r = client.patch(f"/api/lists/{lid}/tasks/1", json={"status": "done"}, headers={"If-Match": '"v1"'})
    assert r.status_code == 200 and r.headers["etag"] == '"v2"'
    r = client.patch(f"/api/lists/{lid}/tasks/1", json={"owner": "x"}, headers={"If-Match": '"v1"'})
    assert r.status_code == 412
    assert r.json()["error"]["current_version"] == 2
    assert client.get(f"/api/lists/{lid}", headers={"If-None-Match": '"v2"'}).status_code == 304
    assert client.get(f"/api/lists/{lid}", headers={"If-None-Match": '"v1"'}).status_code == 200


def test_concurrent_appends(client, new_list):
    lid = new_list()["id"]

    def add(i):
        return client.post(f"/api/lists/{lid}/tasks", json={"tasks": [{"task": f"t{i}"}]}).status_code

    with concurrent.futures.ThreadPoolExecutor(10) as pool:
        codes = list(pool.map(add, range(20)))
    assert codes == [201] * 20
    data = client.get(f"/api/lists/{lid}").json()
    assert sorted(t["num"] for t in data["tasks"]) == list(range(1, 21))
    assert [t["position"] for t in data["tasks"]] == list(range(20))
    assert data["version"] == 21


# ---------------------------------------------------------------- batch


def test_batch_applies_atomically(client, new_list):
    lid = new_list(tasks=["a", "b", "c"])["id"]
    r = client.post(f"/api/lists/{lid}/batch", json={"ops": [
        {"op": "update", "num": 1, "status": "done", "notes_append": "ok"},
        {"op": "add", "task": "d", "after": 1},
        {"op": "delete", "num": 2},
        {"op": "move", "num": 3, "position": 0},
    ]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["list_version"] == 2
    assert body["results"][1] == {"op": "add", "num": 4}
    tasks = client.get(f"/api/lists/{lid}").json()["tasks"]
    assert [t["task"] for t in tasks] == ["c", "a", "d"]


def test_batch_rolls_back_on_failure(client, new_list):
    lid = new_list(tasks=["a"])["id"]
    r = client.post(f"/api/lists/{lid}/batch", json={"ops": [
        {"op": "update", "num": 1, "status": "done"},
        {"op": "delete", "num": 99},
    ]})
    assert r.status_code == 404
    assert r.json()["error"]["failed_op_index"] == 1
    data = client.get(f"/api/lists/{lid}").json()
    assert data["tasks"][0]["status"] == "todo" and data["version"] == 1


def test_batch_expected_list_version(client, new_list):
    lid = new_list(tasks=["a"])["id"]
    r = client.post(f"/api/lists/{lid}/batch", json={"expected_list_version": 7, "ops": [{"op": "delete", "num": 1}]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "version_conflict"


# ---------------------------------------------------------------- formats & web


def test_markdown_and_csv_routes(client, new_list):
    lid = new_list(tasks=[{"task": "a", "area": "API"}, {"task": "b", "status": "done"}])["id"]
    r = client.get(f"/{lid}")
    assert r.headers["content-type"].startswith("text/markdown")
    assert "| 1 | a | To do |" in r.text
    r = client.get(f"/{lid}.md", params={"status": "done", "compact": "1"})
    assert "| 2 | b | Done |" in r.text and "| 1 |" not in r.text
    assert client.get(f"/{lid}.json").json()["id"] == lid
    assert client.get(f"/{lid}.csv").text.splitlines()[0] == "#,Task,Status,Owner,Area,Notes"
    assert client.get(f"/api/lists/{lid}", params={"format": "md", "group": "area"}).text.count("## ") == 2


def test_html_page_escapes(client, new_list):
    lid = new_list(tasks=["<script>alert(1)</script>"])["id"]
    r = client.get(f"/{lid}", headers={"Accept": "text/html"})
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "<script>alert(1)</script>" not in r.text
    r = client.get("/", headers={"Accept": "text/html"})
    assert lid in r.text


def test_short_url_redirects_to_canonical(client, new_list):
    lid = new_list()["id"]
    r = client.get("/" + lid.replace("-", "_").upper(), headers={"Accept": "text/html"}, follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == f"/{lid}"


def test_llms_txt_and_root(client):
    assert "notes_append" in client.get("/llms.txt").text
    assert "Agent Todo" in client.get("/").text
    assert client.get("/healthz").json()["status"] == "ok"
    assert client.get("/readyz").json()["status"] == "ready"
    assert "update_task" in client.get("/openapi.json").text


def test_csv_import(client):
    csv_text = "Task,Status,Owner,Area,Notes\nWrite docs,In progress,amy,Docs,\nShip,,,,\n"
    r = client.post("/api/lists/import", params={"title": "Imported"}, content=csv_text,
                    headers={"Content-Type": "text/csv"})
    assert r.status_code == 201, r.text
    assert [t["status"] for t in r.json()["tasks"]] == ["in_progress", "todo"]


# ---------------------------------------------------------------- guards


def test_cross_origin_write_blocked(client):
    r = client.post("/api/lists", json={"title": "x"}, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    r = client.post("/api/lists", json={"title": "x"}, headers={"Origin": "http://testserver"})
    assert r.status_code == 201


def test_read_only_mode(clean):
    with make_client(clean, read_only=True) as c:
        assert c.post("/api/lists", json={"title": "x"}).status_code == 503
        assert c.get("/api/lists").status_code == 200


def test_trusted_hosts(clean):
    with make_client(clean, allowed_hosts="todo.lan") as c:
        assert c.get("/healthz").status_code == 400
        assert c.get("/healthz", headers={"Host": "todo.lan"}).status_code == 200


def test_body_size_limit(clean):
    with make_client(clean, max_body_bytes=100) as c:
        assert c.post("/api/lists", json={"title": "x" * 200}).status_code == 413


# ---------------------------------------------------------------- migrations


def test_migrate_is_idempotent(migrated):
    assert migrate.migrate(migrated) == []
    with psycopg.connect(migrated) as conn:
        assert migrate.pending_count(conn) == 0


def test_concurrent_migrators(database_url):
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS activity, tasks, lists, schema_migrations CASCADE")
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: migrate.migrate(database_url), range(4)))
    assert sum(len(r) for r in results) == len(migrate.available_migrations())
