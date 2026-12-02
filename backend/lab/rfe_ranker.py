from hashlib import sha256
from itertools import combinations
import json

import numpy as np
from sklearn.feature_selection import RFE
from sklearn.metrics import balanced_accuracy_score
from sklearn.model_selection import GroupKFold
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import LinearSVC

SEED = 1080
RFE_MINIMUM_DAYS = 6


class InadequateSample(ValueError):
    pass


def _selector(budget):
    return RFE(LinearSVC(dual=False, class_weight="balanced", random_state=SEED),
               n_features_to_select=budget, step=1)


def _matrices(runs, requested):
    inputs, labels, groups, shifts = [], [], [], []
    for run in runs:
        by_id = {mark.measure_id: mark.value for mark in run.marks}
        if not set(requested).issubset(by_id):
            continue
        inputs.append([by_id[item] for item in requested])
        labels.append(int(run.camera_review))
        groups.append(run.day.isoformat())
        shifts.append(run.shift)
    if len(set(groups)) < RFE_MINIMUM_DAYS or set(shifts) != {"dawn", "dusk"} or len(set(labels)) != 2:
        raise InadequateSample("需要至少六个日期、早晚两班及两类镜头人工复看标签的全项目记录。")
    return np.asarray(inputs), np.asarray(labels), np.asarray(groups)


def _held_splits(x, y, day_groups):
    folds = []
    for train, held in GroupKFold(n_splits=3).split(x, y, day_groups):
        if len(set(y[train])) != 2 or len(set(y[held])) != 2:
            raise InadequateSample("按日期留组后有折缺少一类镜头复看标签，需补样。")
        folds.append((train, held))
    return folds


def _score(x, y, day_groups, folds):
    scores, details = [], []
    for train, held in folds:
        scaler = StandardScaler().fit(x[train])
        fit = LinearSVC(dual=False, class_weight="balanced", random_state=SEED).fit(
            scaler.transform(x[train]), y[train])
        score = float(balanced_accuracy_score(y[held], fit.predict(scaler.transform(x[held]))))
        scores.append(score)
        details.append({"held_days": [str(day) for day in sorted(set(day_groups[held]))],
                        "score": round(score, 4)})
    return round(sum(scores) / len(scores), 4), details


def fit_optional(runs, measures, budget):
    requested = [item.id for item in measures]
    x, y, day_groups = _matrices(runs, requested)
    folds = _held_splits(x, y, day_groups)
    fold_rows = []
    for train, held in folds:
        scaler = StandardScaler().fit(x[train])
        train_x, held_x = scaler.transform(x[train]), scaler.transform(x[held])
        fit = _selector(budget).fit(train_x, y[train])
        plain = LinearSVC(dual=False, class_weight="balanced", random_state=SEED).fit(train_x, y[train])
        fold_rows.append({"held_days": [str(day) for day in sorted(set(day_groups[held]))],
                          "compact": round(float(balanced_accuracy_score(y[held], fit.predict(held_x))), 4),
                          "full": round(float(balanced_accuracy_score(y[held], plain.predict(held_x))), 4)})
    result = make_pipeline(StandardScaler(), _selector(budget)).fit(x, y).named_steps["rfe"]
    metrics = {"model": "RFE + LinearSVC", "seed": SEED, "folds": fold_rows, "samples": len(x),
               "compact_score": round(sum(fold["compact"] for fold in fold_rows) / len(fold_rows), 4),
               "full_score": round(sum(fold["full"] for fold in fold_rows) / len(fold_rows), 4),
               "input_sha256": sha256(json.dumps([x.tolist(), y.tolist(), day_groups.tolist()]).encode()).hexdigest()}
    return {item: (bool(keep), int(rank)) for item, keep, rank in
            zip(requested, result.support_, result.ranking_, strict=True)}, metrics


def fit_shared(series_runs, measures, budget):
    """Choose one optional-item subset of ``budget`` shared by every series.

    Every series is scored with its own date-grouped holdout against its own
    all-optional baseline.  A subset is acceptable only when each series stays
    within 0.15 of its own baseline; the caller rejects the joint candidate when
    no such subset exists.
    """
    optional = [item.id for item in measures if not item.locked]
    baselines = {}
    for key, runs in series_runs.items():
        x, y, day_groups = _matrices(runs, optional)
        folds = _held_splits(x, y, day_groups)
        full_score, full_details = _score(x, y, day_groups, folds)
        baselines[key] = {"x": x, "y": y, "day_groups": day_groups, "folds": folds,
                          "samples": int(len(y)),
                          "full_score": float(full_score), "full_folds": full_details}
    evaluated = []
    for chosen in combinations(optional, budget):
        series_scores, worst_delta, eligible = {}, 0.0, True
        for key, base in baselines.items():
            columns = [optional.index(item) for item in chosen]
            compact_score, compact_folds = _score(base["x"][:, columns], base["y"],
                                                  base["day_groups"], base["folds"])
            delta = round(base["full_score"] - compact_score, 4)
            series_scores[key] = {"compact_score": compact_score, "full_score": base["full_score"],
                                  "samples": base["samples"], "delta": delta,
                                  "folds": compact_folds, "full_folds": base["full_folds"]}
            worst_delta = max(worst_delta, delta)
            eligible = eligible and delta <= 0.15
        evaluated.append({"eligible": eligible, "selected": sorted(chosen),
                          "series": series_scores, "worst_delta": worst_delta})
    best = max(evaluated, key=lambda row: (row["eligible"], -row["worst_delta"],
                                           min(part["compact_score"] for part in row["series"].values()),
                                           sum(part["compact_score"] for part in row["series"].values()),
                                           tuple(-item for item in row["selected"])))
    metrics = {"model": "shared subset + LinearSVC", "seed": SEED, "budget": budget,
               "selected": best["selected"], "eligible": best["eligible"],
               "worst_delta": best["worst_delta"], "series": best["series"],
               "combinations": len(evaluated),
               "input_sha256": sha256(json.dumps({
                   str(key): [base["x"].tolist(), base["y"].tolist(), base["day_groups"].tolist()]
                   for key, base in sorted(baselines.items())}).encode()).hexdigest()}
    return (set(best["selected"]) if best["eligible"] else None), metrics
