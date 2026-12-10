"""hubsync reconcile tests against fake hub + Todoist clients.

The fake hub enforces the real hub's rules that bite a sync: no status
filter on list, no external_ref, and a locked record (Complete, Cancelled, Rejected,
Pending Approval) rejects any non-status change with a 400."""
from __future__ import annotations

import copy
import importlib.util
import itertools
from datetime import date
from pathlib import Path

import pytest

HERE = Path(__file__).parent
spec = importlib.util.spec_from_file_location("hubsync", HERE / "hubsync.py")
hs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hs)

JM, IAN, LX = "jm-0000", "ian-1111", "lx-2222"
PEOPLE = {"ian": {"labels": ["ian"], "personnel_id": IAN},
          "lx": {"labels": ["lx", "Louisa"], "personnel_id": LX}}
CFG = {"jm_id": JM, "base_url": "https://hub.m5x2.com/m5x2",
       "priorities": ["p-urgent", "p-high", "p-med", "p-low"], "task_type_id": "tt-gen"}
_uuid = (f"{n:08d}-0000-0000-0000-000000000000" for n in itertools.count(1))


class FakeHub:
    def __init__(self):
        self.tasks: dict = {}
        self.calls: list = []

    def add(self, **kw):
        hid = next(_uuid)
        t = {"id": hid, "name": "", "scope": None, "planned_end": None,
             "status": "Evaluating", "assignee_id": None, "origin_id": JM,
             "assignee_name": "Ian"}
        t.update(kw)
        self.tasks[hid] = t
        return t

    def list_tasks(self, **f):
        assert "status" not in f
        (key, val), = f.items()
        return [copy.deepcopy(t) for t in self.tasks.values() if t[key] == val]

    def get_task(self, hid):
        t = self.tasks.get(hid)
        return copy.deepcopy(t) if t else None

    def create_task(self, body):
        self.calls.append(("create", body))
        assert "external_ref" not in body
        return copy.deepcopy(self.add(**{k: v for k, v in body.items()
                                         if k not in ("task_type_id", "priority_id")}))

    def patch_task(self, hid, body):
        self.calls.append(("patch", hid, body))
        t = self.tasks[hid]
        non_status = {k for k in body if k != "status"}
        if t["status"] in hs.LOCKED and non_status:
            raise hs.HubError(400, f"locked: {t['status']}")
        if "status" in body and non_status:
            raise AssertionError("status must be sent alone")
        t.update(body)
        return copy.deepcopy(t)

    def writes(self):
        return [c for c in self.calls]


class FakeTodo:
    def __init__(self):
        self.items: dict = {}
        self.changed: set = set()
        self.comments: list = []
        self.calls: list = []
        self._ids = itertools.count(100)

    def add(self, content, labels=(), description="", due=None, recurring=False,
            priority=1):
        tid = str(next(self._ids))
        self.items[tid] = {"id": tid, "content": content, "labels": list(labels),
                           "description": description, "priority": priority,
                           "due": {"date": due, "is_recurring": recurring} if due else None,
                           "checked": False, "is_deleted": False}
        self.changed.add(tid)
        return tid

    def edit(self, tid, **kw):
        self.items[tid].update(kw)
        self.changed.add(tid)

    def sync(self, token):
        ids = list(self.items) if token == "*" else sorted(self.changed)
        if token == "*":
            ids = [i for i in ids if not self.items[i]["checked"]]
        self.changed = set()
        return [copy.deepcopy(self.items[i]) for i in ids], "tok"

    def get(self, tid):
        return copy.deepcopy(self.items.get(tid))

    def create(self, content, project_id, labels, description, due_date):
        self.calls.append(("create", content))
        tid = self.add(content, labels, description, due_date)
        return copy.deepcopy(self.items[tid])

    def update(self, tid, **f):
        self.calls.append(("update", tid, f))
        it = self.items[tid]
        if "content" in f: it["content"] = f["content"]
        if "description" in f: it["description"] = f["description"]
        if "labels" in f: it["labels"] = f["labels"]
        if "due_date" in f: it["due"] = {"date": f["due_date"], "is_recurring": False}
        self.changed.add(tid)

    def close(self, tid):
        self.calls.append(("close", tid))
        self.items[tid]["checked"] = True
        self.changed.add(tid)

    def reopen(self, tid):
        self.calls.append(("reopen", tid))
        self.items[tid]["checked"] = False
        self.changed.add(tid)

    def comment(self, tid, text):
        self.comments.append((tid, text))


@pytest.fixture
def world():
    hub, todo, state = FakeHub(), FakeTodo(), {}

    def run(st=None):
        s = state if st is None else st
        hs.Syncer(hub, todo, s, PEOPLE, CFG, today=date(2026, 12, 8)).run()
        return s
    return hub, todo, state, run


def _hub_id(todo, tid):
    return hs.parse_hub_id(todo.items[tid]["description"])


def test_todoist_task_for_ian_lands_in_hub_assigned(world):
    hub, todo, state, run = world
    tid = todo.add("Build SOP for r203 (30) [30]", ["m5x2", "hub", "ian"], due="2026-12-12",
                   priority=3)
    run()
    hid = _hub_id(todo, tid)
    t = hub.tasks[hid]
    assert t["name"] == "Build SOP for r203"          # 分 never reach the hub
    assert t["assignee_id"] == IAN and t["status"] == "Assigned"
    assert t["planned_end"] == "2026-12-12"
    assert hub.calls[0][1]["priority_id"] == "p-high"
    assert "waiting" in todo.items[tid]["labels"]


def test_second_pass_is_a_no_op(world):
    hub, todo, state, run = world
    todo.add("Build SOP (30) [30]", ["hub", "ian"], due="2026-12-12")
    run()
    hub.calls.clear(); todo.calls.clear()
    run()
    run()
    assert hub.calls == [] and todo.calls == []


def test_lost_state_does_not_duplicate(world):
    hub, todo, state, run = world
    todo.add("Build SOP (30) [30]", ["hub", "ian"], due="2026-12-12")
    run()
    run({})          # state file deleted
    assert len(hub.tasks) == 1


def _crash_after_post(hub):
    """POST lands in the hub, then the process dies before saving the map."""
    real = hub.create_task

    def boom(body):
        real(body)
        raise SystemExit("crash")
    hub.create_task = boom
    return real


def test_crash_after_hub_create_adopts_closed_orphan_without_reassigning(world):
    hub, todo, state, run = world
    tid = todo.add("Build SOP (30) [30]", ["hub", "ian"], due="2026-12-12")
    real = _crash_after_post(hub)
    with pytest.raises(SystemExit):
        run()
    hub.create_task = real
    (hid,) = hub.tasks
    hub.tasks[hid]["status"] = "Complete"    # Ian finished it meanwhile
    hub.calls.clear()
    run()
    assert len(hub.tasks) == 1
    assert not any(c[0] == "patch" and c[2] == {"status": "Assigned"} for c in hub.calls)
    assert todo.items[tid]["checked"]
    assert state["creating"] == {}


def test_crash_after_hub_create_adopts_open_orphan_and_finishes(world):
    hub, todo, state, run = world
    tid = todo.add("Build SOP (30) [30]", ["hub", "ian"], due="2026-12-12")
    real = _crash_after_post(hub)
    with pytest.raises(SystemExit):
        run()
    hub.create_task = real
    todo.edit(tid, content="Build SOP renamed (30) [30]")  # rename between passes
    run()
    (hid,) = hub.tasks
    assert hub.tasks[hid]["status"] == "Assigned"
    assert _hub_id(todo, tid) == hid and "waiting" in todo.items[tid]["labels"]
    run()
    assert hub.tasks[hid]["name"] == "Build SOP renamed"


def test_same_name_tasks_do_not_share_an_orphan(world):
    hub, todo, state, run = world
    a = todo.add("Pay rent (5) [5]", ["hub", "ian"], due="2026-12-12")
    b = todo.add("Pay rent (5) [5]", ["hub", "ian"], due="2026-12-12")
    run()
    assert len(hub.tasks) == 2 and _hub_id(todo, a) != _hub_id(todo, b)
    run({})          # lost state: both adopt their own task by URL
    assert len(hub.tasks) == 2


def test_ian_completes_closes_todoist_without_points_path(world):
    hub, todo, state, run = world
    tid = todo.add("Build SOP (30) [30]", ["hub", "ian"], due="2026-12-12")
    run()
    hub.tasks[_hub_id(todo, tid)]["status"] = "Complete"
    run()
    assert todo.items[tid]["checked"]
    assert ("close", tid) in todo.calls and todo.comments == []
    hub.calls.clear(); todo.calls.clear()
    run()
    assert hub.calls == [] and todo.calls == []


def test_rejected_beats_a_concurrent_todoist_edit(world):
    hub, todo, state, run = world
    tid = todo.add("Build SOP (30) [30]", ["hub", "ian"], due="2026-12-12")
    run()
    hid = _hub_id(todo, tid)
    hub.tasks[hid]["status"] = "Rejected"
    todo.edit(tid, due={"date": "2026-12-20", "is_recurring": False})
    run()   # a field PATCH into the locked record would raise in the fake
    assert todo.items[tid]["checked"]
    assert hub.tasks[hid]["planned_end"] == "2026-12-12"
    assert "Rejected in hub" in todo.comments[-1][1]


def test_hub_task_for_jm_appears_and_did_fast_close_completes_it(world):
    hub, todo, state, run = world
    hid = hub.add(name="Sign l912 lease", assignee_id=JM, origin_id=IAN,
                  status="Assigned", planned_end="2026-12-10")["id"]
    run()
    (tid,) = [k for k, v in todo.items.items() if hid in v["description"]]
    assert todo.items[tid]["labels"] == ["m5x2", "hub"]
    assert todo.items[tid]["due"]["date"] == "2026-12-10"
    run()
    todo.edit(tid, checked=True)       # dtd swipe -> did-fast close
    run()
    assert hub.tasks[hid]["status"] == "Complete"
    assert len([c for c in todo.calls if c[0] == "create"]) == 1


def test_todoist_reopen_sends_reopened_alone_then_fields(world):
    hub, todo, state, run = world
    tid = todo.add("Build SOP (30) [30]", ["hub", "ian"], due="2026-12-12")
    run()
    hid = _hub_id(todo, tid)
    hub.tasks[hid]["status"] = "Complete"
    run()
    todo.edit(tid, checked=False, due={"date": "2026-12-15", "is_recurring": False})
    run()   # the fake raises if status and fields share one PATCH
    assert hub.tasks[hid]["status"] == "Reopened"
    assert hub.tasks[hid]["planned_end"] == "2026-12-15"


def test_both_sides_edit_due_hub_wins(world):
    hub, todo, state, run = world
    tid = todo.add("Build SOP (30) [30]", ["hub", "ian"], due="2026-12-12")
    run()
    hid = _hub_id(todo, tid)
    hub.tasks[hid]["planned_end"] = "2026-12-14"
    todo.edit(tid, due={"date": "2026-12-20", "is_recurring": False})
    run()
    assert todo.items[tid]["due"]["date"] == "2026-12-14"
    assert hub.tasks[hid]["planned_end"] == "2026-12-14"


def test_rename_in_hub_keeps_todoist_points(world):
    hub, todo, state, run = world
    tid = todo.add("Build SOP (30) [30]", ["hub", "ian"], due="2026-12-12")
    run()
    hub.tasks[_hub_id(todo, tid)]["name"] = "Build turns SOP"
    run()
    assert todo.items[tid]["content"] == "Build turns SOP (30) [30]"


def test_pending_approval_holds_field_edits_until_unlocked(world):
    hub, todo, state, run = world
    tid = todo.add("Build SOP (30) [30]", ["hub", "ian"], due="2026-12-12")
    run()
    hid = _hub_id(todo, tid)
    hub.tasks[hid]["status"] = "Pending Approval"
    run()
    todo.edit(tid, content="Build SOP v2 (30) [30]")
    run()
    assert hub.tasks[hid]["name"] == "Build SOP"
    hub.tasks[hid]["status"] = "Assigned"
    run()
    assert hub.tasks[hid]["name"] == "Build SOP v2"


def test_failed_hub_write_is_retried_next_pass(world):
    hub, todo, state, run = world
    tid = todo.add("Build SOP (30) [30]", ["hub", "ian"], due="2026-12-12")
    run()
    hid = _hub_id(todo, tid)
    real = hub.patch_task
    hub.patch_task = lambda *a: (_ for _ in ()).throw(hs.HubError(503, "down"))
    todo.edit(tid, due={"date": "2026-12-19", "is_recurring": False})
    run()
    hub.patch_task = real
    run()   # Todoist delivers no new delta, the change must still land
    assert hub.tasks[hid]["planned_end"] == "2026-12-19"


def test_recurring_skipped_silently_two_people_commented_once(world):
    # 2026-12-09 mirror-all: every recurring @m5x2 card would otherwise get a
    # 😈 comment; only a fixable problem (two person labels) is worth one.
    hub, todo, state, run = world
    todo.add("Weekly turns check (10) [10]", ["hub", "ian"], due="2026-12-12",
             recurring=True)
    two = todo.add("Joint task (10) [10]", ["hub", "ian", "lx"], due="2026-12-12")
    run(); run()
    assert hub.tasks == {}
    assert [t for t, _ in todo.comments] == [two]


def test_reassign_in_hub_swaps_person_label(world):
    hub, todo, state, run = world
    tid = todo.add("Build SOP (30) [30]", ["hub", "ian"], due="2026-12-12")
    run()
    hub.tasks[_hub_id(todo, tid)]["assignee_id"] = LX
    run()
    labels = todo.items[tid]["labels"]
    assert "lx" in labels and "ian" not in labels and "waiting" in labels


def test_split_name_keeps_links():
    assert hs.split_name("review deck [(link)](https://x) (20) [15]") == (
        "review deck [(link)](https://x)", "(20) [15]")


# --- 2026-12-09 mirror-all: every one-off @m5x2 task, no tagging ------------

def test_plain_m5x2_task_mirrors_to_jm_clean_name_no_waiting(world):
    hub, todo, state, run = world
    tid = todo.add("😈 1g: Chief of staff calls [(link)](https://x.y/z) (60) {60} [60]",
                   ["m5x2"], due="2026-12-11")
    run(); run()
    (hid, t), = hub.tasks.items()
    assert t["name"] == "Chief of staff calls"
    assert t["assignee_id"] == JM
    assert "waiting" not in todo.items[tid]["labels"]
    assert len(todo.items) == 1               # not re-imported as a second task
    assert todo.items[tid]["content"].startswith("😈 1g: Chief of staff calls")


def test_clutter_is_skipped_silently(world):
    hub, todo, state, run = world
    todo.add("Review draft: Mom capital account (5) [10]", ["m5x2"], due="2026-12-09")
    todo.add("😈 hubsync: hub sign-in failed (10) [20]", ["m5x2"], due="2026-12-09")
    todo.add("Org validates business P&Ls (60) [150]", ["m5x2"], due="2027-01-08",
             recurring=True)
    run(); run()
    assert hub.tasks == {} and todo.comments == []


def test_hub_rename_keeps_todoist_decoration(world):
    hub, todo, state, run = world
    tid = todo.add("😈 1g: Calls [(link)](https://x.y/z) (60) [60]", ["m5x2"], due="2026-12-11")
    run()
    hid = _hub_id(todo, tid)
    hub.tasks[hid]["name"] = "Calls with three candidates"
    run()
    assert todo.items[tid]["content"] == \
        "😈 1g: Calls with three candidates [(link)](https://x.y/z) (60) [60]"
    run()
    assert [c for c in hub.calls if c[0] == "patch" and "name" in c[2]] == []   # no echo


def test_nohub_never_shares(world):
    hub, todo, state, run = world
    todo.add("Private thing (10) [10]", ["m5x2", "nohub"], due="2026-12-11")
    run()
    assert hub.tasks == {}


def test_nohub_pulls_back_a_shared_task(world):
    hub, todo, state, run = world
    tid = todo.add("Sensitive thing (10) [10]", ["m5x2"], due="2026-12-11")
    run()
    hid = _hub_id(todo, tid)
    todo.edit(tid, labels=["m5x2", "nohub"])
    run(); run(); run()
    assert hub.tasks[hid]["status"] == "Cancelled"
    assert _hub_id(todo, tid) is None
    assert not todo.items[tid]["checked"]          # JM's task stays open
    assert tid not in state["mappings"] and len(hub.tasks) == 1 and len(todo.items) == 1


def test_nohub_does_not_cancel_a_task_assigned_to_jm_by_someone_else(world):
    hub, todo, state, run = world
    hid = hub.add(name="Approve turn budget", assignee_id=JM, origin_id=IAN,
                  status="Assigned")["id"]
    run()
    (tid,) = list(todo.items)
    todo.edit(tid, labels=todo.items[tid]["labels"] + ["nohub"])
    run()
    assert hub.tasks[hid]["status"] == "Assigned"


def test_backlog_is_created_in_batches(world):
    hub, todo, state, run = world
    for i in range(20):
        todo.add(f"Task {i} (5) [5]", ["m5x2"], due="2026-12-11")
    run()
    assert len(hub.tasks) == hs.MAX_CREATES_PER_PASS
    run()
    assert len(hub.tasks) == 20


@pytest.fixture(autouse=True)
def _private_log(tmp_path, monkeypatch):
    """Keep fake ids out of the live /tmp/hubsync.log (they read as real
    creates when debugging production)."""
    monkeypatch.setattr(hs, "LOG_PATH", tmp_path / "hubsync.log")
