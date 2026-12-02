"""Demo call history, so the call list shows badges: voicemails, missed calls, callbacks, finished calls,
and a heads-up about how the last conversation went. Every demo row is signed by DEMO_NURSE, so it is
easy to remove.

Usage:
  python -m next_step.seed_demo            # replace the demo rows
  python -m next_step.seed_demo --remove   # remove them
"""
from __future__ import annotations

import sys
import uuid
from datetime import datetime, timedelta

from next_step import model, warehouse
from next_step.db import CALLBACK_DDL, connect

DEMO_NURSE = "Clara Barton (demo)"

# (position on the call list, days ago, outcome, demeanor, outcome note, demeanor note)
CALLS = [
    (2, 2, "Left voicemail", None, "Left voicemail with callback number", None),
    (2, 1, "Left voicemail", None, "Left voicemail with callback number", None),
    (4, 1, "No answer", None, "Rang with no voicemail", None),
    (6, 0, "Reached member", "Warm and cooperative", "Spoke with member; Follow-up visit booked", "Prefers morning calls"),
    (9, 0, "Wrong or disconnected number", None, "Number disconnected; Need updated contact info", None),
    (11, 3, "Member declined to talk", "Upset or angry", "Busy, asked to call another time",
     "Wants a family member on the line"),
]
CALLBACKS = [(4, timedelta(hours=3)), (13, timedelta(days=1))]   # (position, from now)


def remove() -> None:
    with connect() as conn:
        conn.execute(CALLBACK_DDL)
        conn.execute("delete from feedback where nurse = ?", [DEMO_NURSE])
        conn.execute("delete from callback where nurse = ?", [DEMO_NURSE])


def seed() -> None:
    remove()
    work = model.worklist(model.load(), warehouse.discharges())
    pick = work.iloc
    now = datetime.now()
    with connect() as conn:
        for pos, days, outcome, demeanor, note, demeanor_note in CALLS:
            d = pick[pos - 1]
            conn.execute("""insert into feedback (claim_id, member_id, outcome, outcome_note, demeanor, demeanor_note,
                                                  reached, nurse, call_id, call_seconds, recorded_at)
                            values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                         [d["claim_id"], d["member_id"], outcome, note, demeanor, demeanor_note,
                          outcome == "Reached member", DEMO_NURSE, str(uuid.uuid4()),
                          420 if demeanor else 40, now - timedelta(days=days, hours=1)])
        for pos, later in CALLBACKS:
            conn.execute("insert into callback (claim_id, callback_at, nurse) values (?, ?, ?)",
                         [pick[pos - 1]["claim_id"], now + later, DEMO_NURSE])
    print(f"Seeded {len(CALLS)} demo calls and {len(CALLBACKS)} callbacks, signed {DEMO_NURSE}")


if __name__ == "__main__":
    remove() if "--remove" in sys.argv else seed()
