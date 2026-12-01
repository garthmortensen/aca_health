# Post-discharge next steps

A Streamlit app for a **transitional care nurse**: the person who calls members after a hospital discharge. It ranks the day's discharges by readmission risk, has an AI agent draft next steps for each member, and lets the nurse approve, edit or reject every step. The nurse's answers are fed back to retrain the model.

The AI only recommends. The nurse decides.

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
  M --> L[Worklist<br/>25 riskiest discharges]
  L --> A[Agent<br/>drafts next steps<br/>from warehouse tools]
  A --> N{Nurse<br/>approve / edit / reject<br/>was the call needed?}
  N --> F[(feedback table)]
  F -->|Retrain| M
```

1. **Warehouse.** A discharge is an inpatient claim (`dw.fct_claim.channel = 'IP'`). A readmission is another inpatient claim for the same member within 30 days.
2. **Model.** Logistic regression on age, prior stays, claims, pharmacy fills, cost, risk score and area deprivation. Recent discharges (from `worklist_from` in `config.yaml`) are the worklist. Earlier ones train the model.
3. **Agent.** A LangChain agent reads the member's profile, claims and medications with three warehouse tools and drafts up to 5 steps, each with a reason and the evidence it used. A LangGraph `interrupt()` then pauses it until the nurse answers.
4. **Nurse.** Before the call, the draft is a checklist: edit a step or untick it to drop it, with no form to submit. After the call, one short form records whether the member was reached, which steps were done, why steps were dropped, and one label for the model: *was this call needed?*
5. **Retrain.** The Model tab's button refits the model on earlier discharges plus the nurse-labelled recent ones. The label is the nurse's answer where there is one, and the warehouse readmission otherwise.

## Files

| File | What it does |
| --- | --- |
| `config.yaml` | Every setting: features, worklist size, readmission window, LLM model. Change it here, nowhere else. |
| `build_db.py` | Copies the needed warehouse tables from Postgres into `data/next_step.duckdb` and creates the `feedback` table. |
| `db.py` | Opens the DuckDB file. `rows()` runs a query and returns dicts. |
| `warehouse.py` | Plain SQL, one function per question. No AI. |
| `model.py` | Train, score, explain (`why()`), and measure precision@k. |
| `agent.py` | The two-node graph: `draft` (agent with tools) and `review` (pause for the nurse). |
| `app.py` | The nurse's page (Worklist tab) and the model's performance (Model tab). |

## Run it

From the repo root, with the warehouse Postgres running (`podman start aca_health_postgres`) and `ANTHROPIC_API_KEY` set:

```bash
python -m next_step.build_db      # snapshot the warehouse into next_step/data/next_step.duckdb
python -m next_step.model         # train and print precision@k vs the base rate
python -m next_step.agent         # draft steps for one discharge, stop at the nurse's review
streamlit run next_step/app.py    # the app
```

Drafting one member's steps takes about a minute.

## Quality bar

**Measured out of sample.** Discharges from `holdout_from` in `config.yaml` onward are never used for training. Every number on the Model tab is scored on them, against warehouse readmissions. The tab also shows AUC, calibration by risk decile, the model's coefficients, and how well the top 10% flag readmissions in each age band and deprivation quartile.

**Metric: precision@25.** Of the 25 riskiest discharges (one nurse's day of calls), the share that were truly readmitted. It fits the decision: the nurse has fixed capacity, so what matters is whether the top of the list is right. It must beat the **base rate** (the readmission rate across all discharges). Otherwise the model is no better than calling at random.

**The risk it hides: selection bias in the feedback.** Nurses only label members the model already ranked high. Retraining on those labels can make the model look better while it misses members ranked low. So precision@k is always scored on **warehouse readmissions**, never on nurse labels.

Other risks to watch:

- **Approval is not correctness.** Nurses may approve steps out of habit (automation bias). Rejection reasons per step type show where the agent is weak.
- **Proxy labels.** "Call needed" is the nurse's judgment, not an outcome. Readmissions arrive 30 days later and are the real check.
- **Equity.** A model can score well overall while ranking some groups low. Check precision and recall by deprivation index before trusting it.

## Current state

The pipeline works end to end, but **the model has no signal yet**: precision@25 is about 7.9% against a base rate of about 8.4%. The seed data assigns inpatient claims at random (`scripts/generate_seed_data.py:512`), so there is nothing real to learn. Expect useful numbers once the seed data models hospital stays and readmissions.

The agent works well on this data and often flags data-quality problems, such as diagnosis codes whose descriptions don't match.
