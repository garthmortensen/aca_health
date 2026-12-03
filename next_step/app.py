"""The transitional care nurse's page.

  1. Call list    recent discharges, riskiest first (next_step/model.py)
  2. Next steps   AI-drafted ahead of time (next_step/predraft.py, saved in data/drafts.json) and
                  loaded here for the nurse to review. The agent graph pauses for the nurse (agent.py)
  3. Call prep    the AI draft is a checklist: edit a step or untick it to drop it. No form
  4. Call results how the call went (reached, voicemail, no answer...), which steps were done,
                  why steps were dropped, notes, and whether the call was needed. What is asked
                  depends on the outcome. Submit resumes the agent and appends to the feedback table
  5. Model tab    how well the model performs on discharges it never trained on, and a button
                  to retrain it with the nurse's answers

Run from the repo root:
  streamlit run next_step/app.py
"""
import os
import sys
import time
import uuid
from datetime import datetime, timedelta

import pandas as pd
import streamlit as st

# Streamlit adds next_step/ to the import path, not the repo root, so add the root
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from next_step import agent, model, predraft, warehouse  # noqa: E402
from next_step.db import CONFIG, connect, rows  # noqa: E402

# Risk cell colors, lowest to highest. Translucent, so they read in light and dark mode (same tints as pbm)
RISK_COLORS = [(60, 160, 90), (217, 164, 6), (200, 70, 70)]  # green, yellow, red
NURSE = "Florence Nightingale"   # the signed-in nurse. There is no login in this prototype
REACHED = "Reached member"
DECLINED = "Member declined to talk"
OUTCOMES = [REACHED, "Left voicemail", "No answer", "Wrong or disconnected number", DECLINED]
SPOKE = {REACHED, DECLINED}   # someone spoke to the nurse, so there is a conversation to describe
# Every keyboard shortcut, in one place: the buttons use the keys, the Shortcuts page lists them
SHORTCUTS = {"call": "Alt+S", "tab_next": "Alt+N", "tab_prev": "Alt+P", "submit": "Ctrl+Enter",
             "member_next": "Alt+Shift+N", "member_prev": "Alt+Shift+P"}
WRONG = "Wrong or disconnected number"
FINAL = {REACHED, DECLINED, WRONG}   # the call is finished. Voicemails and missed calls stay on the list to retry
# One-click phrases for the notes, by outcome, so the nurse types less
OUTCOME_CHIPS = {
    REACHED: ["Spoke with member", "Spoke with caregiver", "Follow-up visit booked", "Medications reviewed"],
    "Left voicemail": ["Left voicemail with callback number", "Voicemail box full"],
    "No answer": ["Rang with no voicemail", "Line busy"],
    WRONG: ["Number disconnected", "Wrong person answered", "Need updated contact info"],
    DECLINED: ["Busy, asked to call another time", "Asked not to be called again"],
}
NEXT_TIME_CHIPS = ["Prefers morning calls", "Prefers afternoon calls", "Wants a family member on the line",
                   "Speak slowly and clearly", "Prefers a language other than English"]
# How the conversation went, in behavior words rather than labels for the person
DEMEANORS = ["Warm and cooperative", "Neutral", "Guarded or frustrated", "Upset or angry"]
# Reasons the nurse can pick under "Was this call needed?", by answer
NEEDED_REASONS = {
    "Yes": ["Medication problem found or fixed", "Follow-up visit was not booked", "Member had symptoms or concerns",
            "Member did not understand discharge instructions", "Social need found (food, transport, housing)",
            "Member needed help getting care or equipment", "Other"],
    "No": ["Member was already doing well", "Follow-up was already arranged", "Another team had already contacted them",
           "Member did not want or need help", "Routine, low-risk stay", "Other"],
}
# What each answer to "Was this call needed?" does downstream. Shown to the nurse as they choose.
NEEDED_IMPACT = {
    "Yes": "**Saved as a label for the model.** When the model is retrained, this member's profile counts as "
           "a case worth calling, so similar members rank higher on future call lists.",
    "No": "**Saved as a label for the model.** When the model is retrained, this member's profile counts as "
          "lower risk, so similar members rank lower on future call lists and are called later. Nobody is denied "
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
    top = model.worklist(m, discharges())
    return top.assign(why=[", ".join(model.why(m, row)) for _, row in top.iterrows()],
                      rank=range(1, len(top) + 1))            # #1 is the riskiest. Fixed for the day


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
    call_id = str(uuid.uuid4())
    with connect() as conn:
        for a in answers:
            conn.execute("""insert into feedback (claim_id, member_id, step, action, reason, note, outcome, outcome_note,
                                                   demeanor, demeanor_note, reached, done, call_needed, needed_reasons, needed_note,
                                                   nurse, call_id, call_seconds)
                            values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                         [d["claim_id"], d["member_id"], a["step"], a["action"], a["reason"], a["note"],
                          call["outcome"], call["outcome_note"], call["demeanor"], call["demeanor_note"],
                          call["outcome"] == REACHED, a["done"], call["call_needed"], call["needed_reasons"], call["needed_note"],
                          nurse, call_id, call.get("call_seconds")])


def over_time() -> None:
    """Each retrain on the same held-out discharges, with and without the nurses' labels."""
    st.subheader("Performance over time, given nurse feedback")
    runs = model.run_history()
    if runs.empty:
        st.caption("No retrains recorded yet. Retrain below to record the first run.")
        return
    st.caption("Every retrain is scored on the same held-out discharges, against warehouse readmissions. "
               "The baseline is trained on readmissions only. If the nurse-feedback line falls below it, "
               "the labels are pulling the model away from predicting readmissions: either the nurses see "
               "something readmissions do not, or the labels are noisy. A person decides which.")
    runs = runs.assign(run=range(1, len(runs) + 1)).set_index("run")
    auc, precision = st.columns(2)
    auc.line_chart(runs[["auc", "baseline_auc"]].rename(columns={"auc": "With nurse feedback", "baseline_auc": "Readmissions only"}),
                   y_label="AUC")
    precision.line_chart(runs[["precision_at_k", "baseline_precision_at_k"]]
                         .rename(columns={"precision_at_k": "With nurse feedback", "baseline_precision_at_k": "Readmissions only"}),
                         y_label=f"Precision@{model.K}")
    st.dataframe(runs[["trained_at", "nurse_labels", "needed_rate", "auc", "baseline_auc", "precision_at_k", "baseline_precision_at_k"]],
                 width="stretch", column_config={
                     "trained_at": st.column_config.DatetimeColumn("Trained", format="YYYY-MM-DD HH:mm"),
                     "nurse_labels": "Nurse labels", "needed_rate": st.column_config.NumberColumn("Said needed", format="percent"),
                     "auc": st.column_config.NumberColumn("AUC", format="%.3f"),
                     "baseline_auc": st.column_config.NumberColumn("AUC, no feedback", format="%.3f"),
                     "precision_at_k": st.column_config.NumberColumn(f"Precision@{model.K}", format="percent"),
                     "baseline_precision_at_k": st.column_config.NumberColumn(f"Precision@{model.K}, no feedback", format="percent")})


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

    over_time()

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


def last_contact(member_id: str) -> str | None:
    """A heads-up for the next nurse: the most recent call to this member, if one was recorded."""
    found = rows("""select recorded_at::date as day, outcome, demeanor, demeanor_note, outcome_note, nurse
                    from feedback where member_id = $id and outcome is not null
                    order by recorded_at desc limit 1""", {"id": member_id})
    if not found:
        return None
    c = found[0]
    text = f"**Last contact, {c['day']}** (by {c['nurse']}): {c['outcome'].lower()}."
    if c["demeanor"]:
        text += f" The member came across as {c['demeanor'].lower()}."
    for note in (c["demeanor_note"], c["outcome_note"]):
        if note:
            text += f" {note[0].upper() + note[1:]}."
    return text


def best_time(member_id: str) -> str | None:
    """When the member prefers to be called, from the notes nurses left last time."""
    found = rows("""select demeanor_note from feedback where member_id = $id and demeanor_note ilike '%prefers%'
                    order by recorded_at desc limit 1""", {"id": member_id})
    return found[0]["demeanor_note"] if found else None


def call_timer(key: str) -> None:
    """Start and end the call. The talk time is saved with the call results."""
    start, end = f"call_start_{key}", f"call_end_{key}"
    ss = st.session_state
    if start not in ss:
        if st.button("Start call", icon=":material/call:", key=f"start_{key}", shortcut=SHORTCUTS["call"], width="stretch",
                     help=f"Starts the call timer. Shortcut: {SHORTCUTS['call']}"):
            ss[start] = time.time()
            st.rerun()
        return
    seconds = int(ss.get(end, time.time()) - ss[start])
    label = f"{'Call ended' if end in ss else 'On call'} · {seconds // 60:02d}:{seconds % 60:02d}"
    if end in ss:
        st.button(label, key=f"ended_{key}", disabled=True, width="stretch")
    elif st.button(f"End call · {label}", icon=":material/call_end:", type="primary", key=f"end_{key}",
                   shortcut=SHORTCUTS["call"], width="stretch", help=f"Stops the call timer. Shortcut: {SHORTCUTS['call']}"):
        ss[end] = time.time()
        st.rerun()


@st.fragment(run_every=1)
def live_timer(key: str) -> None:
    """Redraws the timer every second without rerunning the rest of the page."""
    call_timer(key)


def timed_minutes(key: str) -> int | None:
    """Whole minutes on the call timer once the call has ended, for the nurse to confirm. At least 1."""
    ss = st.session_state
    if f"call_start_{key}" in ss and f"call_end_{key}" in ss:
        return max(1, round((ss[f"call_end_{key}"] - ss[f"call_start_{key}"]) / 60))
    return None


def call_time_section(key: str, call: dict) -> None:
    """How long the call took. Filled from the timer if it was used; otherwise the nurse enters it."""
    timed = timed_minutes(key)
    minutes = st.number_input("Call length (minutes)", min_value=0, max_value=240, value=timed, step=1,
                              key=f"minutes_{key}_{timed}", placeholder="Enter the minutes on the call",
                              help="Filled in from the call timer. Change it if the timer was off." if timed else None)
    st.caption("Saved with the call, for workload reporting. It is never used to rank members or train the model.")
    call["call_seconds"] = None if minutes is None else int(minutes) * 60


def member_header(d: pd.Series) -> None:
    """Who the nurse is calling, how to reach them, and the call timer."""
    with st.container(border=True):
        name, phone, discharged, stay, risk = st.columns([2, 2, 1, 3, 1])
        name.metric("Member", f"#{d['rank']} {d['member_name']}")
        with phone:
            st.markdown(f"**Phone**  \n### [{d['phone']}](tel:{''.join(c for c in str(d['phone']) if c.isdigit())})")
            if best := best_time(d["member_id"]):
                st.caption(f"Best time: {best}")
        discharged.metric("Discharged", d["discharge_date"])
        stay.metric("Reason for stay", d["reason_for_stay"])
        risk.metric("Modeled risk", f"{d['risk']:.1%}")
        live_timer(d["claim_id"])


def prep_notices(d: pd.Series, saved: dict) -> None:
    """The AI disclaimer and the last contact with this member."""
    st.info(f"**AI-generated, for your review.** An AI model ({saved['model']}) drafted these next steps on "
            f"{saved['drafted_at'][:10]} from this member's claims and pharmacy fills. It can be wrong or miss "
            "context. You decide: edit a step, or untick it to drop it. Nothing reaches the member unless you act on it.",
            icon=":material/smart_toy:")
    if contact := last_contact(d["member_id"]):
        st.info(contact, icon=":material/history:")


def checklist(d: pd.Series, draft: list[dict]) -> list[dict]:
    """Call prep: the draft as a checklist. Edit the text, untick to drop. Nothing to submit."""
    plan = []
    for i, s in enumerate(draft):
        key = f"{d['claim_id']}_{i}"
        keep_col, text_col = st.columns([1, 20])
        keep = keep_col.checkbox("Keep", True, key=f"keep_{key}", label_visibility="collapsed")
        text = text_col.text_area("Step", s["step"], key=f"text_{key}", label_visibility="collapsed")
        text_col.caption(f"{s['reason']}  \nEvidence: {s['evidence']}")
        plan.append({"original": s["step"], "step": text, "keep": keep})
    return plan


def notes(label: str, chips: list[str], key: str, placeholder: str = "") -> str | None:
    """One-click phrases plus a free-text box. Saved together, separated by semicolons."""
    picked = st.pills(label, chips, selection_mode="multi", key=f"{key}_chips")
    typed = st.text_input("Anything else (optional)", key=key, placeholder=placeholder)
    return "; ".join(picked + ([typed] if typed else [])) or None


def outcome_section(key: str, plan: list[dict]) -> dict:
    """How the call went, with the kept steps pinned alongside so the nurse need not flip back to prep."""
    form, pinned = st.columns([3, 2])
    with pinned.container(border=True):
        st.markdown("**Steps to cover on this call**")
        for p in plan:
            if p["keep"]:
                st.markdown(f"- {p['step']}")
    with form:
        outcome = st.radio("How did the call go?", OUTCOMES, index=None, key=f"outcome_{key}")
        note = notes("Notes on the call (optional)", OUTCOME_CHIPS.get(outcome, []), f"outcome_note_{key}") if outcome else None
    return {"outcome": outcome, "outcome_note": note, "demeanor": None, "demeanor_note": None}


def demeanor_section(key: str, call: dict) -> None:
    """How the conversation went. Asked only when someone spoke to the nurse."""
    if call["outcome"] not in SPOKE:
        return
    call["demeanor"] = st.radio("How did the conversation go? (optional)", DEMEANORS, index=None, horizontal=True,
                                key=f"demeanor_{key}")
    st.caption("Describe how the conversation went, not who the person is. It helps the next nurse prepare. "
               "It is never used to rank members or decide care, and it is part of the member's record.")
    call["demeanor_note"] = notes("What would help next time? (optional)", NEXT_TIME_CHIPS, f"demeanor_note_{key}")


def steps_section(key: str, plan: list[dict], reached: bool) -> list[dict]:
    """What happened to each step: done or not for kept steps, why for dropped ones. One box per step."""
    if not reached:
        st.info("The member was not reached, so no step was attempted. You can skip this tab.")
    st.caption(STEP_IMPACT)
    if reached and st.button("Mark all kept steps done", key=f"all_done_{key}"):
        for i, p in enumerate(plan):
            if p["keep"]:
                st.session_state[f"done_{key}_{i}"] = True
    answers = []
    for i, p in enumerate(plan):
        k = f"{key}_{i}"
        with st.container(border=True):
            if p["keep"]:
                done = st.checkbox(f"Done: {p['step']}", key=f"done_{k}") if reached else None
                if not reached:
                    st.markdown(f":gray[Not attempted:] {p['step']}")
                action, reason = ("edit" if p["step"] != p["original"] else "approve"), None
            else:
                st.markdown(f":gray[Dropped:] ~~{p['original']}~~")
                reason = st.selectbox("Why was this dropped?", [""] + DROP_REASONS, key=f"why_{k}") or None
                done, action = None, "reject"
            note = st.text_input("Notes (optional)", key=f"note_{k}")
        answers.append({"step": p["step"], "action": action, "reason": reason, "done": done, "note": note or None})
    return answers


def needed_section(key: str, outcome: str | None) -> dict:
    """Was this call needed? The label the model learns from, asked only when the member was reached."""
    out = {"call_needed": None, "needed_reasons": None, "needed_note": None}
    if outcome is None:
        st.warning("Pick how the call went on **2 · Call outcome** first.")
        return out
    if outcome != REACHED:
        st.info(NEEDED_IMPACT[None])
        return out
    choice = st.radio("Was this call needed?", ["Yes", "No"], index=None, horizontal=True, key=f"needed_{key}")
    if choice:
        out["call_needed"] = choice == "Yes"
        out["needed_reasons"] = st.multiselect("Why? (optional)", NEEDED_REASONS[choice], key=f"needed_reasons_{key}_{choice}") or None
        st.caption("Reasons are saved for review. Only Yes or No is used to train the model.")
        out["needed_note"] = st.text_input("Anything else? (optional)", key=f"needed_note_{key}") or None
    st.info(NEEDED_IMPACT[choice])
    return out


# ---- The guided tabs. A tab's name gets a check mark once its required answers are in.

TABS = ["1 · Prep", "2 · Call outcome", "3 · Steps", "4 · Wrap up"]


def tab_done(key: str) -> list[bool]:
    """Which tabs are complete, from the answers given so far (read from session state)."""
    ss = st.session_state
    outcome = ss.get(f"outcome_{key}")
    seen = ss.get(f"seen_{key}", 0)                       # the furthest tab the nurse has opened
    return [seen > 0,
            outcome is not None,
            outcome is not None and (outcome != REACHED or seen > 2),
            outcome is not None and (outcome != REACHED or ss.get(f"needed_{key}") is not None)]


def go(key: str, i: int) -> None:
    st.session_state[f"tabs_{key}"] = TABS[i]


def tab_buttons(key: str, i: int, current: int, skip_steps: bool, ready: bool) -> bool:
    """Previous and Next at the bottom of tab i; Submit on the last. Shortcuts work on the open tab only."""
    keys = i == current
    back, forward = st.columns(2)
    if i > 0:
        to = 1 if skip_steps and i == 3 else i - 1
        back.button(f"← {TABS[to]}", key=f"prev_{key}_{i}", on_click=go, args=(key, to), width="stretch",
                    shortcut=SHORTCUTS["tab_prev"] if keys else None, help=f"Shortcut: {SHORTCUTS['tab_prev']}")
    if i < len(TABS) - 1:
        to = 3 if skip_steps and i == 1 else i + 1
        forward.button(f"{TABS[to]} →", key=f"next_{key}_{i}", on_click=go, args=(key, to), type="primary", width="stretch",
                       shortcut=SHORTCUTS["tab_next"] if keys else None, help=f"Shortcut: {SHORTCUTS['tab_next']}")
        return False
    return forward.button("Submit", type="primary", key=f"submit_{key}", width="stretch", disabled=not ready,
                          shortcut=SHORTCUTS["submit"] if keys and ready else None, help=f"Shortcut: {SHORTCUTS['submit']}")


def call_form(d: pd.Series, saved: dict, draft: list[dict]) -> None:
    """One stage at a time, in tabs. Each ends in Previous and Next; the last has Submit. When the member
    was not reached there are no steps to record, so Next skips straight from the call outcome to Wrap up."""
    key, ss = d["claim_id"], st.session_state
    tabs_key = f"tabs_{key}"
    current = next((i for i, t in enumerate(TABS) if ss.get(tabs_key, TABS[0]).startswith(t)), 0)
    ss[f"seen_{key}"] = max(ss.get(f"seen_{key}", 0), current)
    complete = tab_done(key)
    labels = [f"{t} ✓" if ok else t for t, ok in zip(TABS, complete)]
    ss[tabs_key] = labels[current]
    prep, outcome, steps, wrap = st.tabs(labels, key=tabs_key, on_change="rerun")

    with prep:
        prep_notices(d, saved)
        plan = checklist(d, draft)
        tab_buttons(key, 0, current, False, False)
    with outcome:
        call = outcome_section(key, plan)
    reached = call["outcome"] == REACHED
    skip = call["outcome"] is not None and not reached
    with outcome:
        tab_buttons(key, 1, current, skip, False)
    with steps:
        answers = steps_section(key, plan, reached)
        tab_buttons(key, 2, current, skip, False)
    with wrap:
        call_time_section(key, call)
        demeanor_section(key, call)
        call |= needed_section(key, call["outcome"])
        ready = call["outcome"] is not None and (not reached or call["call_needed"] is not None)
        st.caption(f"Submitting as {NURSE}" if ready else "Answer the questions above to submit.")
        if tab_buttons(key, 3, current, skip, ready):
            submit(d, answers, call)


def submit(d: pd.Series, answers: list[dict], call: dict) -> None:
    """Resume the agent, save the feedback with the talk time, and move on to the next member."""
    agent.finish(d["claim_id"], {"steps": answers, **call})
    save_feedback(d, answers, call, NURSE)
    st.session_state.toast = f"Saved the call to {d['member_name']}. Retrain the model from the Model tab to use it."
    work = worklist()
    status = call_status()
    nxt = next_claim(work, d["claim_id"], skipped(work, status))
    st.switch_page(PAGES["member"], query_params={"member": nxt}) if nxt else st.switch_page(PAGES["worklist"])


# ---- Call status: what has happened to each member on the list. Drives the badges and the order.

def call_status() -> dict:
    """Per discharge: attempts by outcome, a pending callback, and the member's last demeanor."""
    attempts = rows("""select claim_id, outcome, count(distinct coalesce(call_id, recorded_at::date::varchar)) as n
                       from feedback where outcome is not null group by all""")
    callbacks = rows("""select claim_id, callback_at from callback
                        qualify row_number() over (partition by claim_id order by recorded_at desc) = 1""")
    demeanor = rows("""select member_id, demeanor from feedback where demeanor is not null
                       qualify row_number() over (partition by member_id order by recorded_at desc) = 1""")
    out = {"attempts": {}, "callback": {c["claim_id"]: c["callback_at"] for c in callbacks},
           "demeanor": {r["member_id"]: r["demeanor"] for r in demeanor}}
    for a in attempts:
        out["attempts"].setdefault(a["claim_id"], {})[a["outcome"]] = a["n"]
    return out


def done_claims(status: dict) -> set[str]:
    """Discharges whose call is finished: reached, declined or a wrong number. Voicemails and missed
    calls stay on the list to try again."""
    return {c for c, a in status["attempts"].items() if FINAL & set(a)}


def snoozed(status: dict) -> set[str]:
    """Discharges with a callback set for later."""
    now = datetime.now()
    return {c for c, at in status["callback"].items() if at > now}


def skipped(work: pd.DataFrame, status: dict) -> set[str]:
    return done_claims(status) | snoozed(status)


def badges(r: pd.Series, status: dict) -> str:
    """Small colored labels for the card: what happened so far, and what to expect."""
    out, tried = [], status["attempts"].get(r["claim_id"], {})
    if FINAL & set(tried):
        out.append(f":green-badge[:material/check: {next(iter(FINAL & set(tried)))}]")
    for outcome, label in [("Left voicemail", "Voicemail"), ("No answer", "No answer")]:
        if n := tried.get(outcome):
            out.append(f":blue-badge[{label} ×{n}]")
    if (at := status["callback"].get(r["claim_id"])) and at > datetime.now():
        out.append(f":violet-badge[:material/schedule: Callback {at:%a %-I:%M %p}]")
    if (dem := status["demeanor"].get(r["member_id"])) in DEMEANORS[2:]:
        out.append(f":orange-badge[Last call: {dem.lower()}]")
    return " ".join(out)


def progress(work: pd.DataFrame, done: set[str]) -> str:
    return f"{len(done & set(work['claim_id']))} of {len(work)} calls done"


def next_claim(work: pd.DataFrame, claim_id: str, skip: set[str], step: int = 1) -> str | None:
    """The nearest member still to call: down the list (step=1) or up it (step=-1), wrapping around."""
    order = list(work["claim_id"])[::step]
    i = order.index(claim_id)
    return next((c for c in order[i + 1:] + order[:i] if c not in skip), None)


# ---- Pages. The call list is the index; a member's call page is opened from it; the model has its own page.
# The member is carried in the URL (?member=<claim_id>), so a member's page can be bookmarked or shared.

def current_member(work: pd.DataFrame) -> pd.Series | None:
    found = work[work["claim_id"] == st.query_params.get("member")]
    return found.iloc[0] if len(found) else None


def member_detail(d: pd.Series) -> None:
    """The member's header and the guided call form."""
    member_header(d)
    saved = predraft.load().get(d["claim_id"])
    if not saved:
        st.warning(f"No next steps drafted for this member yet. Only the top {CONFIG['predraft_size']} are drafted "
                   "ahead of time. Run `python -m next_step.predraft`.")
        return
    if not agent.paused(d["claim_id"]):
        discharge = {**d[["claim_id", "member_id", "reason_for_stay", "discharge_date"]].to_dict(), "risk": float(d["risk"])}
        agent.start(discharge, saved["steps"])
    call_form(d, saved, agent.paused(d["claim_id"]).values["draft"])


def open_member(claim_id: str) -> None:
    st.switch_page(PAGES["member"], query_params={"member": claim_id})


def call_back_later(d: pd.Series, work: pd.DataFrame, status: dict) -> None:
    """Snooze this member: they drop to the bottom of the list until the callback time."""
    with st.popover("Call back later", icon=":material/schedule:", width="stretch"):
        now = datetime.now()
        tomorrow = (now + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
        choices = {"In 1 hour": now + timedelta(hours=1), "In 2 hours": now + timedelta(hours=2),
                   "Tomorrow 9 AM": tomorrow}
        pick = st.radio("When?", list(choices), key=f"cb_pick_{d['claim_id']}")
        if st.button("Save and go to next member", type="primary", key=f"cb_save_{d['claim_id']}"):
            with connect() as conn:
                conn.execute("insert into callback (claim_id, callback_at, nurse) values (?, ?, ?)",
                             [d["claim_id"], choices[pick], NURSE])
            st.session_state.toast = f"Will call {d['member_name']} back: {choices[pick]:%a %-I:%M %p}."
            nxt = next_claim(work, d["claim_id"], skipped(work, status) | {d["claim_id"]})
            open_member(nxt) if nxt else st.switch_page(PAGES["worklist"])


def member_nav(work: pd.DataFrame, d: pd.Series, status: dict) -> None:
    """Previous member, where this member is in the call list, call back later, and next member."""
    skip = skipped(work, status)
    back, where, later, forward = st.columns([2, 3, 2, 2], vertical_alignment="center")
    if (prev := next_claim(work, d["claim_id"], skip, -1)) and back.button(
            "← Previous member", width="stretch", shortcut=SHORTCUTS["member_prev"], help=f"Shortcut: {SHORTCUTS['member_prev']}"):
        open_member(prev)
    position = list(work["claim_id"]).index(d["claim_id"]) + 1
    where.markdown(f"<div style='text-align:center'>Member {position} of {len(work)} · "
                   f"{progress(work, done_claims(status))}</div>", unsafe_allow_html=True)
    with later:
        call_back_later(d, work, status)
    if (nxt := next_claim(work, d["claim_id"], skip)) and forward.button(
            "Next member →", width="stretch", shortcut=SHORTCUTS["member_next"], help=f"Shortcut: {SHORTCUTS['member_next']}"):
        open_member(nxt)


def card_worklist() -> None:
    """The call list: one card per member. Members with a callback set for later move to the bottom."""
    work, status = worklist(), call_status()
    done, later = done_claims(status), snoozed(status)
    st.subheader("Today's call list")
    st.progress(len(done & set(work["claim_id"])) / len(work), text=progress(work, done))
    colors = dict(zip(work["claim_id"], risk_background(work["risk"])))
    ordered = pd.concat([work[~work["claim_id"].isin(later)], work[work["claim_id"].isin(later)]])
    for _, r in ordered.iterrows():
        with st.container(border=True):
            who, risk, go_ = st.columns([6, 1, 1], vertical_alignment="center")
            mark = "✓ " if r["claim_id"] in done else ""
            who.markdown(f"**{mark}#{r['rank']} {r['member_name']}** · {r['discharge_date']} · {r['reason_for_stay']}  \n"
                         f"{badges(r, status)}  \n:gray[{r['why']}]")
            risk.markdown(f"<span style='{colors[r['claim_id']]};padding:4px 10px;border-radius:12px'>{r['risk']:.1%}</span>",
                          unsafe_allow_html=True)
            if go_.button("Open →", key=f"open_{r['claim_id']}", width="stretch"):
                open_member(r["claim_id"])


def card_member() -> None:
    work = worklist()
    d = current_member(work)
    if d is None:
        st.page_link(PAGES["worklist"], label="Pick a member from the call list")
        return
    member_nav(work, d, call_status())
    member_detail(d)


# The About page's flowchart. Colors mark who does each step: deterministic code, AI, the ML model, or the nurse
ABOUT_DOT = """
digraph {
  rankdir=LR; bgcolor="transparent"; nodesep=0.35; ranksep=0.45;
  node [shape=box style="rounded,filled" fontname="sans-serif" fontsize=11 fontcolor="white" color="#888888" penwidth=1];
  edge [color="#888888" fontname="sans-serif" fontsize=9 fontcolor="white"];

  subgraph cluster_night { label="Before the shift (batch)"; fontname="sans-serif"; fontsize=10; fontcolor="white"; color="#88888866"; style=dashed;
    wh   [label="Warehouse\nclaims, pharmacy, members" fillcolor="#7aa6d633"];
    feat [label="Features + readmission label\nplain SQL" fillcolor="#7aa6d633"];
    logit [label="Logistic regression\nranks discharges by risk" fillcolor="#e0a53a33"];
    list [label="Call list\n#1 to #25" fillcolor="#7aa6d633"];
    agent [label="AI agent (Claude)\nreads warehouse with tools,\ndrafts next steps + evidence" fillcolor="#9b7ad633"];
  }
  subgraph cluster_day { label="During the shift (the app)"; fontname="sans-serif"; fontsize=10; fontcolor="white"; color="#88888866"; style=dashed;
    nurse [label="Nurse reviews draft,\ncalls the member,\nrecords results" fillcolor="#5fae7a33"];
    fb [label="Feedback table\nwas the call needed?" fillcolor="#7aa6d633"];
  }
  retrain [label="Retrain\nnurse labels + readmissions,\nscored on held-out discharges" fillcolor="#e0a53a33"];

  wh -> feat -> logit -> list -> agent -> nurse -> fb;
  fb -> retrain [label="labels"];
  retrain -> logit [label="new model"];
  wh -> retrain [label="30-day readmissions" style=dashed];
}
"""


def about_page() -> None:
    """A mile-high view: what is deterministic, where AI acts, and how the model learns."""
    st.subheader("How it works")
    st.caption("Each box is colored by who does the work.")
    legend = st.columns(4)
    for col, (color, name, what) in zip(legend, [
            ("#7aa6d6", "Deterministic", "SQL and code. Same input, same output."),
            ("#e0a53a", "ML model", "Logistic regression, retrained from feedback."),
            ("#9b7ad6", "AI (generative)", "Drafts next steps. Recommends only."),
            ("#5fae7a", "Nurse", "Decides every step, labels every call.")]):
        col.markdown(f"<span style='color:{color};font-size:1.3rem'>■</span> **{name}**  \n:gray[{what}]",
                     unsafe_allow_html=True)
    st.graphviz_chart(ABOUT_DOT, width="stretch")

    st.markdown("""
**Deterministic.** The warehouse snapshot, the features, the readmission label, the call list order, the badges and
every saved answer are plain SQL and code. They can be audited and give the same result every time.

**The ML model ranks.** A logistic regression scores each recent discharge for 30-day readmission risk. The top 25
are the day's call list. It is explainable: each card shows the features that pushed the risk up.

**AI drafts.** Before the shift, a Claude agent reads each member's claims and pharmacy fills with three warehouse
tools and drafts up to five next steps, each with its reason and evidence. It runs once, ahead of time: the app
only loads the drafts, so nothing generative happens while the nurse works.

**The nurse decides.** The nurse edits or drops each step, makes the call, and records what happened. Nothing reaches
the member unless the nurse acts on it.

**The loop.** "Was this call needed?" becomes the model's label for that discharge, in place of the readmission.
Retraining refits the model on earlier discharges plus these labels, so similar members rank higher or lower on
future lists. Every retrain is scored on held-out discharges against real readmissions, never on nurse labels,
so the feedback can't make the model look better than it is. Step answers, notes and how the conversation went
never train the model.
""")


def shortcuts_page() -> None:
    """The keyboard shortcuts, for nurses to review and learn."""
    st.subheader("Keyboard shortcuts")
    st.caption("Keep your hands on the headset and the keyboard. Hover over any button to see its shortcut. "
               "Tab shortcuts work on the tab that is open.")
    k = SHORTCUTS
    st.table(pd.DataFrame([
        ("Start or end the call", k["call"], "Member page, starts and stops the call timer"),
        ("Next tab", k["tab_next"], "Prep, Call outcome, Steps. Skips Steps if the member was not reached"),
        ("Previous tab", k["tab_prev"], "Call outcome, Steps, Wrap up"),
        ("Submit the call", k["submit"], "Wrap up tab, once the required answers are in"),
        ("Next member", k["member_next"], "Member page, the next member still to call"),
        ("Previous member", k["member_prev"], "Member page, the previous member still to call"),
    ], columns=["Action", "Shortcut", "Where it works"]).set_index("Action"))


PAGES = {"worklist": st.Page(card_worklist, title="Call list", url_path="worklist", default=True),
         "member": st.Page(card_member, title="Member", url_path="member", visibility="hidden"),
         "model": st.Page(model_tab, title="Model", url_path="model"),
         "about": st.Page(about_page, title="About", url_path="about"),
         "shortcuts": st.Page(shortcuts_page, title="Shortcuts", url_path="shortcuts")}

# Bigger click targets: nurses often work with one hand on a headset
st.markdown("""<style>
  .stButton button, .stLinkButton a, .stPopover button { min-height: 3rem; font-size: 1.05rem; }
  .stRadio label, .stCheckbox label { font-size: 1.05rem; padding: 0.2rem 0; }
  .stRadio input, .stCheckbox input { transform: scale(1.3); }
</style>""", unsafe_allow_html=True)
st.title("Post-discharge next steps")
if msg := st.session_state.pop("toast", None):
    st.toast(msg, icon=":material/check_circle:")
st.navigation(list(PAGES.values()), position="top").run()
