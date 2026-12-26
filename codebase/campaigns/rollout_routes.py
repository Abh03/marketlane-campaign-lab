"""Staff approval, queue controls and receipts for simulated campaign rollouts."""

import re
from collections import Counter
from datetime import datetime
from uuid import UUID

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from campaign_routes import read_form
from draft_store import connect
from inspect_beauty_audience import SOURCE
from marketing_questions import lab_time, read_evaluation, read_postgres
from register_experiment import read_experiment
from rollout import EMAIL_COST, IST, approve_rollout, dispatch, frozen_message, status
from simulate_experiment import in_paise, registered_run_id
from staff import actor_for, audit


DEMO_ID = UUID("ffc7505b-02b4-4fb1-8083-3fa0e3a2369a")
MAX_BATCH = 50
PAGE_SIZE = 20
STATES = {"QUEUED": "Queued", "RESERVED": "Reserved", "SIMULATED": "Simulated attempt", "BLOCKED": "Blocked"}
OUTCOMES = {"DELIVERED": "Simulated delivery", "BOUNCED": "Simulated bounce"}
REASONS = {
    "EMAIL_CONSENT_REQUIRED": "Email consent is missing or was withdrawn",
    "INVALID_SIMULATED_ENDPOINT": "Invalid simulated address",
    "SUPPRESSED": "Contact is suppressed",
    "OPEN_SUPPORT": "Resolve the open support case first",
    "ACTIVE_CAMPAIGN_PROTECTION": "Another active experiment protects this control or reserve customer",
    "QUIET_HOURS_UNKNOWN": "Quiet hours are unavailable",
    "QUIET_HOURS": "Within the customer's quiet hours",
    "SIMULATED_OPT_OUT": "Customer opted out in the simulation",
    "PRIOR_EXPOSURE": "Customer already received this campaign",
    "FREQUENCY_CAP": "Seven-day email limit reached",
    "OFFER_TERMS_CHANGED": "Approved offer terms changed",
    "OFFER_OUTSIDE_VALID_DATES": "Offer is outside its valid dates",
    "OFFER_TERMS_INVALID": "Offer terms are invalid",
    "OFFER_PRODUCT_INELIGIBLE": "Product no longer meets the offer terms",
    "OUT_OF_STOCK": "Offer item is out of stock",
    "OFFER_BUDGET_EXHAUSTED": "Catalog subsidy budget exhausted",
    "CAMPAIGN_SUBSIDY_EXHAUSTED": "Campaign subsidy budget exhausted",
    "APPROVED_BUDGET_EXHAUSTED": "Approved rollout budget exhausted",
}


def campaign_context(db, experiment_id):
    link = db.execute("""
        SELECT l.campaign_id, l.revision FROM ml_campaign_experiments l
        JOIN ml_campaign_actions a USING (campaign_id, revision)
        JOIN ml_campaign_actions s USING (campaign_id, revision)
        WHERE l.experiment_id = %s AND a.action = 'APPROVE' AND s.action = 'SCHEDULE'
    """, (experiment_id,)).fetchone()
    if not link:
        raise HTTPException(404, "Approved campaign experiment unavailable.")
    experiment = read_experiment(db, experiment_id)
    if experiment["plan"]["mode"] != "SIMULATED":
        raise HTTPException(409, "This workflow requires a simulated campaign.")
    return link, experiment


def lab_clock(value):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", value, re.ASCII):
        raise ValueError("Enter a lab date and time in Asia/Kolkata.")
    try:
        return datetime.fromisoformat(value).replace(tzinfo=IST)
    except ValueError:
        raise ValueError("Enter a valid lab date and time in Asia/Kolkata.") from None


def rollout_budget(value):
    if not re.fullmatch(r"\d{1,9}(?:\.\d{1,2})?", value.strip(), re.ASCII):
        raise ValueError("Enter an INR budget with up to two decimal places.")
    return in_paise(value.strip())


def job_view(db, experiment_id, *, page, state):
    if state and state not in STATES:
        raise HTTPException(400, "Choose a valid queue status.")
    totals = db.execute("""
        SELECT count(*) AS total FROM ml_rollout_jobs WHERE experiment_id = %s AND (%s = '' OR state = %s)
    """, (experiment_id, state, state)).fetchone()["total"]
    pages = max(1, (totals + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(1, page), pages)
    jobs = db.execute("""
        SELECT j.customer_id, j.state, j.reason, j.checked_at, j.request_key, j.evidence, j.cost_paise, j.scheduled_for,
               r.attempted_at, r.outcome
        FROM ml_rollout_jobs j LEFT JOIN ml_rollout_receipts r USING (request_key)
        WHERE j.experiment_id = %s AND (%s = '' OR j.state = %s)
        ORDER BY j.customer_id LIMIT %s OFFSET %s
    """, (experiment_id, state, state, PAGE_SIZE, (page - 1) * PAGE_SIZE)).fetchall()
    outcomes = db.execute("""
        SELECT coalesce(r.outcome, 'UNKNOWN') AS outcome, count(*) AS customers
        FROM ml_rollout_receipts r JOIN ml_rollout_jobs j USING (request_key)
        WHERE j.experiment_id = %s GROUP BY 1
    """, (experiment_id,)).fetchall()
    latest = db.execute("SELECT max(checked_at) AS checked FROM ml_rollout_jobs WHERE experiment_id = %s",
                        (experiment_id,)).fetchone()["checked"]
    return {"rows": jobs, "page": page, "pages": pages, "outcomes": outcomes, "latest": latest, "filter": state}


def install_rollout_routes(app, templates):
    def page_url(experiment_id):
        return f"/campaigns/rollout/{experiment_id}"

    def show(request, experiment_id, staff, *, page=1, state="", error=None):
        with read_postgres(app.state.database_url) as db:
            link, experiment = campaign_context(db, experiment_id)
            run_id = registered_run_id(experiment)
            evaluation = read_evaluation(db, experiment, run_id)
            report = evaluation["report"] if evaluation else None
            queue = status(db, experiment_id)
            approval = queue.get("approval")
            view = job_view(db, experiment_id, page=page, state=state) if approval else None
        totals = Counter()
        committed = 0
        for row in queue.get("jobs", []):
            totals[row["state"]] += row["customers"]
            committed += row["budget_committed_paise"]
        candidates = report["qualifying_variants"] if report else []
        choices = {arm: frozen_message(experiment, arm)[0] for arm in candidates} if not approval else {}
        plan = experiment["plan"]
        is_demo = link["campaign_id"] == DEMO_ID
        default_budget = 3 * EMAIL_COST if is_demo else plan["counts"]["ROLLOUT"] * EMAIL_COST
        if plan.get("test_offer") and not is_demo:
            offer = plan["test_offer"]
            maximum_per_customer = in_paise(offer["terms"]["discount_cap_inr"] + offer["terms"]["shipping_subsidy_inr"])
            default_budget += min(offer["budget_paise"], plan["counts"]["ROLLOUT"] * maximum_per_customer)
        maturity = datetime.fromisoformat(plan["refund_maturity_end_exclusive"])
        suggested_clock = ((view["latest"] or approval["approved_at"]) if approval else maturity).astimezone(IST)
        return templates.TemplateResponse(request=request, name="rollout.html", status_code=409 if error else 200,
                                          headers={"Cache-Control": "no-store"}, context={
                                              "staff": staff, "plan": plan, "run_id": run_id, "experiment_id": experiment_id,
                                              "url": page_url(experiment_id), "report": report, "approval": approval,
                                              "choices": choices, "totals": totals, "committed": committed, "view": view,
                                              "candidates": candidates,
                                              "states": STATES, "outcomes": OUTCOMES, "reasons": REASONS, "is_demo": is_demo,
                                              "max_batch": MAX_BATCH, "lab_time": lab_time, "error": error,
                                              "clock": suggested_clock.strftime("%Y-%m-%dT%H:%M"),
                                              "budget": f"{default_budget / 100:.2f}" if default_budget else "",
                                          })

    @app.get("/campaigns/rollout/{experiment_id}", response_class=HTMLResponse)
    def campaign_rollout(request: Request, experiment_id: str, page: int = 1, state: str = ""):
        staff = actor_for(request, "READ_SIMULATED_ROLLOUT")
        return show(request, experiment_id, staff, page=page, state=state)

    @app.post("/campaigns/rollout/{experiment_id}/approve", response_class=HTMLResponse)
    async def campaign_approve_rollout(request: Request, experiment_id: str):
        form = await read_form(request)

        def approve():
            actor = actor_for(request, "APPROVE_SIMULATED_ROLLOUT", roles={"APPROVER"})
            try:
                at, budget = lab_clock(form.get("at", "")), rollout_budget(form.get("budget", ""))
                with connect(app.state.database_url) as db:
                    link, experiment = campaign_context(db, experiment_id)
                    approve_rollout(db, experiment_id, registered_run_id(experiment), form.get("variant", ""),
                                    budget, at, approved_by=actor["username"])
                    audit(db, actor, "APPROVE_SIMULATED_ROLLOUT", "ALLOWED", campaign_id=link["campaign_id"],
                          revision=link["revision"])
            except ValueError as error:
                return show(request, experiment_id, actor, error=str(error))
            return RedirectResponse(page_url(experiment_id), status_code=303)

        return await run_in_threadpool(approve)

    @app.post("/campaigns/rollout/{experiment_id}/queue", response_class=HTMLResponse)
    async def campaign_process_rollout(request: Request, experiment_id: str):
        form = await read_form(request)

        def process():
            actor = actor_for(request, "PROCESS_SIMULATED_ROLLOUT", roles={"MANAGER"})
            try:
                at = lab_clock(form.get("at", ""))
                count = form.get("count", "")
                operation = form.get("operation", "")
                if operation not in {"reserve", "process", "process-all"}:
                    raise ValueError("Choose a queue action.")
                if operation != "process-all" and (not re.fullmatch(r"[0-9]{1,2}", count)
                                                    or not 1 <= int(count) <= MAX_BATCH):
                    raise ValueError(f"Choose a queue action and a batch of 1 to {MAX_BATCH} customers.")
                with connect(app.state.database_url) as db:
                    link, _ = campaign_context(db, experiment_id)
                    if operation == "process-all":
                        queue = status(db, experiment_id)
                        if not queue.get("approval"):
                            raise ValueError("No approved rollout. The reserve remains on hold.")
                        limit = sum(row["customers"] for row in queue["jobs"] if row["state"] in {"QUEUED", "RESERVED"})
                    else:
                        limit = int(count)
                dispatch(app.state.database_url, at, limit=limit, source=SOURCE, experiment_id=experiment_id,
                         checkpoint_only=operation == "reserve")
                with connect(app.state.database_url) as db:
                    audit(db, actor, "RESERVE_SIMULATED_ROLLOUT" if operation == "reserve" else "PROCESS_SIMULATED_ROLLOUT",
                          "ALLOWED", campaign_id=link["campaign_id"], revision=link["revision"])
            except ValueError as error:
                return show(request, experiment_id, actor, error=str(error))
            return RedirectResponse(page_url(experiment_id), status_code=303)

        return await run_in_threadpool(process)
