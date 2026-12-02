"""Plain SQL against the warehouse snapshot. No AI. One function per question.

  discharges()             every inpatient stay, with model features and the readmission label
  member_profile(id)       who the member is
  recent_claims(id, date)  medical claims in the look-back window before a date
  recent_meds(id, date)    pharmacy fills in the look-back window before a date

Usage:
  python -m next_step.warehouse          # print a few discharges
"""
from __future__ import annotations

import pandas as pd

from next_step.db import CONFIG, connect, rows

DISCHARGES_SQL = """
select d.claim_id, d.member_id, strftime(d.claim_date, '%Y-%m-%d') as discharge_date,
       d.ms_drg_description as reason_for_stay, d.diagnosis_code, d.allowed_amount,
       m.first_name || ' ' || m.last_name as member_name, m.phone,
       date_diff('year', m.date_of_birth, d.claim_date) as age,
       m.ra_mm::double as risk_score,
       m.wisconsin_area_deprivation_index as deprivation_index,
       (select count(*) from dw.fct_claim c where c.member_id = d.member_id and c.channel = 'IP'
            and c.claim_date between d.claim_date - $history and d.claim_date - 1) as prior_ip_stays,
       (select count(*) from dw.fct_claim c where c.member_id = d.member_id
            and c.claim_date between d.claim_date - $history and d.claim_date - 1) as prior_claims,
       (select count(*) from dw.fct_pharmacy_claim p where p.member_id = d.member_id
            and p.fill_date between d.claim_date - $history and d.claim_date - 1) as rx_fills,
       exists (select 1 from dw.fct_claim c where c.member_id = d.member_id and c.channel = 'IP'
            and c.claim_date between d.claim_date + 1 and d.claim_date + $readmit) as readmitted
from dw.fct_claim d
join dw.dim_member m using (member_id)
where d.channel = 'IP'
"""


def discharges() -> pd.DataFrame:
    """Every inpatient stay, one row each."""
    params = {"history": CONFIG["history_days"], "readmit": CONFIG["readmit_days"]}
    with connect() as conn:
        return conn.execute(DISCHARGES_SQL, params).df()


def member_profile(member_id: str) -> dict:
    """Name, age, gender, state, risk score and deprivation index."""
    found = rows("""select member_id, first_name || ' ' || last_name as name, date_of_birth, gender, state,
                           ra_mm::double as risk_score, wisconsin_area_deprivation_index as deprivation_index
                    from dw.dim_member where member_id = $id""", {"id": member_id})
    return found[0] if found else {}


def recent_claims(member_id: str, before: str) -> list[dict]:
    """Medical claims in the look-back window before a date, newest first."""
    return rows("""select claim_date, channel, diagnosis_code, ccsr_description, ms_drg_description, provider_specialty
                   from dw.fct_claim
                   where member_id = $id and claim_date between $before::date - $days and $before::date
                   order by claim_date desc limit 40""",
                {"id": member_id, "before": before, "days": CONFIG["history_days"]})


def recent_meds(member_id: str, before: str) -> list[dict]:
    """Pharmacy fills in the look-back window before a date, newest first."""
    return rows("""select fill_date, drug_name, generic_name, days_supply, is_paid
                   from dw.fct_pharmacy_claim
                   where member_id = $id and fill_date between $before::date - $days and $before::date
                   order by fill_date desc limit 40""",
                {"id": member_id, "before": before, "days": CONFIG["history_days"]})


if __name__ == "__main__":
    df = discharges()
    print(df.head())
    print(f"\n{len(df)} discharges, readmission rate {df['readmitted'].mean():.1%}")
