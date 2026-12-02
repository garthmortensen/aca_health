"""The readmission model: ranks discharges so the nurse calls the riskiest first.

Logistic regression, so every score can be explained by its features.

The label is the nurse's answer ("was this call needed?") where there is one, and
the warehouse readmission otherwise. That is the feedback loop.

The risk it hides: nurses only label members the model already ranked high. Retraining
on those labels can make the model look better while it misses members ranked low.
So precision@k is always measured on warehouse readmissions, never on nurse labels.

Usage:
  python -m next_step.model          # train, save, print precision@k
"""
from __future__ import annotations

import os

import joblib
import pandas as pd
from sklearn.metrics import roc_auc_score
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from next_step import warehouse
from next_step.db import CONFIG, HERE, RUN_DDL, connect, rows

MODEL_PATH = os.path.join(HERE, "data", "model.joblib")
FEATURES = CONFIG["features"]
K = CONFIG["worklist_size"]


def split(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Past discharges train the model. Recent ones are the worklist."""
    recent = pd.to_datetime(df["discharge_date"]) >= pd.Timestamp(CONFIG["worklist_from"])
    return df[~recent], df[recent]


def worklist(model, df: pd.DataFrame, n: int = K) -> pd.DataFrame:
    """The n riskiest recent discharges, riskiest first."""
    return score(model, split(df)[1]).head(n)


def with_feedback(df: pd.DataFrame) -> pd.DataFrame:
    """Add the label: the nurse's latest answer where there is one, else the warehouse readmission."""
    answers = pd.DataFrame(rows("""select claim_id, call_needed from feedback where call_needed is not null
                                   qualify row_number() over (partition by claim_id order by recorded_at desc) = 1"""),
                           columns=["claim_id", "call_needed"])
    df = df.merge(answers, on="claim_id", how="left")
    df["label"] = df["call_needed"].astype("boolean").fillna(df["readmitted"]).astype(bool)
    return df


def train(df: pd.DataFrame):
    """Fit on the labelled discharges."""
    model = make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000))
    return model.fit(df[FEATURES].fillna(0), df["label"])


def score(model, df: pd.DataFrame) -> pd.DataFrame:
    """Add a risk column, riskiest first."""
    df = df.assign(risk=model.predict_proba(df[FEATURES].fillna(0))[:, 1])
    return df.sort_values("risk", ascending=False)


def precision_at_k(scored: pd.DataFrame, k: int = K) -> float:
    """Of the k riskiest discharges (one nurse's day of calls), the share truly readmitted."""
    return float(scored.head(k)["readmitted"].mean())


def why(model, row: pd.Series, top: int = 3) -> list[str]:
    """The features that push this member's risk up the most, in plain words."""
    scaler, logit = model.named_steps["standardscaler"], model.named_steps["logisticregression"]
    z = (row[FEATURES].astype(float).fillna(0) - scaler.mean_) / scaler.scale_
    push = pd.Series(z.values * logit.coef_[0], index=FEATURES).sort_values(ascending=False)
    return [f"{name} = {row[name]}" for name in push.index[:top] if push[name] > 0]


def holdout_split(past: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Past discharges before holdout_from can train the model. The rest measure it."""
    held = pd.to_datetime(past["discharge_date"]) >= pd.Timestamp(CONFIG["holdout_from"])
    return past[~held], past[held]


def calibration(scored: pd.DataFrame) -> pd.DataFrame:
    """By decile of predicted risk: the average prediction against the readmission rate that followed."""
    decile = pd.qcut(scored["risk"].rank(method="first"), 10, labels=range(1, 11))
    return (scored.groupby(decile, observed=True)
            .agg(members=("risk", "size"), predicted=("risk", "mean"), actual=("readmitted", "mean"))
            .rename_axis("risk decile (10 = highest)"))


def by_group(scored: pd.DataFrame) -> pd.DataFrame:
    """Does the model find readmissions equally well in every group? Flags the top 10% by risk and
    reports, per group, the readmission rate and the share of its readmissions that were flagged."""
    flagged = scored["risk"] >= scored["risk"].quantile(0.9)
    groups = {"age": pd.cut(scored["age"], [0, 40, 55, 65, 200], labels=["under 40", "40-54", "55-64", "65+"]),
              "area deprivation": pd.qcut(scored["deprivation_index"].rank(method="first"), 4,
                                          labels=["Q1 least deprived", "Q2", "Q3", "Q4 most deprived"])}
    out = []
    for name, g in groups.items():
        for level, rows_ in scored.groupby(g, observed=True):
            had = rows_["readmitted"]
            out.append({"group": name, "level": level, "members": len(rows_), "readmission rate": had.mean(),
                        "readmissions flagged": flagged[rows_.index][had].mean() if had.any() else None})
    return pd.DataFrame(out)


def report(model, holdout: pd.DataFrame) -> dict:
    """How the model performs on discharges it never trained on, scored against warehouse readmissions.
    precision@k is averaged over weeks so k means one nurse's day of calls."""
    scored = score(model, holdout)
    weeks = scored.assign(week=pd.to_datetime(scored["discharge_date"]).dt.to_period("W"))
    per_week = [precision_at_k(w) for _, w in weeks.groupby("week") if len(w) >= K]
    base = float(scored["readmitted"].mean())
    precision = sum(per_week) / len(per_week)
    coefs = model.named_steps["logisticregression"].coef_[0]
    return {"precision_at_k": precision, "base_rate": base, "lift": precision / base,
            "auc": float(roc_auc_score(scored["readmitted"], scored["risk"])),
            "members": len(scored), "calibration": calibration(scored), "by_group": by_group(scored),
            "coefficients": pd.Series(coefs, index=FEATURES, name="effect on risk").sort_values()}


def retrain() -> dict:
    """Train on earlier past discharges plus the nurse-labelled recent ones, save, and report on the holdout.
    Also trains a baseline without the nurse labels, and records both so performance can be tracked over time."""
    past, recent = split(with_feedback(warehouse.discharges()))
    earlier, holdout = holdout_split(past)
    labelled = recent[recent["call_needed"].notna()]
    baseline = report(train(earlier), holdout)
    model = train(pd.concat([earlier, labelled]))
    joblib.dump(model, MODEL_PATH)
    result = report(model, holdout)
    with connect() as conn:
        conn.execute(RUN_DDL)
        conn.execute("""insert into model_run (nurse_labels, needed_rate, auc, precision_at_k, baseline_auc, baseline_precision_at_k)
                        values (?, ?, ?, ?, ?, ?)""",
                     [len(labelled), float(labelled["call_needed"].mean()) if len(labelled) else None,
                      result["auc"], result["precision_at_k"], baseline["auc"], baseline["precision_at_k"]])
    return result


def run_history() -> pd.DataFrame:
    """Every recorded retrain, oldest first."""
    with connect() as conn:
        conn.execute(RUN_DDL)
        return conn.execute("select * from model_run order by run_id").df()


def current_report() -> dict:
    """The saved model's report, without retraining."""
    past, _ = split(warehouse.discharges())
    return report(load(), holdout_split(past)[1])


def load():
    return joblib.load(MODEL_PATH) if os.path.exists(MODEL_PATH) else None


if __name__ == "__main__":
    r = retrain()
    print(f"holdout of {r['members']} discharges")
    print(f"precision@{K}: {r['precision_at_k']:.1%}   base rate: {r['base_rate']:.1%}   lift: {r['lift']:.2f}x   AUC: {r['auc']:.3f}")
