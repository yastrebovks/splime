"""Portable Case7 synthetic heldout checks. Apache-2.0.

Adapted from Demo/Case7/functions/_common.py. Data is passed explicitly as CSV;
there are no paths, network calls, credentials or writes.
"""

import csv
import io
import math


def validate_scoring_csv(csv_text: str) -> dict:
    """Validate explicit CSV columns default, p_baseline and p_candidate."""
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    invalid = []
    for i, row in enumerate(rows):
        try:
            y = int(row["default"])
            ps = [float(row[k]) for k in ("p_baseline", "p_candidate")]
            if y not in (0, 1) or any(not math.isfinite(p) or not 0 <= p <= 1 for p in ps):
                invalid.append(i + 2)
        except (ValueError, KeyError, TypeError):
            invalid.append(i + 2)
    return {
        "rows": len(rows),
        "valid": bool(rows) and not invalid,
        "invalid_csv_lines": invalid,
        "population": "user-supplied observations",
        "positive_class": "default=1",
    }


def calculate_scoring_metrics(csv_text: str, model: str = "baseline") -> dict:
    """Compute Brier/log loss and ROC-AUC exactly; no model explains the numbers."""
    checked = validate_scoring_csv(csv_text)
    if not checked["valid"]:
        raise ValueError("CSV validation failed; inspect invalid_csv_lines.")
    if model not in ("baseline", "candidate"):
        raise ValueError("Choose baseline or candidate.")
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    y = [int(r["default"]) for r in rows]
    p = [float(r["p_" + model]) for r in rows]
    positives = sum(y)
    negatives = len(y) - positives
    wins = sum((a > b) + 0.5 * (a == b) for a, ya in zip(p, y) if ya for b, yb in zip(p, y) if not yb)
    eps = math.ulp(1.0)
    safe = [min(1 - eps, max(eps, v)) for v in p]
    return {
        "model": model,
        "rows": len(y),
        "positive_class": "default=1",
        "default_rate": sum(y) / len(y),
        "mean_predicted": sum(p) / len(p),
        "metrics": {
            "roc_auc": wins / (positives * negatives) if positives and negatives else None,
            "brier_score": sum((a - b) ** 2 for a, b in zip(y, p)) / len(y),
            "log_loss": -sum(a * math.log(b) + (1 - a) * math.log(1 - b) for a, b in zip(y, safe)) / len(y),
        },
        "metric_directions": {"roc_auc": "higher", "brier_score": "lower", "log_loss": "lower"},
    }
