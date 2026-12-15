"""Machine gate: completed/archived-lineage finalize cards hold in todo, and
scheduled cards auto-archive on completion (governance ②, t_101115fe).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_schedule as kbs
from hermes_cli.kanban_db_graph import decompose_triage_task


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _events(conn, task_id):
    return [
        e["kind"]
        for e in conn.execute(
            "SELECT kind FROM task_events WHERE task_id = ? ORDER BY rowid",
            (task_id,),
        ).fetchall()
    ]


def _done(conn, title="work"):
    tid = kb.create_task(conn, title=title, body="do the thing", assignee="default")
    assert kb.complete_task(conn, tid, result="done", summary="done", fire_lifecycle_hook=False)
    assert kb.get_task(conn, tid).status == "done"
    return tid


def _archived(conn, title="old work"):
    tid = kb.create_task(conn, title=title, body="do the thing", assignee="default")
    assert kb.archive_task(conn, tid)
    assert kb.get_task(conn, tid).status == "archived"
    return tid


@pytest.mark.parametrize(
    "title",
    [
        "金店|链重排|e0b6ae91 rebase 到 e43ef96（纯本地，禁push）",
        "金店|rebase等价复核|[REVIEW-PASS]绑定 S1' 新SHA（t_b9d4c24b 后继）",
        "金店|定点ff推送|S1' → origin/feature/stockout-20261214 + 三元组回执",
    ],
)
def test_replay_incident_chain_never_auto_ready(kanban_home, title):
    """Replay the 14:16 three-card chain off a completed root: every finalize
    successor lands in todo with a finalize_hold event, never ready."""
    with kbc.connect() as conn:
        root = _done(conn, title="排查并继续处理受阻看板任务")
        first = kb.create_task(
            conn,
            title=title,
            body="successor of a completed card",
            assignee="github",
            creator_task_id=root,
        )
        assert kb.get_task(conn, first).status == "todo"
        assert "finalize_hold" in _events(conn, first)

        second = kb.create_task(
            conn,
            title="金店|定点ff推送|S1' → origin/feature/stockout-20261214",
            body="child of done card",
            assignee="github",
            parents=[first],
            creator_task_id=root,
        )
        assert kb.get_task(conn, second).status == "todo"

        # Auto promotion pass leaves the held cards untouched.
        kb.recompute_ready(conn)
        assert kb.get_task(conn, first).status == "todo"
        assert kb.get_task(conn, second).status == "todo"

        # Explicit Hermes confirmation (manual promote) is still allowed.
        assert kb.promote_task(conn, first, actor="hermes")
        assert kb.get_task(conn, first).status == "ready"


def test_archived_lineage_also_holds(kanban_home):
    with kbc.connect() as conn:
        arch = _archived(conn)
        tid = kb.create_task(
            conn,
            title="deploy release",
            body="follow-up of archived card",
            assignee="default",
            parents=[arch],
        )
        assert kb.get_task(conn, tid).status == "todo"
        assert "finalize_hold" in _events(conn, tid)


def test_non_finalize_successor_still_ready(kanban_home):
    with kbc.connect() as conn:
        root = _done(conn)
        tid = kb.create_task(
            conn,
            title="补充单元测试",
            body="add regression coverage",
            assignee="default",
            creator_task_id=root,
        )
        assert kb.get_task(conn, tid).status == "ready"
        assert "finalize_hold" not in _events(conn, tid)


def test_finalize_child_of_running_parent_held_after_completion(kanban_home):
    """Worker spawns a push child while its own card is running; holding only
    fires once the parent completes and recompute_ready would promote it."""
    with kbc.connect() as conn:
        parent = kb.create_task(conn, title="fix bug", body="x", assignee="default")
        child = kb.create_task(
            conn,
            title="push fix to origin",
            body="finalize step",
            assignee="github",
            parents=[parent],
            creator_task_id=parent,
        )
        assert kb.get_task(conn, child).status == "todo"
        assert kb.complete_task(conn, parent, result="fixed", summary="fixed", fire_lifecycle_hook=False)
        assert kb.get_task(conn, child).status == "todo"
        assert "finalize_hold" in _events(conn, child)


def test_decompose_children_of_completed_lineage_finalize_hold(kanban_home):
    """Dispatcher auto-decompose of a triage root whose lineage chains off a
    completed card must not auto-ready its push/merge children."""
    with kbc.connect() as conn:
        done_root = _done(conn, title="completed ancestor")
        triage_id = kb.create_task(
            conn,
            title="follow-up release",
            body="raw idea",
            assignee=None,
            creator_task_id=done_root,
            triage=True,
        )
        assert kb.get_task(conn, triage_id).status == "triage"

        children = decompose_triage_task(
            conn,
            triage_id,
            root_assignee="orchestrator",
            children=[
                {"title": "investigate", "body": "look", "assignee": "default", "parents": []},
                {"title": "push to origin", "body": "merge and release", "assignee": "github", "parents": []},
            ],
            author="auto-decomposer",
        )
        assert children is not None
        assert kb.get_task(conn, children[0]).status == "ready"
        held = kb.get_task(conn, children[1])
        assert held.status == "todo"
        assert "finalize_hold" in _events(conn, children[1])


def test_scheduled_card_completed_manually_auto_archives(kanban_home):
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="release tomorrow", body="x", assignee="github")
        assert kbs.schedule_task(
            conn, tid, reason="wait", until="2030-01-01T00:00:00+08:00",
        )
        assert kb.get_task(conn, tid).status == "scheduled"

        assert kb.complete_task(
            conn, tid, result="done early by operator", summary="done early",
            fire_lifecycle_hook=False,
        )
        task = kb.get_task(conn, tid)
        assert task.status == "archived"
        kinds = _events(conn, tid)
        assert "completed" in kinds
        assert "scheduled_auto_archive" in kinds
        assert "archived" in kinds


def test_woken_scheduled_card_completed_also_auto_archives(kanban_home):
    """Card parked then woken by its deadline still carries the scheduled
    marker; completing it auto-archives."""
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="wake later", body="x", assignee="default")
        assert kbs.schedule_task(conn, tid, reason="wait", until="2020-01-01T00:00:00+08:00")
        kb.recompute_ready(conn)
        assert kb.get_task(conn, tid).status in ("ready", "todo")
        assert kb.complete_task(
            conn, tid, result="finished", summary="finished", fire_lifecycle_hook=False,
        )
        assert kb.get_task(conn, tid).status == "archived"
        assert "scheduled_auto_archive" in _events(conn, tid)


def test_regular_task_completion_not_archived(kanban_home):
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="normal", body="x", assignee="default")
        assert kb.complete_task(conn, tid, result="ok", summary="ok", fire_lifecycle_hook=False)
        assert kb.get_task(conn, tid).status == "done"
        assert "scheduled_auto_archive" not in _events(conn, tid)


def test_wake_does_not_auto_ready_finalize_successor(kanban_home):
    with kbc.connect() as conn:
        done_root = _done(conn)
        tid = kb.create_task(
            conn,
            title="merge and push late",
            body="scheduled finalize",
            assignee="github",
            creator_task_id=done_root,
        )
        assert kb.get_task(conn, tid).status == "todo"
        assert kbs.schedule_task(conn, tid, reason="wait", until="2020-01-01T00:00:00+08:00")
        kb.recompute_ready(conn)
        assert kb.get_task(conn, tid).status == "todo"
        assert kb.get_task(conn, tid).scheduled_until is None
