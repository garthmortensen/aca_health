"""The transitional care nurse's page.

  1. Worklist     recent discharges, riskiest first (next_step/model.py)
  2. Next steps   the agent drafts them from the warehouse and pauses (next_step/agent.py)
  3. Before call  the draft is a checklist: edit a step or untick it to drop it. No form
  4. After call   how the call went (reached, voicemail, no answer...), which steps were done,
                  why steps were dropped, notes, and whether the call was needed. What is asked
                  depends on the outcome. Submit resumes the agent and appends to the feedback table
  5. Model tab    how well the model performs on discharges it never trained on, and a button
                  to retrain it with the nurse's answers

Run from the repo root:
  streamlit run next_step/app.py
"""
import os
import sys

import pandas as pd
import streamlit as st

# Streamlit adds next_step/ to the import path, not the repo root, so add the root
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from next_step import agent, model, warehouse  # noqa: E402
from next_step.db import connect, rows  # noqa: E402

# Risk cell colors, lowest to highest. Translucent, so they read in light and dark mode (same tints as pbm)
RISK_COLORS = [(60, 160, 90), (217, 164, 6), (200, 70, 70)]  # green, yellow, red
REACHED = "Reached member"
OUTCOMES = [REACHED, "Left voicemail", "No answer", "Wrong or disconnected number", "Member declined to talk"]
# What each answer to "Was this call needed?" does downstream. Shown to the nurse as they choose.
NEEDED_IMPACT = {
    "Yes": "**Saved as a label for the model.** When the model is retrained, this member's profile counts as "
           "a case worth calling, so similar members rank higher on future worklists.",
    "No": "**Saved as a label for the model.** When the model is retrained, this member's profile counts as "
          "lower risk, so similar members rank lower on future worklists and are called later. Nobody is denied "
          "care: a nurse can still call anyone, and the model is always scored on actual readmissions.",
    None: "**No label is saved.** A voicemail or a missed call does not tell us whether the call was needed, "
          "so it cannot teach the model anything. The attempt is recorded for call-outcome reporting.",
}
STEP_IMPACT = ("Step answers do **not** change the model. They are saved so the agent's suggestions can be reviewed: "
               "steps that are often dropped show where the agent is weak.")
DROP_REASONS = ["Already done", "Member declined", "Not clinically appropriate", "Wrong or unsupported", "Other"]

st.set_page_config(page_title="Post-discharge next steps", layout="wide")


@st.cache_data
def discharges() -> pd.DataFrame:
    return warehouse.discharges()


@st.cache_data
def model_report() -> dict:
    return model.current_report()


@st.cache_resource
def current_model():
    return model.load() or (model.retrain() and model.load())


def worklist() -> pd.DataFrame:
    """Recent discharges, riskiest first, one nurse's day of calls."""
    m = current_model()
    _, recent = model.split(discharges())
    top = model.score(m, recent).head(model.K)
    return top.assign(why=[", ".join(model.why(m, row)) for _, row in top.iterrows()])


def risk_background(risks: pd.Series) -> list[str]:
    """Like Excel's color scale: the lowest risk on the list is green, the highest red, yellow between."""
    lo, hi = risks.min(), risks.max()
    out = []
    for r in risks:
        t = (r - lo) / (hi - lo) if hi > lo else 0.5          # 0 to 1 across the worklist
        a, b = (RISK_COLORS[0], RISK_COLORS[1]) if t < 0.5 else (RISK_COLORS[1], RISK_COLORS[2])
        u = t * 2 if t < 0.5 else (t - 0.5) * 2               # position between the two colors
        r_, g_, b_ = (round(x + (y - x) * u) for x, y in zip(a, b))
        out.append(f"background-color: rgba({r_}, {g_}, {b_}, 0.35)")
    return out


def save_feedback(d: pd.Series, answers: list[dict], call: dict, nurse: str) -> None:
    """One feedback row per drafted step. The call-level answers repeat on every row."""
    with connect() as conn:
        for a in answers:
            conn.execute("""insert into feedback (claim_id, member_id, step, action, reason, note, outcome, outcome_note,
                                                   reached, done, call_needed, needed_note, nurse)
                            values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                         [d["claim_id"], d["member_id"], a["step"], a["action"], a["reason"], a["note"],
                          call["outcome"], call["outcome_note"], call["outcome"] == REACHED, a["done"],
                          call["call_needed"], call["needed_note"], nurse])


def model_tab() -> None:
    """How well the logistic regression performs, measured on past discharges it did not train on."""
    r = model_report()
    st.caption(f"Scored on {r['members']:,} past discharges the model never trained on, "
               f"against warehouse readmissions. Not against nurse answers.")

    cols = st.columns(5)
    cols[0].metric(f"Precision@{model.K}", f"{r['precision_at_k']:.1%}",
                   help="Of each day's top calls, the share readmitted within 30 days. Averaged over weeks.")
    cols[1].metric("Base rate", f"{r['base_rate']:.1%}", help="Readmission rate across all these discharges: what calling at random achieves.")
    cols[2].metric("Lift", f"{r['lift']:.2f}x", help="Precision@k divided by the base rate. Above 1 beats calling at random.")
    cols[3].metric("AUC", f"{r['auc']:.3f}", help="Chance a readmitted member is ranked above one who was not. 0.5 is random, 1 is perfect.")
    n = rows("select count(distinct claim_id) as n from feedback where call_needed is not null")[0]["n"]
    cols[4].metric("Discharges labelled by nurses", n, help="Nurse answers to: was this call needed? Used the next time you retrain.")

    if r["lift"] <= 1:
        st.warning("The model does not beat calling at random on held-out discharges.")

    left, right = st.columns(2)
    with left:
        st.subheader("Calibration")
        st.caption("Predicted risk against the readmission rate that followed. Points on the diagonal mean the "
                   "model's percentages can be trusted.")
        st.scatter_chart(r["calibration"], x="predicted", y="actual", x_label="Predicted risk", y_label="Actual readmission rate")
        st.dataframe(r["calibration"], column_config={"predicted": st.column_config.NumberColumn(format="percent"),
                                                      "actual": st.column_config.NumberColumn(format="percent")},
                     width="stretch")
    with right:
        st.subheader("What drives the score")
        st.caption("Logistic regression coefficients on standardized features. Positive raises risk.")
        st.bar_chart(r["coefficients"], horizontal=True)

    st.subheader("Does it work equally well for every group?")
    st.caption("The top 10% by risk are flagged. A group whose readmissions are flagged less often than the others "
               "is being under-served by the ranking.")
    st.dataframe(r["by_group"], hide_index=True, width="stretch",
                 column_config={"readmission rate": st.column_config.NumberColumn(format="percent"),
                                "readmissions flagged": st.column_config.NumberColumn(format="percent")})

    st.divider()
    st.caption("Nurses label only the members the model ranked high, so retraining on their answers can look better "
               "without being better. That is why the numbers above come from warehouse readmissions.")
    if st.button("Retrain with nurse feedback"):
        model.retrain()
        current_model.clear()
        model_report.clear()
        st.rerun()


def checklist(d: pd.Series, draft: list[dict]) -> list[dict]:
    """Before the call: the draft as a checklist. Edit the text, untick to drop. Nothing to submit."""
    plan = []
    for i, s in enumerate(draft):
        key = f"{d['claim_id']}_{i}"
        keep_col, text_col = st.columns([1, 20])
        keep = keep_col.checkbox("Keep", True, key=f"keep_{key}", label_visibility="collapsed")
        text = text_col.text_area("Step", s["step"], key=f"text_{key}", label_visibility="collapsed")
        text_col.caption(f"{s['reason']}  \nEvidence: {s['evidence']}")
        plan.append({"original": s["step"], "step": text, "keep": keep})
    return plan


def after_call(d: pd.Series, plan: list[dict]) -> None:
    """After the call: how it went, what was done, was it needed. What you pick changes what is asked next."""
    key = d["claim_id"]
    outcome = st.radio("How did the call go?", OUTCOMES, horizontal=True, key=f"outcome_{key}")
    outcome_note = st.text_input("Notes on the call (optional)", key=f"outcome_note_{key}")
    reached = outcome == REACHED

    st.markdown("**Steps**")
    st.caption(STEP_IMPACT)
    answers = []
    for i, p in enumerate(plan):
        k = f"{key}_{i}"
        if p["keep"]:
            done = st.checkbox(f"Done: {p['step']}", key=f"done_{k}") if reached else None
            if not reached:
                st.markdown(f"Not attempted: {p['step']}")
            action, reason = ("edit" if p["step"] != p["original"] else "approve"), None
        else:
            reason = st.selectbox(f"Why was this dropped? {p['original']}", [""] + DROP_REASONS, key=f"why_{k}") or None
            done, action = None, "reject"
        note = st.text_input("Notes (optional)", key=f"note_{k}")
        answers.append({"step": p["step"], "action": action, "reason": reason, "done": done, "note": note or None})

    st.markdown("**Was this call needed?**")
    call_needed, needed_note = None, None
    if reached:
        choice = st.radio("Was this call needed?", ["Yes", "No"], index=None, horizontal=True,
                          key=f"needed_{key}", label_visibility="collapsed")
        if choice:
            call_needed = choice == "Yes"
            needed_note = st.text_input("Why? (optional)", key=f"needed_note_{key}") or None
        st.info(NEEDED_IMPACT[choice])
    else:
        st.info(NEEDED_IMPACT[None])

    nurse = st.text_input("Your name", key=f"nurse_{key}")
    if st.button("Submit", type="primary", key=f"submit_{key}"):
        if not nurse:
            st.error("Add your name before submitting.")
        elif reached and call_needed is None:
            st.error("Answer whether the call was needed. It is the label the model learns from.")
        else:
            call = {"outcome": outcome, "outcome_note": outcome_note or None, "call_needed": call_needed, "needed_note": needed_note}
            agent.finish(key, {"steps": answers, **call})
            save_feedback(d, answers, call, nurse)
            st.session_state.drafts.pop(key)
            st.success("Saved. Retrain the model from the Model tab to use it.")


def main() -> None:
    st.title("Post-discharge next steps")
    st.session_state.setdefault("drafts", {})
    nurse, performance = st.tabs(["Worklist", "Model"])
    with nurse:
        nurse_tab()
    with performance:
        model_tab()


def nurse_tab() -> None:
    st.subheader(f"Today's worklist: {model.K} riskiest recent discharges")
    work = worklist()
    table = (work[["member_name", "discharge_date", "reason_for_stay", "risk", "why"]]
             .style.apply(risk_background, subset=["risk"]).format({"risk": "{:.1%}"}))
    st.dataframe(table, column_config={"risk": "Modeled risk"}, hide_index=True, width="stretch")
    st.caption("Risk colors compare members on this list: green is the lowest risk here, red the highest.")

    labels = {f"{r.member_name} · {r.discharge_date} · {r.reason_for_stay}": i for i, r in work.iterrows()}
    d = work.loc[labels[st.selectbox("Member", labels)]]

    if d["claim_id"] not in st.session_state.drafts:
        st.subheader("Next steps")
        if st.button("Draft next steps", type="primary"):
            with st.spinner("The agent is reading the member's claims and medications..."):
                discharge = {**d[["claim_id", "member_id", "reason_for_stay"]].to_dict(),
                             "discharge_date": d["discharge_date"], "risk": float(d["risk"])}
                st.session_state.drafts[d["claim_id"]] = agent.start(discharge)
            st.rerun()
        return
    st.subheader("Before the call")
    st.caption("Edit a step, or untick it to drop it.")
    plan = checklist(d, st.session_state.drafts[d["claim_id"]])
    st.subheader("After the call")
    after_call(d, plan)


main()
