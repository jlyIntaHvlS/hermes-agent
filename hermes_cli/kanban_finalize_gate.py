"""Machine gate for finalize-verb successor cards.

A card whose title/body asks for a push / merge / rebase / release / deploy
action must never auto-promote to ``ready`` when its parent/source card (or any
card in its lineage) is already ``done`` or ``archived``.  Such cards land in
``todo`` and wait for an explicit Hermes/operator confirmation
(``hermes kanban promote <id>``), so a completed or archived card can no longer
auto-decompose its way into an unauthorised push/merge/release successor.

Covered creation paths: ``kanban_db.create_task`` (worker ``kanban_create`` /
CLI create) and ``kanban_db_graph.decompose_triage_task`` + the dispatcher's
``recompute_ready`` promotion loop.  The rule is enforced wherever a card could
otherwise become ``ready`` automatically.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Iterable, Optional

# Finalize-class verbs (English families + the Chinese verbs workers write in
# cards: 推送/合并/变基/发布/部署/合入).  Lookarounds instead of ``\b`` so the
# English verbs are also matched next to CJK characters ("金店|定点ff推送",
# "rebase到" etc.).
_FINALIZE_RE = re.compile(
    r"(?<![A-Za-z])(?:"
    r"push(?:es|ed|ing)?|merge[sd]?|merging|rebase[sd]?|rebasing"
    r"|release[sd]?|releasing|deploy(?:s|ed|ing|ment)?|publish(?:es|ed|ing)?"
    r")(?![A-Za-z])"
    r"|推送|合并|变基|发布|部署|合入",
    re.IGNORECASE,
)

# Bounded lineage walk so a pathological board can never stall a create/promote.
_MAX_LINEAGE_NODES = 200


def is_finalize_text(title: Optional[str], body: Optional[str]) -> bool:
    """True when the card text names a push/merge/rebase/release/deploy action."""
    text = f"{title or ''}\n{body or ''}"
    return bool(_FINALIZE_RE.search(text))


def _lineage_creator(conn: sqlite3.Connection, task_id: str) -> Optional[str]:
    """Creator/root recorded on the task's ``created`` event, if any."""
    row = conn.execute(
        "SELECT payload FROM task_events WHERE task_id = ? AND kind = 'created' "
        "ORDER BY rowid LIMIT 1",
        (task_id,),
    ).fetchone()
    if row is None or not row["payload"]:
        return None
    try:
        import json

        payload = json.loads(row["payload"])
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    for key in ("creator_task_id", "from_decompose_of"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def completed_lineage_source(
    conn: sqlite3.Connection, seeds: Iterable[str],
) -> Optional[str]:
    """Return a ``done``/``archived`` card id reachable from ``seeds`` through
    dependency parents or creation lineage (creator / decompose root), or None.

    ``seeds`` are the card's own parents and creator — never the card itself
    (a new row does not exist yet when this runs pre-insert).
    """
    queue: list[str] = [s for s in dict.fromkeys(x for x in seeds if x)]
    seen: set[str] = set()
    while queue and len(seen) < _MAX_LINEAGE_NODES:
        task_id = queue.pop(0)
        if task_id in seen:
            continue
        seen.add(task_id)
        row = conn.execute(
            "SELECT status FROM tasks WHERE id = ?", (task_id,),
        ).fetchone()
        if row is None:
            continue
        if row["status"] in ("done", "archived"):
            return task_id
        parent_rows = conn.execute(
            "SELECT parent_id FROM task_links WHERE child_id = ?", (task_id,),
        ).fetchall()
        queue.extend(p["parent_id"] for p in parent_rows if p["parent_id"] not in seen)
        creator = _lineage_creator(conn, task_id)
        if creator and creator not in seen:
            queue.append(creator)
    return None


def finalize_hold_for_new_task(
    conn: sqlite3.Connection, *, title: Optional[str], body: Optional[str],
    parent_ids: Iterable[str] = (), creator_task_id: Optional[str] = None,
) -> Optional[str]:
    """Gate check for a card about to be inserted.

    Returns the completed/archived lineage card id when the new card must stay
    ``todo`` instead of ready, else None.
    """
    if not is_finalize_text(title, body):
        return None
    seeds = list(parent_ids)
    if creator_task_id:
        seeds.append(creator_task_id)
    if not seeds:
        return None
    return completed_lineage_source(conn, seeds)


def finalize_hold_source(conn: sqlite3.Connection, task_id: str) -> Optional[str]:
    """Gate check for an existing card that ``recompute_ready`` is about to
    promote.  Returns the completed/archived lineage card id, else None."""
    row = conn.execute(
        "SELECT title, body FROM tasks WHERE id = ?", (task_id,),
    ).fetchone()
    if row is None or not is_finalize_text(row["title"], row["body"]):
        return None
    seeds = [
        p["parent_id"]
        for p in conn.execute(
            "SELECT parent_id FROM task_links WHERE child_id = ?", (task_id,),
        ).fetchall()
    ]
    creator = _lineage_creator(conn, task_id)
    if creator:
        seeds.append(creator)
    if not seeds:
        return None
    return completed_lineage_source(conn, seeds)
