"""The app's database: one DuckDB file, next_step/data/next_step.duckdb.

  dw          a snapshot of the warehouse tables, copied by next_step/build_db.py
  feedback    one row per nurse answer, never updated or deleted
  callback    when a nurse asked to call a member back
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
    demeanor      varchar,                   -- how the conversation went, when someone spoke to the nurse
    demeanor_note varchar,                   -- what would help the next nurse, e.g. "prefers mornings"
    reached       boolean,                   -- outcome = reached the member
    done          boolean,                   -- after the call: was this step done? null if not reached
    call_needed   boolean,                   -- the nurse's label for the model. null if not reached: no label
    needed_reasons varchar[],                 -- picked reasons the call was or was not needed
    needed_note   varchar,                   -- free text: anything else about why
    nurse         varchar,
    call_id       varchar,                   -- one submitted call; its step rows share it
    call_seconds  integer,                   -- talk time from the call timer, if it was started
    recorded_at   timestamptz not null default current_timestamp
);
"""

# "Call back later": the nurse snoozes a member until a time. The latest row per discharge wins.
CALLBACK_DDL = """
create table if not exists callback (
    claim_id      varchar     not null,
    callback_at   timestamp   not null,
    nurse         varchar,
    recorded_at   timestamptz not null default current_timestamp
);
"""

# One row per retrain, scored on the same held-out discharges every time. The baseline columns are a
# model trained without nurse labels, so the gap between the two is what the feedback did.
RUN_DDL = """
create sequence if not exists model_run_id_seq;
create table if not exists model_run (
    run_id                    bigint primary key default nextval('model_run_id_seq'),
    trained_at                timestamptz not null default current_timestamp,
    nurse_labels              integer,   -- discharges the nurses labelled, used in training
    needed_rate               double,    -- share of those the nurses said the call was needed
    auc                       double,
    precision_at_k            double,
    baseline_auc              double,    -- same, for a model trained on warehouse readmissions only
    baseline_precision_at_k   double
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
