"""Draft next steps ahead of the shift, for the riskiest recent discharges, and save them to JSON.

Drafting takes the agent about a minute per member, so the nurse should not wait for it. Run this
after the model is trained or retrained. The app only loads the file; it never calls the agent to draft.

Only the top `predraft_size` discharges (config.yaml) are drafted. Members already drafted are kept,
and drafts for members who fell out of the top are dropped. Use --force to redraft everyone.

Usage:
  python -m next_step.predraft            # draft what is missing -> next_step/data/drafts.json
  python -m next_step.predraft --force    # redraft all of them
"""
from __future__ import annotations

import argparse
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pandas as pd

from next_step import model, warehouse
from next_step.agent import draft_steps
from next_step.db import CONFIG, HERE

DRAFTS_PATH = os.path.join(HERE, "data", "drafts.json")
WORKERS = 5


def load() -> dict:
    """{claim_id: {"drafted_at", "model", "risk", "steps"}}, or {} if nothing is drafted yet."""
    return json.load(open(DRAFTS_PATH)) if os.path.exists(DRAFTS_PATH) else {}


def draft_one(row: pd.Series) -> tuple[str, dict] | None:
    """Draft one member. A failure is reported and skipped so the rest still finish."""
    discharge = {**row[["claim_id", "member_id", "reason_for_stay", "discharge_date"]].to_dict(), "risk": float(row["risk"])}
    try:
        steps = draft_steps(discharge)
    except Exception as e:
        print(f"  FAILED {row['claim_id']}: {e}")
        return None
    print(f"  drafted {row['claim_id']}: {len(steps)} steps")
    return row["claim_id"], {"drafted_at": datetime.now().isoformat(timespec="seconds"),
                             "model": CONFIG["agent"]["model"], "risk": discharge["risk"], "steps": steps}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--force", action="store_true", help="redraft everyone, even members already drafted")
    args = parser.parse_args()

    trained = model.load()
    if trained is None:
        raise SystemExit("Train the model first: python -m next_step.model")
    top = model.worklist(trained, warehouse.discharges(), CONFIG["predraft_size"])
    saved = {} if args.force else load()
    todo = [row for _, row in top.iterrows() if row["claim_id"] not in saved]
    print(f"{len(top)} members in the top {CONFIG['predraft_size']}, {len(todo)} to draft")

    with ThreadPoolExecutor(WORKERS) as pool:
        saved.update(r for r in pool.map(draft_one, todo) if r)

    drafts = {cid: saved[cid] for cid in top["claim_id"] if cid in saved}   # top order, fallen-out members dropped
    with open(DRAFTS_PATH, "w") as f:
        json.dump(drafts, f, indent=2)
    print(f"Wrote {len(drafts)} drafts to {DRAFTS_PATH}")


if __name__ == "__main__":
    main()
