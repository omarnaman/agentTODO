import pytest
from pydantic import ValidationError

from agent_todo import render, wordids
from agent_todo.models import BatchIn, TaskIn, TaskPatch, normalize_status


def test_wordlist_sane():
    words = wordids.words()
    assert len(words) >= 1000
    assert len(set(words)) == len(words)
    assert all(w.isascii() and w.isalpha() and w.islower() for w in words)


def test_generate_format():
    for _ in range(200):
        i = wordids.generate()
        assert wordids.is_from_wordlist(i)
        assert len(set(i.split("-"))) == 3


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Amber Falcon River", "amber-falcon-river"),
        ("  amber_falcon.river ", "amber-falcon-river"),
        ("amber--falcon---river", "amber-falcon-river"),
    ],
)
def test_normalize(raw, expected):
    assert wordids.normalize(raw) == expected


def test_not_well_formed():
    assert not wordids.is_well_formed("amber-falcon")
    assert not wordids.is_well_formed("amber-falcon-river-x")
    assert not wordids.is_well_formed("amber-f4lcon-river")


@pytest.mark.parametrize(
    "raw,expected",
    [("To do", "todo"), ("in-progress", "in_progress"), ("IN_PROGRESS", "in_progress"), ("Done", "done"),
     ("blocked", "blocked"), ("completed", "done"), ("wip", "in_progress")],
)
def test_status_normalization(raw, expected):
    assert normalize_status(raw) == expected
    assert TaskIn(task="x", status=raw).status == expected


def test_unknown_status_has_hint():
    with pytest.raises(ValidationError) as exc:
        TaskIn(task="x", status="someday")
    assert "todo, in_progress, blocked, done" in str(exc.value)


def test_patch_notes_exclusive():
    with pytest.raises(ValidationError):
        TaskPatch(notes="a", notes_append="b")


def test_batch_discriminator():
    b = BatchIn(ops=[{"op": "add", "task": "x"}, {"op": "update", "num": 1, "status": "Done"},
                     {"op": "delete", "num": 2}, {"op": "move", "num": 3, "position": 0}])
    assert [o.op for o in b.ops] == ["add", "update", "delete", "move"]
    assert b.ops[1].status == "done"


def _data(tasks):
    counts = {"todo": 0, "in_progress": 0, "blocked": 0, "done": 0, "total": len(tasks)}
    for t in tasks:
        counts[t["status"]] += 1
    return {"id": "a-b-c", "title": "T", "description": "", "version": 1, "updated_at": "now",
            "counts": counts, "tasks": tasks}


def _task(num, task, status="todo", owner="", area="", notes=""):
    return {"num": num, "task": task, "status": status, "owner": owner, "area": area, "notes": notes}


def test_markdown_escapes_pipes_and_newlines():
    md = render.to_markdown(_data([_task(1, "a | b", notes="line1\nline2")]))
    assert "a \\| b" in md
    assert "line1<br>line2" in md
    assert "| 1 |" in md
    assert "progress: 0/1 done" in md


def test_markdown_compact_and_group():
    tasks = [_task(1, "x", area="API"), _task(2, "y", "done", area="UI")]
    md = render.to_markdown(_data(tasks), compact=True, group="area")
    assert "## API" in md and "## UI" in md
    assert "Notes" not in md


def test_csv_round_trip():
    tasks = [_task(1, "Write, tests", "in_progress", "bob", "QA", 'say "hi"')]
    parsed = render.parse_csv(render.to_csv(tasks))
    assert parsed[0].task == "Write, tests"
    assert parsed[0].status == "in_progress"
    assert parsed[0].notes == 'say "hi"'


def test_csv_needs_task_column():
    with pytest.raises(ValueError):
        render.parse_csv("Name,Status\nx,done\n")
