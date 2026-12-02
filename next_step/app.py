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
                                                   demeanor, demeanor_note, reached, done, call_needed, needed_reasons, needed_note, nurse)
                            values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                         [d["claim_id"], d["member_id"], a["step"], a["action"], a["reason"], a["note"],
                          call["outcome"], call["outcome_note"], call["demeanor"], call["demeanor_note"],
                          call["outcome"] == REACHED, a["done"], call["call_needed"], call["needed_reasons"], call["needed_note"], nurse])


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


def member_header(d: pd.Series) -> None:
    """Who the nurse is calling, at a glance."""
    with st.container(border=True):
        name, discharged, stay, risk = st.columns([2, 1, 3, 1])
        name.metric("Member", d["member_name"])
        discharged.metric("Discharged", d["discharge_date"])
        stay.metric("Reason for stay", d["reason_for_stay"])
        risk.metric("Modeled risk", f"{d['risk']:.1%}")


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


def outcome_section(key: str) -> dict:
    """How the call went."""
    outcome = st.radio("How did the call go?", OUTCOMES, horizontal=True, key=f"outcome_{key}")
    return {"outcome": outcome, "demeanor": None, "demeanor_note": None,
            "outcome_note": st.text_input("Notes on the call (optional)", key=f"outcome_note_{key}") or None}


def demeanor_section(key: str, call: dict) -> None:
    """How the conversation went. Asked only when someone spoke to the nurse."""
    if call["outcome"] not in SPOKE:
        return
    call["demeanor"] = st.radio("How did the conversation go? (optional)", DEMEANORS, index=None, horizontal=True,
                                key=f"demeanor_{key}")
    st.caption("Describe how the conversation went, not who the person is. It helps the next nurse prepare. "
               "It is never used to rank members or decide care, and it is part of the member's record.")
    call["demeanor_note"] = st.text_input("What would help next time? (optional)", key=f"demeanor_note_{key}",
                                          placeholder="e.g. prefers morning calls, wants a family member on the line") or None


def steps_section(key: str, plan: list[dict], reached: bool) -> list[dict]:
    """What happened to each step: done or not for kept steps, why for dropped ones. One box per step."""
    st.caption(STEP_IMPACT)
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


def needed_section(key: str, reached: bool) -> dict:
    """Was this call needed? The label the model learns from, asked only when the member was reached."""
    out = {"call_needed": None, "needed_reasons": None, "needed_note": None}
    if not reached:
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


def submit(d: pd.Series, answers: list[dict], call: dict, button) -> None:
    """Check the answers, resume the agent, save the feedback."""
    st.caption(f"Submitting as {NURSE}")
    if button:
        if call["outcome"] == REACHED and call["call_needed"] is None:
            st.error("Answer whether the call was needed. It is the label the model learns from.")
            return
        agent.finish(d["claim_id"], {"steps": answers, **call})
        save_feedback(d, answers, call, NURSE)
        st.session_state.drafts.pop(d["claim_id"])
        st.success("Saved. Retrain the model from the Model tab to use it.")


TABS = ["1 · Prep", "2 · Call outcome", "3 · Steps", "4 · Wrap up"]


def go(tabs_key: str, label: str) -> None:
    st.session_state[tabs_key] = label


def tab_buttons(key: str, i: int, last=None) -> bool:
    """Previous and Next at the bottom of tab i. On the last tab, Next is replaced by Submit."""
    tabs_key = f"tabs_{key}"
    back, forward = st.columns(2)
    if i > 0:
        back.button("← Previous", key=f"prev_{key}_{i}", on_click=go, args=(tabs_key, TABS[i - 1]), width="stretch")
    if i < len(TABS) - 1:
        forward.button("Next →", key=f"next_{key}_{i}", on_click=go, args=(tabs_key, TABS[i + 1]), width="stretch")
        return False
    return forward.button("Submit", type="primary", key=f"submit_{key}", width="stretch")


def call_form(d: pd.Series, saved: dict, draft: list[dict]) -> None:
    """One stage at a time, in tabs, so each screen is short. Every tab ends in Previous and Next; the last has Submit."""
    key = d["claim_id"]
    prep, outcome, steps, wrap = st.tabs(TABS, key=f"tabs_{key}", on_change="rerun")
    with prep:
        prep_notices(d, saved)
        plan = checklist(d, draft)
        tab_buttons(key, 0)
    with outcome:
        call = outcome_section(key)
        tab_buttons(key, 1)
    reached = call["outcome"] == REACHED
    with steps:
        answers = steps_section(key, plan, reached)
        tab_buttons(key, 2)
    with wrap:
        demeanor_section(key, call)
        call |= needed_section(key, reached)
        submit(d, answers, call, tab_buttons(key, 3))


# ---- Pages. The call list is the index; a member's call page is opened from it; the model has its own page.
# The member is carried in the URL (?member=<claim_id>), so a member's page can be bookmarked or shared.

def done_claims() -> set[str]:
    """Discharges with a submitted call result."""
    return {r["claim_id"] for r in rows("select distinct claim_id from feedback where outcome is not null")}


def progress(work: pd.DataFrame, done: set[str]) -> str:
    return f"{len(done & set(work['claim_id']))} of {len(work)} calls done"


def next_claim(work: pd.DataFrame, claim_id: str, done: set[str], step: int = 1) -> str | None:
    """The nearest member not called yet: down the list (step=1) or up it (step=-1), wrapping around."""
    order = list(work["claim_id"])[::step]
    i = order.index(claim_id)
    return next((c for c in order[i + 1:] + order[:i] if c not in done), None)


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
    if d["claim_id"] not in st.session_state.drafts:
        discharge = {**d[["claim_id", "member_id", "reason_for_stay", "discharge_date"]].to_dict(), "risk": float(d["risk"])}
        st.session_state.drafts[d["claim_id"]] = agent.start(discharge, saved["steps"])
    call_form(d, saved, st.session_state.drafts[d["claim_id"]])


def open_member(claim_id: str) -> None:
    st.switch_page(PAGES["member"], query_params={"member": claim_id})


def member_nav(work: pd.DataFrame, d: pd.Series, done: set[str]) -> None:
    """Previous member, where this member is in the call list, and next member."""
    back, where, forward = st.columns([1, 2, 1])
    if (prev := next_claim(work, d["claim_id"], done, -1)) and back.button("← Previous member", width="stretch"):
        open_member(prev)
    position = list(work["claim_id"]).index(d["claim_id"]) + 1
    where.markdown(f"<div style='text-align:center'>Member {position} of {len(work)} · {progress(work, done)}</div>",
                   unsafe_allow_html=True)
    if (nxt := next_claim(work, d["claim_id"], done)) and forward.button("Next member →", width="stretch"):
        open_member(nxt)


# Top navigation; the call list is cards with an Open button

def card_worklist() -> None:
    work, done = worklist(), done_claims()
    st.subheader("Today's call list")
    n = len(done & set(work["claim_id"]))
    st.progress(n / len(work), text=progress(work, done))
    colors = risk_background(work["risk"])
    for (_, r), color in zip(work.iterrows(), colors):
        with st.container(border=True):
            who, risk, go = st.columns([6, 1, 1], vertical_alignment="center")
            mark = "✓ " if r["claim_id"] in done else ""
            who.markdown(f"**{mark}{r['member_name']}** · {r['discharge_date']} · {r['reason_for_stay']}  \n"
                         f":gray[{r['why']}]")
            risk.markdown(f"<span style='{color};padding:4px 10px;border-radius:12px'>{r['risk']:.1%}</span>",
                          unsafe_allow_html=True)
            if go.button("Open →", key=f"open_{r['claim_id']}", width="stretch"):
                open_member(r["claim_id"])


def card_member() -> None:
    work, done = worklist(), done_claims()
    d = current_member(work)
    if d is None:
        st.page_link(PAGES["worklist"], label="Pick a member from the call list")
        return
    member_nav(work, d, done)
    member_detail(d)


PAGES = {"worklist": st.Page(card_worklist, title="Call list", url_path="worklist", default=True),
         "member": st.Page(card_member, title="Member", url_path="member", visibility="hidden"),
         "model": st.Page(model_tab, title="Model", url_path="model")}

st.title("Post-discharge next steps")
st.session_state.setdefault("drafts", {})
st.navigation(list(PAGES.values()), position="top").run()
