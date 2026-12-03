# Post-discharge next steps

A Streamlit app for a **transitional care nurse**: the person who calls members after a hospital discharge. It ranks the day's discharges by readmission risk, has an AI agent draft next steps for each member, and lets the nurse approve, edit or reject every step. The nurse's answers are fed back to retrain the model.

The AI only recommends. The nurse decides.

Live app: https://acahealth-next-step.streamlit.app/

## Why this use case first

In the industry this kind of system is usually called **next best action (NBA)**: a recommendation of the most useful next step for a member, delivered as **clinical decision support (CDS)**. This app sits in **transitions of care (TOC)**, the follow-up after a hospital discharge.

Next best action covers decisions with very different risks. Some can reduce care, such as prior auth. When an algo drives those, errors and bias become **care denied**. Post-discharge follow-up was chosen as a **lower-risk starting point** because:

- **Calls are additive.** Outreach adds care and never removes it.
- **A nurse is in the loop.**
- **Feedback is fast.** The nurse knows within minutes whether a step was useful, and readmissions confirm it within 30 days.
- **The workflow already exists.** Nurses already work a daily discharge list, so the AI improves a decision people make today.

**All models are wrong**, and in this use case, a logit will misrank members. This misranking costs a missed or wasted call rather than a denial, and the nurse can still call anyone off the list.

The more serious risk is **algorithmic bias in who gets called**. Because calls are limited, the ranking decides who gets outreach, and a model trained on historical data can rank some groups lower. For example, a model that uses cost as a stand-in for need will rank members with less past access to care as lower need. Here the harm would be quieter than a denial: the member never gets the call. That is why the quality bar below includes equity checks and a guard against selection bias in the nurse feedback.

## The loop

```mermaid
flowchart LR
  W[(Warehouse<br/>claims, pharmacy, members)] --> M[Model<br/>readmission risk]
  M --> L[Call list<br/>25 riskiest discharges]
  L --> A[Agent<br/>drafts next steps<br/>from warehouse tools]
  A --> N{Nurse<br/>approve / edit / reject<br/>was the call needed?}
  N --> F[(feedback table)]
  F -->|Retrain| M
```

1. **Warehouse.** A discharge is an inpatient claim (`dw.fct_claim.channel = 'IP'`). A readmission is another inpatient claim for the same member within 30 days.
2. **Model.** Logistic regression on age, prior stays, claims, pharmacy fills, cost, risk score and area deprivation. Recent discharges (from `worklist_from` in `config.yaml`) are the call list. Earlier ones train the model.
3. **Agent.** Ahead of the shift, a LangChain agent reads the member's profile, claims and medications with three warehouse tools and drafts up to 5 steps, each with a reason and the evidence it used. A LangGraph `interrupt()` then pauses it until the nurse answers.
4. **Nurse.** See [The nurse's workflow](#the-nurses-workflow). The nurse reviews the draft, makes the call, and records what happened, including one label for the model: *was this call needed?*
5. **Retrain.** The Model tab's button refits the model on earlier discharges plus the nurse-labelled recent ones. The label is the nurse's answer where there is one, and the warehouse readmission otherwise.

## The nurse's workflow

The app has a top navbar: **Call list**, **Model**, **About** (a one-diagram overview of what is deterministic, where AI acts, and how the model learns) and **Shortcuts**. A member's page opens from the call list.

**Call list.** One card per member, numbered **#1 to #25** by modeled risk (#1 is the riskiest). The number stays with the member all day. Each card shows the risk, colored green to red, the features that pushed it up, and badges for what has happened so far: a finished call, "Voicemail ×2", "No answer ×1", a pending callback, or "Last call: upset or angry". A progress bar counts finished calls. Members snoozed with **Call back later** move to the bottom until their callback time.

**Member page.** The header shows the number and name, the phone number as a click-to-dial link, the best time to call (from earlier notes), the discharge, the reason for the stay, the modeled risk, and a **Start call / End call** timer. Above it: **← Previous member**, where the member sits in the list, **Call back later** (in 1 hour, 2 hours, or tomorrow at 9 AM), and **Next member →**. Previous and Next skip members already finished or snoozed.

The call itself is four guided tabs. Each ends in Previous and Next buttons, and a tab's name gets a ✓ once its required answers are in.

| Tab | What the nurse does |
| --- | --- |
| 1 · Prep | Reads the AI disclaimer and the last contact with this member, then reviews the AI draft as a checklist: edit a step, or untick it to drop it. |
| 2 · Call outcome | Picks how the call went and adds notes, with one-click phrases such as "Left voicemail with callback number". The kept steps are pinned alongside, so there is no flipping back mid-call. If the member was not reached, Next skips straight to Wrap up. |
| 3 · Steps | Marks each kept step done (or all at once), says why dropped steps were dropped, and adds notes. |
| 4 · Wrap up | Confirms the call length (filled from the timer), describes how the conversation went, answers *was this call needed?*, and submits. Submit stays disabled until the required answers are in. After submitting, the next member still to call opens. |

A call is **finished** when the member was reached, declined, or the number was wrong. Voicemails and missed calls stay on the list to try again.

**Shortcuts.** Buttons are large, and the main ones have keyboard shortcuts, listed on the Shortcuts page:

| Shortcut | Action |
| --- | --- |
| Alt+S | Start or end the call |
| Alt+N / Alt+P | Next / previous tab |
| Ctrl+Enter | Submit |
| Alt+Shift+N / Alt+Shift+P | Next / previous member |

## What the nurse's answers do

| Answer | What happens downstream |
| --- | --- |
| Call outcome: voicemail, no answer, wrong number, declined | **No label.** The call tells us nothing about whether it was needed, so the model learns nothing from it. The attempt is recorded for call-outcome reporting, and the "done" and "was this call needed" questions are not asked. |
| Reached, call needed: **Yes** | Label for the model. On retrain, this member's profile counts as a case worth calling, so similar members rank **higher** on future call lists. |
| Reached, call needed: **No** | Label for the model. On retrain, this member's profile counts as lower risk, so similar members rank **lower** and are called later. Nobody is denied care: a nurse can still call anyone, and the model is always scored on actual readmissions. |
| Step approved, edited or dropped, with reason | Does **not** change the model. Saved so the agent's suggestions can be reviewed: steps that are often dropped show where the agent is weak. |
| How the conversation went (warm and cooperative, neutral, guarded or frustrated, upset or angry), and what would help next time | Optional, asked only when someone spoke to the nurse. Shown to the next nurse as a "Last contact" heads-up in Call prep. **Never used by the model, the ranking or the agent**, so a member who was upset is not called less often. It is part of the member's record, so it is worded as how the conversation went, not who the person is. |
| Reasons the call was or was not needed (pick any) | Saved with the label for review. Only the Yes or No trains the model, not the reasons. |
| Call length, in minutes | Saved with the call for workload reporting. Not used by the model. |
| Call back later | Saved in the `callback` table. Moves the member to the bottom of the list until the time. Not used by the model. |
| Free-text notes (on the call, each step, and why the call was or was not needed) | Saved with the answer for later review. Not used by the model. |

A "not needed" label is the one that needs care. It teaches the model to call similar members later, so if nurses over-use it for one kind of member, the model will quietly under-call them. That is the selection bias described under the quality bar, and why the Model tab breaks performance out by group.

## Files

| File | What it does |
| --- | --- |
| `config.yaml` | Every setting: features, worklist size, readmission window, LLM model. Change it here, nowhere else. |
| `build_db.py` | Copies the needed warehouse tables from Postgres into `data/next_step.duckdb` and creates the `feedback`, `callback` and `model_run` tables. The phone number comes from `staging.stg_members`, because `dw.dim_member` has none. |
| `db.py` | Opens the DuckDB file. `rows()` runs a query and returns dicts. |
| `warehouse.py` | Plain SQL, one function per question. No AI. |
| `model.py` | Train, score, explain (`why()`), and measure precision@k. |
| `predraft.py` | Drafts next steps ahead of the shift for the top `predraft_size` (30) discharges and saves them to `data/drafts.json`. The app only loads this file. |
| `seed_demo.py` | Demo call history (voicemails, callbacks, finished calls) so the call list shows badges. Signed "Clara Barton (demo)"; `--remove` deletes it. |
| `agent.py` | The two-node graph: `draft` (agent with tools) and `review` (pause for the nurse). |
| `app.py` | The pages: Call list, the member's call page, Model, About and Shortcuts. |
| `requirements.txt` | Dependencies for Streamlit Community Cloud. scikit-learn is pinned to the version `data/model.joblib` was saved with. |

## Run it

From the repo root, with the warehouse Postgres running (`podman start aca_health_postgres`) and `ANTHROPIC_API_KEY` set:

```bash
python -m next_step.build_db      # snapshot the warehouse into next_step/data/next_step.duckdb
python -m next_step.model         # train and print precision@k vs the base rate
python -m next_step.predraft      # AI-draft next steps for the top 30 -> next_step/data/drafts.json (about 2 minutes)
python -m next_step.agent         # draft steps for one discharge, stop at the nurse's review
python -m next_step.seed_demo     # optional: demo call history so the call list shows badges
streamlit run next_step/app.py    # the app
```

Run `predraft` again after retraining, because the top 30 can change. Only the top 30 are drafted: the call list is 25 and the other 5 are spare, so raising `worklist_size` past `predraft_size` leaves the extra members without next steps.

## Deploy to Streamlit Community Cloud

The hosted app never calls Claude: next steps are read from `data/drafts.json`, so it needs no API key. Commit `data/next_step.duckdb`, `data/model.joblib` and `data/drafts.json`, then point Community Cloud at `next_step/app.py`. It installs `next_step/requirements.txt`.

On Community Cloud, every visitor shares one database, and the disk resets on each reboot or redeploy. Calls, callbacks and retrains made there are lost, and the app returns to what is committed. Fine for a demo; not storage.

## Quality bar

**Measured out of sample.** Discharges from `holdout_from` in `config.yaml` onward are never used for training. Every number on the Model tab is scored on them, against warehouse readmissions. The tab also shows AUC, how performance changes with each retrain (below), calibration by risk decile, the model's coefficients, and how well the top 10% flag readmissions in each age band and deprivation quartile.

**Performance over time.** Every retrain is recorded and scored on the same holdout, next to a baseline trained on warehouse readmissions only. The gap between the two lines is what the nurses' labels did. If the nurse-feedback line falls below the baseline, the labels are pulling the model away from predicting readmissions: either nurses see something readmissions do not (a call was not needed even though the member came back), or the labels are noisy. The app shows the gap. A person decides which it is.

**Metric: precision@25.** Of the 25 riskiest discharges (one nurse's day of calls), the share that were truly readmitted. It fits the decision: the nurse has fixed capacity, so what matters is whether the top of the list is right. It must beat the **base rate** (the readmission rate across all discharges). Otherwise the model is no better than calling at random.

**The risk it hides: selection bias in the feedback.** Nurses only label members the model already ranked high. Retraining on those labels can make the model look better while it misses members ranked low. So precision@k is always scored on **warehouse readmissions**, never on nurse labels.

Other risks to watch:

- **Approval is not correctness.** Nurses may approve steps out of habit (automation bias). Rejection reasons per step type show where the agent is weak.
- **Proxy labels.** "Call needed" is the nurse's judgment, not an outcome. Readmissions arrive 30 days later and are the real check.
- **Equity.** A model can score well overall while ranking some groups low. Check precision and recall by deprivation index before trusting it.

## Current state

The pipeline works end to end, but **the model has no signal yet**: precision@25 is about 7.6% against a base rate of about 9.2%, and AUC is about 0.48 (0.5 is random). The seed data assigns inpatient claims at random (`scripts/generate_seed_data.py:512`), so there is nothing real to learn. Expect useful numbers once the seed data models hospital stays and readmissions.

The agent works well on this data and often flags data-quality problems, such as diagnosis codes whose descriptions don't match.
