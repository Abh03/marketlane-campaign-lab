"""Read-only answers for the dashboard's guided marketing questions."""

import csv
import re
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from classroom_delivery import link_routes
from draft_store import connect
from evaluate_experiment import EvaluationUnavailable, checked_run
from inspect_beauty_audience import ASSIGNMENTS, SEGMENTATION, SOURCE
from preview_campaign import EXCLUSION_LABELS, REGISTRATION_CONTACTS_SQL, SUPPORT_FIRST_GUIDANCE
from register_experiment import EXPERIMENT_ID, digest, read_experiment
from simulate_experiment import BASELINE_RUN


QUESTIONS = {
    "scale": "Which message should scale?",
    "exclusion": "Why was a customer excluded?",
    "sends": "What did we send on a date or date range?",
    "funnel": "Who responded in the simulation?",
    "classroom": "Which classroom emails were accepted or acted on?",
    "pending": "Which classroom sends are pending or failed?",
    "summary": "Summarize the rollout decision and rehearsal",
}
GROUP_NAMES = {
    "group_1": "Recent repeat buyers",
    "group_2": "Repeat buyers with fewer app visits",
    "group_3": "Less recent buyers who still browse",
}
ARMS = {"A": "A", "B": "B", "CONTROL": "No-email control", "ROLLOUT": "Rollout reserve"}
CLASSROOM_LISTS = {"classmates": "Classmates", "rehearsal": "Personal inbox rehearsal"}
DELIVERY_STATES = {
    "APPROVED": "Approved to send",
    "IN_FLIGHT": "Attempt in progress",
    "ACCEPTED": "Accepted by provider",
    "REPLIED": "Recipient reply confirmed",
    "REJECTED": "Rejected by provider",
    "UNCERTAIN": "Provider status unconfirmed",
    None: "Awaiting approval",
}
FUNNEL_STAGES = {
    "EMAIL_ATTEMPTED": "Attempted", "DELIVERED": "Delivered", "BOUNCED": "Bounced",
    "OPENED": "Opened", "CLICKED": "Clicked", "OPTED_OUT": "Opted out",
    "PURCHASED": "Bought", "REFUNDED": "Refunded by cutoff", "NO_INTERACTION": "No email interaction",
}
LAB_ZONE = ZoneInfo("Asia/Kolkata")


@dataclass
class Answer:
    summary: str
    mode: str = ""
    evidence: tuple = ()
    columns: tuple = ()
    rows: tuple = ()
    detail: str = ""
    record_columns: tuple = ()
    records: tuple = ()


@dataclass(frozen=True)
class SummarySection:
    key: str
    title: str
    facts: dict[str, str]
    source: Answer


@contextmanager
def read_postgres(url):
    with connect(url) as db:
        db.read_only = True
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        yield db


@contextmanager
def read_snapshot():
    with closing(sqlite3.connect(SOURCE.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        yield db


def table_exists(db, name):
    return db.execute("SELECT to_regclass(%s) IS NOT NULL AS ready", (name,)).fetchone()["ready"]


def read_evaluation(db, experiment=None, run_id=BASELINE_RUN):
    if experiment is None:
        experiment = read_experiment(db) if table_exists(db, "ml_experiments") else None
    if not experiment:
        return None
    try:
        run, _, _ = checked_run(db, experiment, run_id)
    except EvaluationUnavailable as error:
        return {"report": None, "gate": error.result}
    if not table_exists(db, "ml_experiment_evaluations"):
        return None
    saved = db.execute("""
        SELECT e.report, e.evaluated_at, e.evaluator_version
        FROM ml_experiment_evaluations e
        WHERE e.run_id = %s
        ORDER BY e.evaluated_at DESC, e.evaluator_version DESC LIMIT 1
    """, (run_id,)).fetchone()
    if saved and (saved["report"]["experiment_id"] != experiment["experiment_id"]
                  or saved["report"]["simulation_results_sha256"] != run["results_sha256"]
                  or saved["report"]["plan_sha256"] != digest(experiment["plan"])):
        return {"report": None, "gate": {
            "evaluation_status": "BLOCKED_INTEGRITY", "reason": "The saved decision does not match the run and plan.",
            "run_id": run_id,
        }}
    return saved


def experiment_records(db, *, include_evaluation=True):
    experiment = read_experiment(db) if table_exists(db, "ml_experiments") else None
    return experiment, read_evaluation(db, experiment) if experiment and include_evaluation else None


def lab_time(value, zone=LAB_ZONE):
    if value is None:
        return "—"
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.astimezone(zone).strftime("%d %b %Y %H:%M %Z") if value.tzinfo else value.isoformat(sep=" ")


def rollout_answer(experiment, evaluation, group):
    plan = experiment["plan"] if experiment else None
    evidence = (f"ml_experiments · {EXPERIMENT_ID}",)
    if not plan or plan["audience"]["segment_id"] != group:
        return Answer("There is no saved experiment for this group.", "SIMULATED", evidence)
    evidence += (f"Saved audience · {plan['audience']['segment_run_id']} / {group}",
                 f"ml_experiment_evaluations · {BASELINE_RUN}")
    if not evaluation or not evaluation["report"]:
        gate = evaluation.get("gate") if evaluation else None
        if not gate:
            return Answer("The experiment is registered. Its evaluation is still pending.", "SIMULATED", evidence)
        evidence += (f"ml_simulation_runs · {gate['run_id']}",)
        if gate["evaluation_status"] == "PENDING_MATURITY":
            evidence += (f"Registered refund cutoff · {lab_time(gate['maturity_exclusive'])}",
                         f"Saved outcome coverage · {lab_time(gate['outcomes_through_exclusive']) if gate['outcomes_through_exclusive'] else 'Unknown'}")
        if gate["evaluation_status"] == "BLOCKED_ALLOCATION":
            rows = tuple((ARMS.get(arm, arm), gate["expected_counts"].get(arm, 0), count)
                         for arm, count in gate["observed_counts"].items())
            detail = (f"Source: {gate['allocation_source']}. Missing customers: {gate['missing_customers']}. "
                      f"Unexpected rows: {gate['unexpected_rows']}. Changed arms: {gate['changed_arms']}.")
            return Answer(gate["reason"], "SIMULATED", evidence, ("Group", "Planned", "Observed"), rows, detail)
        return Answer(gate["reason"], "SIMULATED", evidence)
    report = evaluation["report"]
    rules = report["registered_rules"]
    analysis = rules["analysis"]
    guardrails = rules["guardrails"]
    evidence += (f"Saved evaluation · {evaluation['evaluator_version']} / {lab_time(evaluation['evaluated_at'])}",
                 f"Purchase window · {lab_time(plan['eligible_as_of'])} to "
                 f"{lab_time(plan['purchase_window_end_exclusive'])} (end excluded)",
                 f"Refund cutoff · {lab_time(report['maturity_exclusive'])} (end excluded)")
    if report["rollout_status"] == "HOLD":
        summary = f"Neither message qualifies for rollout. All {report['rollout_reserve']} reserve customers are on hold."
    else:
        candidates = ", ".join(report["qualifying_variants"])
        summary = f"{candidates} cleared the saved checks. Rollout awaits human approval."
    rows = []
    variants = experiment["draft_snapshot"]["variants"]
    for arm in ("A", "B", "CONTROL"):
        metrics = report["arm_metrics"][arm]
        comparison = report["comparisons_vs_control"].get(arm)
        buyers = f"{metrics['retained_buyers']} / {metrics['assigned']} ({metrics['retained_rate']:.1%})"
        margin = f"₹{metrics['contribution_per_assigned_inr']:.2f}"
        opt_outs = f"{metrics['opt_out_customers']} ({metrics['opt_out_rate']:.1%})"
        if comparison:
            low, high = comparison["newcombe_interval_percentage_points"]
            lift = f"{comparison['retained_lift_percentage_points']:+.1f} pp ({low:+.2f} to {high:+.2f})"
            p_value = f"{comparison['p_value']:.4f}"
            decision = comparison["decision"].replace("_", " ").capitalize()
        else:
            lift, p_value, decision = "Baseline", "—", "—"
        label = f"{arm} · {variants[arm]['theme']} email" if arm in variants else ARMS[arm]
        rows.append((label, buyers, lift, p_value, margin, opt_outs, decision))
    detail = (
        "Retained buyers still had a paid purchase at the refund cutoff. Rates use all assigned customers. "
        f"Lift is the difference from control in percentage points (pp), with a {1 - analysis['alpha_per_comparison']:.1%} "
        f"interval showing uncertainty. The registered checks require at least {analysis['minimum_lift_percentage_points']} pp of lift, "
        f"a Fisher p-value of {analysis['alpha_per_comparison']} or less, "
        f"a margin change of at least ₹{guardrails['minimum_contribution_difference_per_assigned_customer_inr']:g} per assigned customer, "
        f"and at most {guardrails['maximum_opt_out_share_of_assigned_treatment']:.0%} opt-outs."
    )
    return Answer(summary, report["mode"], evidence,
                  ("Group", "Retained buyers", "Lift vs. control (interval)", "Fisher p-value",
                   "Margin per customer", "Opt-outs", "Decision"), tuple(rows), detail)


def exclusion_answer(db, plan, customer):
    evidence = (f"ml_experiments and ml_experiment_assignments · {EXPERIMENT_ID}",)
    if not customer:
        return Answer("Enter a customer ID to check the saved audience screen.", "SIMULATED")
    if not re.fullmatch(r"CU[0-9]{6}", customer):
        return Answer("Use a customer ID in the form CU000123.", "SIMULATED")
    if not plan:
        return Answer("There is no saved registration to check this customer against.", "SIMULATED", evidence)
    audience = plan["audience"]
    with ASSIGNMENTS.open(encoding="utf-8-sig", newline="") as file:
        member = next((row for row in csv.DictReader(file) if row["customer_id"] == customer), None)
    evidence += (f"Customer · {customer}", f"Saved audience · {audience['segment_run_id']} / {audience['segment_id']}")
    if not member or member["run_id"] != audience["segment_run_id"]:
        return Answer("This customer has no membership record in the registered segmentation run.", "SIMULATED", evidence)
    if member["segment_id"] != audience["segment_id"]:
        return Answer(f"The customer belongs to {member['segment_id']}. This experiment uses {audience['segment_id']}.",
                      "SIMULATED", evidence)
    assignment = db.execute("""
        SELECT arm FROM ml_experiment_assignments WHERE experiment_id = %s AND customer_id = %s
    """, (EXPERIMENT_ID, customer)).fetchone()
    assignment_summary = assignment_detail = ""
    if assignment:
        arm = assignment["arm"]
        assignment_summary = f"This customer was included and assigned to {ARMS[arm]}."
        assignment_detail = {"CONTROL": "The control group was assigned to receive no email.",
                             "ROLLOUT": "The reserve is outside the tested groups."}.get(
                                 arm, "Assignment records experiment membership. Simulated attempts and delivery are recorded separately.")
    with read_snapshot() as source:
        timing = dict(source.execute("SELECT key, value FROM metadata WHERE key IN ('experiment_start', 'timezone')"))
        start = datetime.fromisoformat(timing["experiment_start"]).replace(tzinfo=ZoneInfo(timing["timezone"]))
        if start != datetime.fromisoformat(plan["eligible_as_of"]):
            message = "The saved contact snapshot does not match the registered screening time."
            return Answer(assignment_summary or message, "SIMULATED", evidence, detail=message if assignment else "")
        source.execute("CREATE TEMP TABLE segment_membership (customer_id TEXT PRIMARY KEY, segment TEXT)")
        source.execute("INSERT INTO segment_membership VALUES (?, ?)", (customer, member["segment_id"]))
        source.execute((SEGMENTATION / "customer_contact_snapshot.sql").read_text(encoding="utf-8"))
        screen = source.execute("SELECT * FROM customer_contact_snapshot").fetchone()
        if assignment and not screen["open_support"]:
            return Answer(assignment_summary, "SIMULATED", evidence, detail=assignment_detail)
        extra = source.execute(REGISTRATION_CONTACTS_SQL).fetchone() if screen["email_pass"] else None
        reasons = exclusion_reasons(source, screen, extra, timing["experiment_start"])
    evidence += (f"Official SQLite contact snapshot · {lab_time(start)}",
                 "customer_contact_snapshot.sql · channel_consents, support_tickets, suppression_list and campaign_deliveries")
    summary = ("The saved registration screen found these exclusion reasons."
               if reasons else "The customer has no assignment. The saved screen does not show why.")
    if assignment:
        summary = f"{assignment_summary} The saved screen blocks promotional email because of an open support case."
    detail = "These checks describe the saved lab start. Current contact eligibility requires a fresh check."
    if screen["open_support"]:
        detail = f"{SUPPORT_FIRST_GUIDANCE} {detail}"
    return Answer(summary, "SIMULATED", evidence, ("Reason", "Supporting records"), tuple(reasons), detail)


def exclusion_reasons(source, screen, extra, start):
    params = {"customer": screen["customer_id"], "start": start}
    reasons = []
    if not screen["email_opt_in"]:
        consent = source.execute("""
            SELECT consent_id, status FROM channel_consents
            WHERE customer_id = :customer AND channel = 'EMAIL' AND effective_at <= :start
        """, params).fetchone()
        record = f"{consent['consent_id']} · {consent['status']}" if consent else "No email consent row effective at lab start"
        reasons.append((EXCLUSION_LABELS["email_opt_in"], record))
    if screen["open_support"]:
        tickets = source.execute("""
            SELECT ticket_id FROM support_tickets WHERE customer_id = :customer AND opened_at <= :start
              AND (resolved_at IS NULL OR resolved_at > :start) ORDER BY ticket_id
        """, params)
        reasons.append((EXCLUSION_LABELS["open_support"], ", ".join(row["ticket_id"] for row in tickets)))
    if screen["email_suppressed"]:
        blocks = source.execute("""
            SELECT suppression_id FROM suppression_list WHERE customer_id = :customer
              AND effective_at <= :start AND channel IN ('EMAIL', 'ALL') ORDER BY suppression_id
        """, params)
        reasons.append((EXCLUSION_LABELS["email_suppressed"], ", ".join(row["suppression_id"] for row in blocks)))
    if screen["email_capped"]:
        deliveries = source.execute("""
            SELECT delivery_id FROM campaign_deliveries JOIN message_variants USING (variant_id)
            WHERE customer_id = :customer AND channel = 'EMAIL'
              AND sent_at >= datetime(:start, '-7 days') AND sent_at < :start ORDER BY delivery_id
        """, params)
        reasons.append((EXCLUSION_LABELS["email_capped"], ", ".join(row["delivery_id"] for row in deliveries)))
    if extra and not extra["lab_email"]:
        reasons.append(("No eligible synthetic email address", "channel_consents · synthetic address check"))
    if extra and not extra["outside_quiet_hours"]:
        reasons.append(("Outside the permitted send hours at registration", "customer_preferences · saved quiet hours"))
    return reasons


def sends_answer(db, day, mode, end_day=""):
    if not day:
        return Answer("Choose a start date to look up saved send attempts.")
    try:
        if any(not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) for value in (day, end_day or day)):
            raise ValueError
        start = date.fromisoformat(day)
        last = date.fromisoformat(end_day or day)
        end = last + timedelta(days=1)
    except (ValueError, OverflowError):
        return Answer("Choose a valid date.")
    if last < start:
        return Answer("The end date must be on or after the start date.")
    period = "this date" if start == last else "this date range"
    dates = f"{start:%d %b %Y}" if start == last else f"{start:%d %b %Y} to {last:%d %b %Y} inclusive"
    evidence = (f"Business dates · {dates}, Asia/Kolkata",
                f"Query window · {start.isoformat()} 00:00 to {end.isoformat()} 00:00 (end excluded)")
    if mode == "history":
        with read_snapshot() as source:
            records = source.execute("""
                SELECT d.campaign_id, d.variant_id, v.version, v.channel, d.provider_status,
                       COUNT(*) AS attempts, MIN(d.delivery_id) AS source_id
                FROM campaign_deliveries d JOIN message_variants v USING (variant_id, campaign_id)
                WHERE d.mode = 'OFFLINE_SYNTHETIC' AND d.sent_at >= ? AND d.sent_at < ?
                GROUP BY d.campaign_id, d.variant_id, v.version, v.channel, d.provider_status
                ORDER BY d.campaign_id, d.variant_id, d.provider_status
            """, (start.isoformat(), end.isoformat())).fetchall()
        return send_totals(records, "OFFLINE_SYNTHETIC", period, evidence + (
            "Official SQLite · campaign_deliveries.sent_at and message_variants.version",
            "Count one attempt per delivery_id. The table shows one example ID per group.",
        ), ("Campaign", "Variant", "Version", "Channel", "Saved status", "Attempts", "Example delivery ID"))
    if mode == "simulation":
        evidence += (f"ml_simulation_events · {BASELINE_RUN} / EMAIL_ATTEMPTED",
                     f"ml_experiments and ml_experiment_assignments · {EXPERIMENT_ID} / registered message snapshot",
                     "Count one simulated attempt per event_id. The table shows one example ID per group.")
        if not has_run(db):
            return Answer("The baseline simulation is unavailable.", "SIMULATED", evidence)
        records = db.execute("""
            SELECT a.arm, COUNT(*) AS attempts, MIN(e.event_id) AS source_id
            FROM ml_simulation_events e JOIN ml_simulation_runs r USING (run_id)
            JOIN ml_experiment_assignments a ON a.experiment_id = r.experiment_id AND a.customer_id = e.customer_id
            WHERE e.run_id = %s AND r.experiment_id = %s AND e.event_type = 'EMAIL_ATTEMPTED'
              AND e.occurred_at >= %s AND e.occurred_at < %s
            GROUP BY a.arm ORDER BY a.arm
        """, (BASELINE_RUN, EXPERIMENT_ID, datetime.combine(start, datetime.min.time(), LAB_ZONE),
              datetime.combine(end, datetime.min.time(), LAB_ZONE))).fetchall()
        return send_totals(records, "SIMULATED", period, evidence, ("Variant", "Attempts", "Example event ID"))
    return Answer("Choose either student pack history or the project simulation.")


def send_totals(records, mode, period, evidence, columns):
    attempts = sum(row["attempts"] for row in records)
    summary = (f"{attempts:,} saved send attempts on {period}." if attempts else
               f"No send attempts are recorded for {period} in this source.")
    rows = tuple(tuple(row.values()) if isinstance(row, dict) else tuple(row) for row in records)
    return Answer(summary, mode, evidence, columns, rows,
                  "An attempt is recorded separately from delivery, a bounce or a later recipient action.")


def has_run(db):
    return table_exists(db, "ml_simulation_runs") and db.execute("""
        SELECT 1 FROM ml_simulation_runs WHERE run_id = %s AND experiment_id = %s
    """, (BASELINE_RUN, EXPERIMENT_ID)).fetchone() is not None


def funnel_answer(db, plan, evaluation, stage):
    evidence = (f"ml_simulation_events and ml_simulation_customers · {BASELINE_RUN}",
                f"ml_experiment_assignments · {EXPERIMENT_ID}")
    if not plan or not has_run(db):
        return Answer("The baseline simulation is unavailable.", "SIMULATED", evidence)
    gate = evaluation.get("gate") if evaluation else None
    if gate and gate["evaluation_status"].startswith("BLOCKED_"):
        return Answer(gate["reason"], "SIMULATED", evidence)
    if stage and stage not in FUNNEL_STAGES:
        return Answer("Choose a response stage from the list.", "SIMULATED", evidence)
    start = plan["eligible_as_of"]
    purchase_end = plan["purchase_window_end_exclusive"]
    maturity = plan["refund_maturity_end_exclusive"]
    events = db.execute("""
        SELECT a.arm, c.customer_id, e.event_type, e.event_id
        FROM ml_simulation_customers c
        JOIN ml_experiment_assignments a USING (experiment_id, customer_id)
        LEFT JOIN ml_simulation_events e ON e.run_id = c.run_id AND e.customer_id = c.customer_id
          AND e.occurred_at >= %(start)s
          AND (
            (e.event_type <> 'REFUNDED' AND e.occurred_at < %(purchase_end)s)
            OR (e.event_type = 'REFUNDED' AND e.occurred_at < %(maturity)s AND EXISTS (
                SELECT 1 FROM ml_simulation_events p WHERE p.run_id = e.run_id AND p.event_id = e.purchase_event_id
                AND p.event_type = 'PURCHASED' AND p.occurred_at >= %(start)s AND p.occurred_at < %(purchase_end)s
            ))
          )
        WHERE c.run_id = %(run)s AND c.experiment_id = %(experiment)s AND a.arm IN ('A', 'B', 'CONTROL')
        ORDER BY a.arm, c.customer_id, e.event_id
    """, {"run": BASELINE_RUN, "experiment": EXPERIMENT_ID, "start": datetime.fromisoformat(start),
          "purchase_end": datetime.fromisoformat(purchase_end), "maturity": datetime.fromisoformat(maturity)}).fetchall()
    members = {arm: {} for arm in ("A", "B", "CONTROL")}
    for row in events:
        seen = members[row["arm"]].setdefault(row["customer_id"], {})
        if row["event_type"]:
            seen.setdefault(row["event_type"], []).append(row["event_id"])
    counts = {key: [] for key in FUNNEL_STAGES}
    examples = []
    for arm, customers in members.items():
        for seen in customers.values():
            if "DELIVERED" in seen and not seen.keys() & {"OPENED", "CLICKED", "OPTED_OUT"}:
                seen["NO_INTERACTION"] = seen["DELIVERED"]
        for key in counts:
            counts[key].append(sum(key in seen for seen in customers.values()))
        if stage:
            examples.extend((ARMS[arm], customer, ", ".join(seen[stage]))
                            for customer, seen in customers.items() if stage in seen)
    rows = [("Assigned in this run", *(len(group) for group in members.values()))]
    rows.extend((FUNNEL_STAGES[key], *values) for key, values in counts.items())
    if evaluation and evaluation["report"]:
        rows.append(("Retained buyers", *(evaluation["report"]["arm_metrics"][arm]["retained_buyers"] for arm in members)))
        evidence += (f"Retained buyers · ml_experiment_evaluations / {evaluation['evaluator_version']}",)
    evidence += (f"Email activity and purchases · {lab_time(start)} to {lab_time(purchase_end)} (end excluded)",
                 f"Refund cutoff · {lab_time(maturity)} (end excluded)")
    summary = "Simulated email activity and purchases by assigned group."
    if stage:
        summary = f"{len(examples)} distinct customers in “{FUNNEL_STAGES[stage]}”."
        if len(examples) > 50:
            summary += " Showing the first 50 matching customers."
    detail = (
        "Count each customer once per stage. A customer can appear in several stages. No email interaction means a delivered "
        "email with no saved open, click or opt-out in the window. The event ID for that stage is the delivery record. "
        "The no-email control can buy organically. Refunds count only for purchases in the window."
    )
    if not evaluation or not evaluation["report"]:
        detail += " Retained-buyer counts are unavailable until an evaluation is saved."
        if gate and gate["evaluation_status"] == "PENDING_MATURITY":
            detail += " Activity is provisional until the registered refund window is complete."
    return Answer(summary, "SIMULATED", evidence, ("Distinct customers", "A", "B", "No-email control"),
                  tuple(rows), detail, ("Group", "Customer ID", "Supporting event IDs"), tuple(examples[:50]))


def classroom_records(db, scope="rehearsal"):
    tables = ("ml_classroom_recipients", "ml_classroom_approvals", "ml_classroom_deliveries", "ml_classroom_links")
    if not all(table_exists(db, name) for name in tables):
        return None
    routes = link_routes(scope)
    approvals = {row["fixture_id"]: row for row in db.execute("""
        SELECT fixture_id, approved_at, mode, copy FROM ml_classroom_approvals WHERE fixture_id = ANY(%s)
    """, (list(routes.values()),)).fetchall()}
    recipients = db.execute("""
        SELECT r.alias, r.persona->>'segment_id' AS segment_id, route.fixture_id,
               r.consented_at, r.opted_out_at, d.status, d.attempted_at, d.accepted_at, d.replied_at,
               d.delivery_outcome, d.scheduled_for,
               (SELECT MAX(l.used_at) FROM ml_classroom_links l
                WHERE l.alias = d.alias AND l.fixture_id = d.fixture_id AND l.action = 'catalog') AS visited_at
        FROM ml_classroom_recipients r
        LEFT JOIN unnest(%s::text[], %s::text[]) AS route(segment_id, fixture_id)
          ON route.segment_id = r.persona->>'segment_id'
        LEFT JOIN ml_classroom_deliveries d ON d.alias = r.alias AND d.fixture_id = route.fixture_id
        ORDER BY r.alias
    """, (list(routes), list(routes.values()))).fetchall()
    return approvals, recipients


def classroom_answer(data, scope, pending):
    fixture_ids = ", ".join(link_routes(scope).values())
    evidence = (f"{CLASSROOM_LISTS[scope]} · {fixture_ids}",
                "ml_classroom_approvals, ml_classroom_deliveries, ml_classroom_links and ml_classroom_recipients",
                "Provider delivery updates · ml_classroom_provider_events",
                "Delivery record key · fixture ID plus recipient alias")
    if data is None:
        return Answer("Records for this classroom list are unavailable.", "LIVE_TEST", evidence)
    approvals, recipients = data
    evidence += tuple(f"Saved fixture approval · {key} · {lab_time(row['approved_at'])}"
                      for key, row in (approvals or {}).items()) or ("Saved fixture approval · None recorded",)
    mode = "LIVE_TEST"
    if pending:
        rows = []
        for row in recipients:
            outcome = row.get("delivery_outcome")
            if row["status"] in {"ACCEPTED", "REPLIED"} and outcome not in {"BOUNCED", "FAILED", "SUPPRESSED", "DELAYED"}:
                continue
            state = DELIVERY_STATES[row["status"]]
            if outcome:
                state = f"Provider reported {outcome.lower()}"
            if row["status"] in {None, "APPROVED"}:
                if row["opted_out_at"]:
                    state = "Blocked by opt-out"
                elif not row["consented_at"]:
                    state = "Waiting for verification and consent"
                elif row.get("scheduled_for"):
                    state = f"Queued for {lab_time(row['scheduled_for'])} after quiet hours"
            rows.append((row["alias"], state, lab_time(row["attempted_at"])))
        summary = (f"{len(rows)} recipients with pending, blocked, rejected or unconfirmed sends."
                   if rows else "No pending, blocked, rejected or unconfirmed sends are recorded for this list.")
        detail = "An in-progress or unconfirmed attempt needs provider reconciliation. This page only reports its saved state."
        return Answer(summary, mode, evidence, ("Alias", "Send status", "Attempt time"), tuple(rows), detail)
    accepted = sum(row["accepted_at"] is not None for row in recipients)
    visited = sum(row["visited_at"] is not None for row in recipients)
    opt_outs = sum(row["opted_out_at"] is not None for row in recipients)
    summary = (f"The provider accepted {accepted} demo emails. {visited} recipients visited the catalog and {opt_outs} opted out."
               if recipients else "No recipients are enrolled in this classroom list.")
    rows = tuple((row["alias"], DELIVERY_STATES[row["status"]], row.get("delivery_outcome") or "Unconfirmed",
                  lab_time(row["accepted_at"]),
                  lab_time(row["visited_at"]), lab_time(row["replied_at"]), lab_time(row["opted_out_at"]))
                 for row in recipients)
    detail = "Provider acceptance and mail-server delivery are separate. Catalog visits and replies record recipient actions. Purchases are unavailable."
    return Answer(summary, mode, evidence,
                  ("Alias", "Send status", "Delivery outcome", "Accepted", "Catalog visit", "Reply", "Opt-out"), rows, detail)


def rollout_rehearsal_sections(experiment, evaluation, rehearsal):
    group = experiment["plan"]["audience"]["segment_id"] if experiment else ""
    rollout = rollout_answer(experiment, evaluation, group)
    facts = {"decision": rollout.summary}
    if evaluation and evaluation["report"]:
        report = evaluation["report"]
        b = report["arm_metrics"]["B"]
        control = report["arm_metrics"]["CONTROL"]
        comparison = report["comparisons_vs_control"]["B"]
        alpha = report["registered_rules"]["analysis"]["alpha_per_comparison"]
        facts["retained"] = (
            f"Message B had {b['retained_buyers']} retained buyers out of {b['assigned']} ({b['retained_rate']:.1%}). "
            f"The no-email control had {control['retained_buyers']} out of {control['assigned']} "
            f"({control['retained_rate']:.1%})."
        )
        facts["evidence_check"] = (
            f"B’s Fisher p-value was {comparison['p_value']:.4f}. The registered cutoff was {alpha:g}. "
            f"B {'met' if comparison['checks']['statistical_evidence'] else 'missed'} that evidence check."
        )
    personal = classroom_answer(rehearsal, "rehearsal", pending=False)
    return (
        SummarySection("rollout", "Rollout decision", facts, rollout),
        SummarySection("rehearsal", "Personal inbox rehearsal", {
            "activity": personal.summary,
            "purchase_data": "The rehearsal records do not provide purchase or revenue evidence for the rollout decision.",
        }, personal),
    )
