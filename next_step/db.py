"""The app's database: one DuckDB file, next_step/data/next_step.duckdb.

  dw          a snapshot of the warehouse tables, copied by next_step/build_db.py
  feedback    one row per nurse answer, never updated or deleted
"""
from __future__ import annotations

import os

import duckdb
import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = yaml.safe_load(open(os.path.join(HERE, "config.yaml")))
DB_PATH = os.environ.get("NEXT_STEP_DUCKDB", os.path.join(HERE, "data", "next_step.duckdb"))

FEEDBACK_DDL = """
create sequence if not exists feedback_id_seq;
create table if not exists feedback (
    feedback_id   bigint primary key default nextval('feedback_id_seq'),
    claim_id      varchar     not null,      -- the discharge (inpatient claim)
    member_id     varchar     not null,
    step          varchar,                   -- the next step the agent drafted, as the nurse left it
    action        varchar     check (action in ('approve', 'edit', 'reject')),  -- decided before the call
    reason        varchar,                   -- why the nurse dropped the step
    note          varchar,                   -- free text about this step
    outcome       varchar,                   -- after the call: reached, left voicemail, no answer, ...
    outcome_note  varchar,                   -- free text about the call
    reached       boolean,                   -- outcome = reached the member
    done          boolean,                   -- after the call: was this step done? null if not reached
    call_needed   boolean,                   -- the nurse's label for the model. null if not reached: no label
    needed_note   varchar,                   -- free text: why the call was or was not needed
    nurse         varchar,
    recorded_at   timestamptz not null default current_timestamp
);
"""


def connect(path: str = DB_PATH) -> duckdb.DuckDBPyConnection:
    if not os.path.exists(path):
        raise FileNotFoundError(f"{path} not found. Build it with: python -m next_step.build_db")
    return duckdb.connect(path)


def rows(sql: str, params=None) -> list[dict]:
    """Run a query and return each row as a dict."""
    with connect() as conn:
        cur = conn.execute(sql, params)
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]
