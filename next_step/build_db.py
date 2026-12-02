"""Build next_step/data/next_step.duckdb from the local Postgres warehouse.

Copies the members who had an inpatient stay, with their medical and pharmacy
claims, and creates the empty feedback table the nurse's answers go into.

Usage:
  python -m next_step.build_db
"""
from __future__ import annotations

import os

import duckdb

from next_step.db import CALLBACK_DDL, DB_PATH, FEEDBACK_DDL, RUN_DDL
from pbm.build_db import postgres_dsn

IP_MEMBERS = "member_id in (select member_id from pg.dw.fct_claim where channel = 'IP')"

TABLES = {
    # dw.dim_member has no phone number, so it comes from the staging members table
    "dim_member": f"""select m.member_id, m.first_name, m.last_name, s.phone, m.date_of_birth, m.gender, m.state,
                             m.ra_mm, m.wisconsin_area_deprivation_index
                      from pg.dw.dim_member m left join (select distinct on (member_id) member_id, phone from pg.staging.stg_members) s using (member_id)
                      where m.is_current and m.{IP_MEMBERS}""",
    "fct_claim": f"""select claim_id, member_id, claim_date, channel, diagnosis_code, ccsr_description,
                            ms_drg_description, provider_specialty, allowed_amount
                     from pg.dw.fct_claim where {IP_MEMBERS}""",
    "fct_pharmacy_claim": f"""select pharmacy_claim_id, member_id, fill_date, drug_name, generic_name, days_supply, is_paid
                              from pg.dw.fct_pharmacy_claim where {IP_MEMBERS}""",
}


def build(path: str = DB_PATH) -> None:
    if os.path.exists(path):
        os.remove(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = duckdb.connect(path)
    conn.execute("install postgres; load postgres")
    conn.execute(f"attach '{postgres_dsn()}' as pg (type postgres, read_only)")

    conn.execute("create schema dw")
    for name, sql in TABLES.items():
        conn.execute(f"create table dw.{name} as {sql}")
        print(f"dw.{name}: {conn.execute(f'select count(*) from dw.{name}').fetchone()[0]} rows")

    conn.execute(FEEDBACK_DDL)
    conn.execute(RUN_DDL)
    conn.execute(CALLBACK_DDL)
    conn.execute("detach pg")
    conn.close()
    print(f"Wrote {path}")


if __name__ == "__main__":
    build()
