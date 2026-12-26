"""Read the saved stage of a campaign and suggest the next staff action."""

from campaign_builder import campaign_state
from campaign_experiments import staff_experiments
from evaluate_experiment import VERSION as EVALUATOR_VERSION
from marketing_questions import table_exists
from register_experiment import digest
from simulate_experiment import registered_run_id


STARTERS = {
    "group_1": (
        "Repeat-buyer email test", "Compare a restock reminder with a discovery email for recent repeat buyers.",
        "Ready to restock your essentials?", "Take a moment to revisit the everyday items you like to keep on hand.",
        "Ideas for your next basket", "Explore a few fresh ideas to add to your next shop.",
    ),
    "group_2": (
        "Repeat-buyer browsing test", "Compare a simple restock reminder with a browsing invitation for repeat buyers with fewer app visits.",
        "Make your next restock simple", "Review your everyday essentials when you are ready to shop.",
        "Find a little shopping inspiration", "Browse at your own pace for ideas that fit your routine.",
    ),
    "group_3": (
        "Reconnect with less recent buyers", "Compare a restock reminder with fresh shopping ideas for less recent buyers who still browse.",
        "Revisit your everyday favorites", "Take another look at the familiar essentials you like to keep nearby.",
        "Browse ideas for a fresh routine", "Explore ideas for a future basket whenever the time feels right.",
    ),
}


def suggested_draft(group):
    fields = ("name", "objective", "subject_A", "body_A", "subject_B", "body_B")
    return dict(zip(fields, STARTERS[group], strict=True))


def saved_progress(db, campaigns):
    keys = {(row["campaign_id"], row["revision"]) for row in campaigns if campaign_state(row) == "Scheduled"}
    if not keys:
        return {}
    experiments = [row for row in staff_experiments(db) if (row["campaign_id"], row["revision"]) in keys]
    if not experiments:
        return {}
    runs = {registered_run_id(row): row for row in experiments}
    progress = {(row["campaign_id"], row["revision"]): {"experiment_id": row["experiment_id"]}
                for row in experiments}
    if table_exists(db, "ml_experiment_evaluations"):
        reports = db.execute("""
            SELECT r.run_id, r.experiment_id, r.results_sha256, e.report
            FROM ml_simulation_runs r LEFT JOIN ml_experiment_evaluations e
              ON e.run_id = r.run_id AND e.evaluator_version = %s
            WHERE r.run_id = ANY(%s)
        """, (EVALUATOR_VERSION, list(runs))).fetchall()
        for saved in reports:
            row = runs[saved["run_id"]]
            entry = progress[row["campaign_id"], row["revision"]]
            entry["has_run"] = True
            report = saved["report"]
            if (report and report["experiment_id"] == saved["experiment_id"] == row["experiment_id"]
                    and report["plan_sha256"] == digest(row["plan"])
                    and report["simulation_results_sha256"] == saved["results_sha256"]):
                entry["report"] = report
    if table_exists(db, "ml_rollout_approvals"):
        approved = db.execute("""
            SELECT a.experiment_id, a.run_id, a.evaluation_sha256,
                count(*) FILTER (WHERE j.state IN ('QUEUED', 'RESERVED')) AS outstanding
            FROM ml_rollout_approvals a LEFT JOIN ml_rollout_jobs j USING (experiment_id)
            WHERE a.run_id = ANY(%s) GROUP BY a.experiment_id, a.run_id, a.evaluation_sha256
        """, (list(runs),)).fetchall()
        for saved in approved:
            row = runs[saved["run_id"]]
            entry = progress[row["campaign_id"], row["revision"]]
            if entry.get("report") and digest(entry["report"]) == saved["evaluation_sha256"]:
                entry["outstanding"] = saved["outstanding"]
    return progress


def next_step(campaign, progress=None, *, latest=True):
    page = f"/campaigns/{campaign['campaign_id']}"
    state = campaign_state(campaign)
    if not latest:
        return state, "This is a past revision. Open the current campaign to act.", page
    if state == "Draft":
        return state, "A manager can request approval for this draft.", f"{page}#campaign-review"
    if state == "Awaiting approval":
        return state, "An approver can review the audience and emails, then approve or return the draft.", f"{page}#campaign-review"
    if state == "Rejected":
        return state, "An analyst or manager can use the review note to create a new revision.", f"{page}#campaign-review"
    if state == "Approved":
        return state, "A manager can schedule the test plan.", f"{page}#campaign-review"
    if not progress:
        return state, "A manager can register the test and assign eligible customers.", f"{page}#campaign-experiment"
    experiment_id = progress["experiment_id"]
    results = f"/experiment?experiment_id={experiment_id}"
    rollout = f"/campaigns/rollout/{experiment_id}"
    report = progress.get("report")
    if not report:
        if progress.get("has_run"):
            return "Results pending", "Open the experiment to see what is holding up the decision.", results
        return "Experiment registered", "An analyst or manager can run the simulation and evaluate it.", results
    if not report["qualifying_variants"]:
        return "Rollout on hold", "Review why neither email qualified. The reserve stays on hold.", results
    if "outstanding" not in progress:
        return "Ready for rollout review", "An approver can review the qualifying result and approve a simulated rollout.", rollout
    if progress["outstanding"]:
        return "Simulated rollout approved", "A manager can process the approved queue.", rollout
    return "Simulated rollout complete", "Review the final simulated attempts and blocks.", rollout
