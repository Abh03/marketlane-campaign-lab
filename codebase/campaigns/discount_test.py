"""Frozen rules and evaluation for a matched reminder with a B-only discount."""

from fractions import Fraction
from math import ceil, sqrt
from statistics import NormalDist, variance

from scipy.stats import t


RULES = {
    "offer_arm": "B",
    "extra_discount_purchase_chance": 0.025,
    "minimum_contribution_gain_inr": 10,
    "confidence_level": 0.95,
    "minimum_contribution_vs_control_inr": 0,
    "maximum_retained_drop_pp": 2,
    "maximum_opt_out_rate": 0.02,
    "planning_contribution_sd_inr": 100,
    "planning_power": 0.80,
}


def planned_sample_size(rules):
    normal = NormalDist()
    critical = normal.inv_cdf((1 + rules["confidence_level"]) / 2) + normal.inv_cdf(rules["planning_power"])
    return ceil(2 * (critical * rules["planning_contribution_sd_inr"] / rules["minimum_contribution_gain_inr"]) ** 2)


def compare_discount(rules, metrics, assignments, contribution):
    a, b, control = (metrics[arm] for arm in ("A", "B", "CONTROL"))
    margin_a, margin_b, margin_control = (Fraction(arm["contribution_paise"], 100 * arm["assigned"])
                                           for arm in (a, b, control))
    difference = margin_b - margin_a
    vs_control = margin_b - margin_control
    kept_difference = (Fraction(b["retained_buyers"], b["assigned"]) - Fraction(a["retained_buyers"], a["assigned"])) * 100
    values = {"A": [], "B": []}
    for row in assignments:
        if row["arm"] in values:
            values[row["arm"]].append(contribution[row["customer_id"]] / 100)
    a_var, b_var = (variance(sample) / len(sample) for sample in values.values())
    standard_error = sqrt(a_var + b_var)
    interval = None
    if standard_error:
        degrees = (a_var + b_var) ** 2 / (a_var ** 2 / (a["assigned"] - 1) + b_var ** 2 / (b["assigned"] - 1))
        width = float(t.ppf((1 + rules["confidence_level"]) / 2, degrees)) * standard_error
        interval = [float(difference) - width, float(difference) + width]
    checks = {
        "practical_profit": difference >= rules["minimum_contribution_gain_inr"],
        "profit_evidence": interval is not None and interval[0] > 0,
        "profit_vs_control": vs_control >= rules["minimum_contribution_vs_control_inr"],
        "retained_buyers": kept_difference >= -rules["maximum_retained_drop_pp"],
        "opt_outs": Fraction(b["opt_out_customers"], b["assigned"]) <= Fraction(str(rules["maximum_opt_out_rate"])),
    }
    return {"contribution_gain_inr": float(difference), "contribution_vs_control_inr": float(vs_control),
            "retained_difference_pp": float(kept_difference), "contribution_interval_inr": interval,
            "checks": checks, "failed_checks": [name for name, passed in checks.items() if not passed]}
