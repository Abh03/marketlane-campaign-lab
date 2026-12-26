"""Fixed, read-only lookups for a staff member's selected campaign experiments."""

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from fractions import Fraction

from campaign_experiments import staff_experiments
from marketing_questions import GROUP_NAMES, LAB_ZONE, read_evaluation, read_postgres, table_exists
from register_experiment import EXPERIMENT_ID, read_experiment
from rollout_routes import DEMO_ID
from simulate_experiment import registered_run_id


MAX_CAMPAIGNS = 3
ARMS = ("A", "B", "CONTROL")
TOOLS = {
    "decision": ("status",),
    "results": ("retained", "margin", "opt_outs"),
    "simulation_activity": ("attempts", "bounce_rate", "delivered", "opened", "clicked"),
    "rollout_delivery": ("queue", "attempts", "delivered", "bounced"),
}
COMPARE = ("retained", "margin", "opt_outs", "bounce_rate", "attempts", "delivered", "opened", "clicked", "bounced")


class QuestionScope(ValueError):
    pass


@dataclass(frozen=True)
class CampaignChoice:
    experiment_id: str
    title: str
    run_id: str
    group: str
    aliases: tuple[str, ...]
    demo: bool = False


@dataclass(frozen=True)
class Claim:
    text: str
    model_text: str


@dataclass
class Record:
    title: str
    run_id: str
    sources: tuple[str, ...]
    claim: Claim
    values: tuple[tuple[str, str], ...]
    url: str
    comparison_value: Fraction | int | None = None
    comparison_unit: str = ""


def normalized(text):
    return " ".join(re.findall(r"[^\W_]+", text.casefold()))


def choices(db):
    rows = []
    if table_exists(db, "ml_experiments"):
        original = read_experiment(db)
        if original:
            rows.append(CampaignChoice(
                EXPERIMENT_ID, "Original repeat-buyer experiment", registered_run_id(original),
                original["plan"]["audience"]["segment_id"],
                ("original", "baseline", "original repeat buyers", "original repeat buyer test", "repeat buyer experiment",
                 "repeat buyer campaign", "repeat buyers with fewer app visits"),
            ))
    for row in staff_experiments(db):
        plan = row["plan"]
        group = plan["audience"]["segment_id"]
        demo = row["campaign_id"] == DEMO_ID
        aliases = (group, GROUP_NAMES[group], re.sub(r"\s+\([^)]*\)$", "", plan["name"]))
        if demo:
            aliases += ("rollout demo", "rollout walkthrough", "demo fixture")
        elif plan.get("discount_test"):
            aliases += ("discount test", "discount experiment")
        elif group == "group_3":
            aliases += ("less recent buyers", "less recent buyer test", "less recent buyer campaign", "second experiment")
        rows.append(CampaignChoice(row["experiment_id"], f"{plan['name']} · Revision {row['revision']}",
                                   registered_run_id(row), group, aliases, demo))
    return rows


def select_campaigns(question, available, selected=()):
    indexed = {row.experiment_id: row for row in available}
    if any(value not in indexed for value in selected) or len(set(selected)) != len(selected):
        raise QuestionScope("Choose different saved experiments from the campaign list.")
    text = f" {normalized(question)} "
    positions = {}
    for row in available:
        for name in (row.experiment_id, row.run_id, row.title, *row.aliases):
            phrase = normalized(name)
            if phrase:
                for match in re.finditer(r"(?<= )" + re.escape(phrase) + r"(?= )", text):
                    positions.setdefault(match.span(), set()).add(row.experiment_id)
    names = []
    occupied = []
    for (start, end), matches in sorted(positions.items(), key=lambda item: (item[0][0] - item[0][1], item[0][0])):
        if any(start < other_end and end > other_start for other_start, other_end in occupied):
            continue
        if len(matches) > 1:
            matches = matches.intersection(selected)
            if len(matches) != 1:
                raise QuestionScope("More than one saved experiment matches that name. Choose the campaign and revision.")
        names.append((start, next(iter(matches))))
        occupied.append((start, end))
    mentioned = list(dict.fromkeys(key for _, key in sorted(names)))
    if selected and set(mentioned) - set(selected):
        raise QuestionScope("The question names an experiment outside your selection. Update the selection or ask by name.")
    ordinary = [row.experiment_id for row in available if not row.demo]
    both = re.search(r"\b(?:both(?: (?:saved|official))? (?:campaigns|experiments|tests)|the two (?:campaigns|experiments|tests))\b", text)
    all_saved = re.search(r"\b(?:all|every) (?:saved |registered )?(?:campaigns|experiments|tests)\b", text)
    result = list(selected) or mentioned
    if both and len(result) != 2:
        if not selected and len(ordinary) == 2 and set(result) <= set(ordinary):
            result = ordinary
        else:
            raise QuestionScope("Choose the two saved experiments to compare.")
    if all_saved and not selected:
        result = list(dict.fromkeys([*ordinary, *result]))
    if not result:
        raise QuestionScope("Name a saved campaign or pick one above. Select two experiments to compare them.")
    if len(result) > MAX_CAMPAIGNS:
        raise QuestionScope(f"Choose up to {MAX_CAMPAIGNS} experiments per question.")
    return [indexed[key] for key in result]


def window_bounds(window):
    if not window:
        return None, None
    start = date.fromisoformat(window[0])
    end = date.fromisoformat(window[1] or window[0])
    if end < start or end == date.max:
        raise QuestionScope("Choose a valid date range in chronological order.")
    return datetime.combine(start, time.min, LAB_ZONE), datetime.combine(end + timedelta(days=1), time.min, LAB_ZONE)


def make_record(campaign, ref, tool, phrase, values, sources, *, value=None, unit="", rollout=False):
    local_name = campaign.title
    url = (f"/campaigns/rollout/{campaign.experiment_id}" if rollout and campaign.experiment_id != EXPERIMENT_ID
           else f"/experiment?experiment_id={campaign.experiment_id}")
    return Record(f"{local_name} · {tool}", campaign.run_id, sources,
                  Claim(phrase.format(campaign=local_name), phrase.format(campaign=ref)),
                  tuple((key, str(item)) for key, item in values), url, value, unit)


def outcome_records(campaign, ref, report, gate, tool, metric, arm):
    sources = ("ml_experiments · registered plan", "ml_experiment_evaluations · mature result")
    if not report:
        reason = gate["reason"] if gate else "No verified evaluation has been saved."
        return make_record(campaign, ref, "Experiment results", "the verified results for {campaign} are unavailable",
                           (("Evaluation", reason),), sources)
    if tool == "decision":
        return decision_record(campaign, ref, report, arm, sources)
    selected = (arm,) if arm else ARMS
    data = report["arm_metrics"]
    fields = {"retained": ("retained_buyers", "retained buyer rate"), "opt_outs": ("opt_out_customers", "opt-out rate")}
    values = []
    for side in selected:
        stats = data[side]
        if metric == "margin":
            number = Fraction(stats["contribution_paise"], 100 * stats["assigned"])
            values.append((side, f"₹{float(number):.2f} per assigned customer", number))
        else:
            count, _ = fields[metric]
            number = Fraction(stats[count], stats["assigned"])
            values.append((side, f"{stats[count]} of {stats['assigned']} ({float(number):.1%})", number))
    label = "contribution per assigned customer" if metric == "margin" else fields[metric][1]
    details = ", ".join(f"{value} for {'control' if side == 'CONTROL' else 'variant ' + side}" for side, value, _ in values)
    return make_record(campaign, ref, label.capitalize(), f"the {label} in {{campaign}} was {details}",
                       [(side, amount) for side, amount, _ in values], sources,
                       value=values[0][2] if len(values) == 1 else None, unit=label)


def decision_record(campaign, ref, report, arm, sources):
    candidates = ", ".join(report["qualifying_variants"])
    if candidates:
        finding = f"qualified {candidates} for separate rollout approval"
    else:
        finding = f"kept all {report['rollout_reserve']} reserve customers on hold"
    values = [("Evaluation", report["rollout_status"]), ("Reserve customers", report["rollout_reserve"])]
    if result := report.get("discount_comparison"):
        gain = result["contribution_gain_inr"]
        interval = result["contribution_interval_inr"]
        labels = {"practical_profit": "the minimum profit improvement versus the same reminder",
                  "profit_evidence": "the profit uncertainty check", "profit_vs_control": "the profit floor versus no email",
                  "retained_buyers": "the retained-buyer safeguard", "opt_outs": "the opt-out cap"}
        failed = ", ".join(labels[key] for key in result["failed_checks"])
        outcome = f"missed {failed}" if failed else "passed all registered profit and safety checks"
        values.extend([("B minus A contribution per assigned customer", f"{gain:+.2f} INR"),
                       ("95% profit interval", f"{interval[0]:+.2f} to {interval[1]:+.2f} INR" if interval else "Unavailable"),
                       ("Profit and safety checks", outcome)])
        return make_record(campaign, ref, "Rollout decision", f"the evaluation for {{campaign}} {finding}; "
                           f"B changed contribution by {gain:+.2f} INR per assigned customer versus A and {outcome}",
                           values, sources)
    notes = []
    analysis = report["registered_rules"]["analysis"]
    guardrails = report["registered_rules"]["guardrails"]
    for side in (arm,) if arm else ("A", "B"):
        stats = report["arm_metrics"][side]
        control = report["arm_metrics"]["CONTROL"]
        comparison = report["comparisons_vs_control"][side]
        lift = comparison["retained_lift_percentage_points"]
        minimum = analysis["minimum_lift_percentage_points"]
        p = comparison["p_value"]
        cutoff = analysis["alpha_per_comparison"]
        values.extend(((f"{side} retained", f"{stats['retained_buyers']} of {stats['assigned']}"),
                       (f"{side} lift vs control", f"{lift:+.2f} percentage points (minimum {minimum:g})"),
                       (f"{side} statistical check", f"p={p:.4f} (cutoff {cutoff:g})")))
        failures = {
            "minimum_lift": f"its {lift:+.2f}-point lift missed the {minimum:g}-point target",
            "statistical_evidence": f"its p-value of {p:.4f} missed the {cutoff:g} statistical cutoff",
            "contribution": f"its margin difference was ₹{comparison['contribution_difference_per_assigned_inr']:.2f} per customer, below the ₹{guardrails['minimum_contribution_difference_per_assigned_customer_inr']:g} floor",
            "opt_outs": f"its opt-out rate of {stats['opt_out_rate']:.2%} exceeded the {guardrails['maximum_opt_out_share_of_assigned_treatment']:.1%} limit",
        }
        reasons = [failures[key] for key in comparison["failed_checks"]]
        notes.append(f"variant {side} cleared the registered checks" if not reasons else
                     f"variant {side} fell short because {' and '.join(reasons)}")
    values.append(("Control retained", f"{control['retained_buyers']} of {control['assigned']}"))
    return make_record(campaign, ref, "Rollout decision", f"the evaluation for {{campaign}} {finding} and found that {' and '.join(notes)}",
                       values, sources)


def simulation_activity(db, campaign, ref, metric, arm, window, plan):
    start, end = window_bounds(window)
    activity_sources = ("ml_simulation_events · distinct customers with a matching attempt", "ml_simulation_runs · saved outcome cutoff")
    coverage = db.execute("SELECT outcomes_through_exclusive FROM ml_simulation_runs WHERE run_id = %s AND experiment_id = %s",
                          (campaign.run_id, campaign.experiment_id)).fetchone()["outcomes_through_exclusive"]
    if end and (end > coverage or end <= datetime.fromisoformat(plan["eligible_as_of"])):
        return make_record(campaign, ref, "Simulated test activity",
                           "the saved test for {campaign} does not cover the requested dates",
                           (("Outcome cutoff (exclusive)", coverage.astimezone(LAB_ZONE).isoformat(sep=" ")),), activity_sources)
    result = db.execute("""
        WITH attempts AS (
            SELECT DISTINCT e.customer_id FROM ml_simulation_events e
            JOIN ml_simulation_runs r USING (run_id)
            JOIN ml_experiment_assignments a ON a.experiment_id = r.experiment_id AND a.customer_id = e.customer_id
            WHERE e.run_id = %(run)s AND r.experiment_id = %(experiment)s AND e.event_type = 'EMAIL_ATTEMPTED'
              AND (%(arm)s = '' OR a.arm = %(arm)s)
              AND (%(start)s::timestamptz IS NULL OR e.occurred_at >= %(start)s)
              AND (%(end)s::timestamptz IS NULL OR e.occurred_at < %(end)s)
        ), activity AS (
            SELECT e.customer_id, e.event_type FROM ml_simulation_events e JOIN attempts a USING (customer_id)
            JOIN ml_simulation_runs r USING (run_id)
            WHERE e.run_id = %(run)s AND e.occurred_at < r.outcomes_through_exclusive
              AND e.event_type IN ('DELIVERED', 'BOUNCED', 'OPENED', 'CLICKED')
        ) SELECT (SELECT count(*) FROM attempts) AS attempts,
                 count(DISTINCT customer_id) FILTER (WHERE event_type IN ('DELIVERED', 'BOUNCED')) AS known_outcomes,
                 count(DISTINCT customer_id) FILTER (WHERE event_type = 'DELIVERED') AS delivered,
                 count(DISTINCT customer_id) FILTER (WHERE event_type = 'BOUNCED') AS bounced,
                 count(DISTINCT customer_id) FILTER (WHERE event_type = 'OPENED') AS opened,
                 count(DISTINCT customer_id) FILTER (WHERE event_type = 'CLICKED') AS clicked
            FROM activity
    """, {"run": campaign.run_id, "experiment": campaign.experiment_id, "arm": arm, "start": start, "end": end}).fetchone()
    scope = f" for {arm}" if arm else ""
    period = f" for attempts from {window[0]} through {window[1] or window[0]}" if window else ""
    labels = {"attempts": "simulated email attempts", "delivered": "simulated deliveries", "opened": "simulated opens",
              "clicked": "simulated clicks", "bounce_rate": "simulated bounce rate"}
    count = result["bounced"] if metric == "bounce_rate" else result[metric]
    missing = result["attempts"] - result["known_outcomes"]
    value = count
    if metric == "bounce_rate":
        value = Fraction(count, result["attempts"]) if result["attempts"] and not missing else None
        if missing:
            amount = f"unavailable because {missing} attempts lack a saved delivery outcome"
        else:
            amount = f"{count} of {result['attempts']} attempts ({float(value):.2%})" if value is not None else "unavailable because there were zero attempts"
    else:
        amount = str(count)
        if missing and metric != "attempts":
            amount += f" with delivery outcomes unavailable for {missing} attempts"
            value = None
    label = labels[metric]
    return make_record(campaign, ref, "Simulated test activity", f"{{campaign}} recorded {label} of {amount}{scope}{period}",
                       ((label.capitalize(), amount), ("Filter", (scope + period).strip() or "All tested variants")),
                       activity_sources,
                       value=value, unit=label + scope + period)


def rollout_delivery(db, campaign, ref, metric, window):
    sources = ("ml_rollout_approvals · run and variant", "ml_rollout_jobs / ml_rollout_receipts · simulated queue and outcomes")
    if not table_exists(db, "ml_rollout_approvals") or not db.execute("""
        SELECT 1 FROM ml_rollout_approvals WHERE experiment_id = %s AND run_id = %s
    """, (campaign.experiment_id, campaign.run_id)).fetchone():
        return make_record(campaign, ref, "Simulated rollout", "{campaign} has no approved simulated rollout for this run",
                           (("Approval", "No record for the selected run"),), sources, rollout=True)
    start, end = window_bounds(window)
    counts = db.execute("""
        SELECT count(*) FILTER (WHERE j.state = 'QUEUED') AS queued,
               count(*) FILTER (WHERE j.state = 'RESERVED') AS reserved,
               count(*) FILTER (WHERE j.state = 'BLOCKED') AS blocked,
               count(r.request_key) AS attempts,
               count(*) FILTER (WHERE r.outcome = 'DELIVERED') AS delivered,
               count(*) FILTER (WHERE r.outcome = 'BOUNCED') AS bounced,
               count(*) FILTER (WHERE r.request_key IS NOT NULL AND r.outcome IS NULL) AS unknown
        FROM ml_rollout_jobs j LEFT JOIN ml_rollout_receipts r ON r.request_key = j.request_key AND r.mode = 'SIMULATED'
        WHERE j.experiment_id = %(experiment)s
          AND (%(start)s::timestamptz IS NULL OR r.attempted_at >= %(start)s)
          AND (%(end)s::timestamptz IS NULL OR r.attempted_at < %(end)s)
    """, {"experiment": campaign.experiment_id, "start": start, "end": end}).fetchone()
    period = f" from {window[0]} through {window[1] or window[0]}" if window else ""
    shown = ("queued", "reserved", "blocked", "attempts") if metric == "queue" else (metric,)
    labels = {"queued": "queued jobs", "reserved": "reserved jobs", "blocked": "blocked jobs",
              "attempts": "simulated rollout attempts", "delivered": "simulated rollout deliveries", "bounced": "simulated rollout bounces"}
    text = ", ".join(f"{counts[key]} {labels[key]}" for key in shown)
    values = [(labels[key].capitalize(), counts[key]) for key in shown]
    if metric != "queue":
        rows = db.execute("""
            SELECT r.request_key FROM ml_rollout_receipts r JOIN ml_rollout_jobs j USING (request_key)
            WHERE j.experiment_id = %(experiment)s AND r.mode = 'SIMULATED'
              AND (%(outcome)s = '' OR r.outcome = %(outcome)s)
              AND (%(start)s::timestamptz IS NULL OR r.attempted_at >= %(start)s)
              AND (%(end)s::timestamptz IS NULL OR r.attempted_at < %(end)s)
            ORDER BY r.attempted_at, r.request_key LIMIT 3
        """, {"experiment": campaign.experiment_id, "outcome": "" if metric == "attempts" else metric.upper(),
              "start": start, "end": end}).fetchall()
        if rows:
            values.append(("Sample receipt keys", ", ".join(row["request_key"] for row in rows)))
    if metric in {"delivered", "bounced"} and counts["unknown"]:
        text += f" with {counts['unknown']} attempt outcomes unavailable"
        values.append(("Outcomes unavailable", counts["unknown"]))
    return make_record(campaign, ref, "Simulated rollout", f"{{campaign}} recorded {text}{period}", values, sources,
                       value=None if metric == "queue" or counts["unknown"] else counts[metric],
                       unit=labels.get(metric, "") + period, rollout=True)


def run_lookups(url, selections, requests, window):
    """Each selected tool receives only locally resolved experiment IDs and validated filters."""
    records = []
    with read_postgres(url) as db:
        verified = {}
        for lookup in requests:
            ref, tool, metric, arm = (lookup[key] for key in ("campaign", "tool", "metric", "arm"))
            choice = selections[ref]
            if ref not in verified:
                experiment = read_experiment(db, choice.experiment_id)
                verified[ref] = (experiment, (read_evaluation(db, experiment, choice.run_id) or {}) if experiment else {})
            experiment, evaluation = verified[ref]
            report = evaluation.get("report")
            gate = evaluation.get("gate")
            if tool in {"decision", "results"} or not report:
                record = outcome_records(choice, ref, report, gate, tool, metric, arm)
            elif tool == "simulation_activity":
                record = simulation_activity(db, choice, ref, metric, arm, window, experiment["plan"])
            else:
                record = rollout_delivery(db, choice, ref, metric, window)
            records.append((lookup, record))
    return records
