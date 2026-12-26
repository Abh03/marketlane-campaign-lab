"""Local MarketLane audience and email draft workspace."""

import argparse
import csv
import json
import os
import re
import secrets
import sqlite3
from collections import Counter, defaultdict
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs

import psycopg
import uvicorn
from psycopg.conninfo import conninfo_to_dict
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ai_provider import AIProvider, ProviderError, question_provider_options
from campaign_builder import initialize_campaigns
from campaign_experiments import initialize_experiment_workspace, staff_experiments
from campaign_question_routes import install_campaign_question_routes
from campaign_routes import install_campaign_routes
from classroom_delivery import (
    approve, configured_mailer, demo_persona, fixture_copy, initialize_classroom, invite,
    link_routes, opt_out, public_origin, recipient_link_fixture, send,
)
from classroom_links import classroom_urls
from draft_store import (
    LEGACY_DB, connect, database_url, ensure_generation, find_generation, initialize,
    insert_draft, insert_generation, latest_draft, lock_writes, record_authorization_denial,
)

from generate_campaign_draft import apply_copy, generate_copy
from historical_rates import RATE_LABELS
from inspect_beauty_audience import ASSIGNMENTS, CAMPAIGNS, SEGMENTATION, SEGMENT_OUTPUT, SOURCE
from marketing_questions import (
    CLASSROOM_LISTS, FUNNEL_STAGES, GROUP_NAMES, QUESTIONS, Answer, classroom_answer, classroom_records,
    exclusion_answer, experiment_records, funnel_answer, lab_time, read_evaluation, read_postgres,
    rollout_answer, rollout_rehearsal_sections, sends_answer, table_exists,
)
from model_usage import MeteredProvider, ModelPaused, usage_today
from preview_campaign import DRAFT, EXCLUSION_LABELS, SUPPORT_FIRST_GUIDANCE, build_preview
from prepare_segments import groups_ready, prepare_groups
from question_router import MAX_QUESTION_LENGTH, QuestionMatch, match_question, organize_summary
from register_experiment import EXPERIMENT_ID, read_experiment
from rollout import has_approvals_table, initialize_rollout, status as rollout_status
from rollout_routes import install_rollout_routes
from simulate_experiment import registered_run_id
from staff import WRITERS, actor_for, initialize_staff, require_same_origin


PREVIEW_LIMITS = {"subject": 80, "body": 240}
PAGE_SIZE = 8
QUESTION_PROVIDERS = {"groq": "Groq", "codex": "Codex CLI"}
QUESTION_PROVIDER_COOKIE = "marketlane_question_provider"
CLASSROOM_ACTIONS = {"invite", "approve", "send", "opt-out"}


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def load_groups():
    memberships = read_csv(ASSIGNMENTS)
    summaries = read_csv(SEGMENT_OUTPUT / "segment_summary.csv")
    with closing(sqlite3.connect(SOURCE.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TEMP TABLE segment_membership (customer_id TEXT PRIMARY KEY, segment TEXT)")
        db.executemany("INSERT INTO segment_membership VALUES (?, ?)", [
            (member["customer_id"], member["segment_id"]) for member in memberships
        ])
        db.execute((SEGMENTATION / "customer_contact_snapshot.sql").read_text(encoding="utf-8"))
        snapshot = db.execute("""
            SELECT m.segment, s.*
            FROM segment_membership m JOIN customer_contact_snapshot s USING (customer_id)
            ORDER BY s.customer_id
        """).fetchall()
    members = defaultdict(list)
    for row in snapshot:
        reasons = [
            label for field, label in EXCLUSION_LABELS.items()
            if (not row[field] if field == "email_opt_in" else row[field])
        ]
        members[row["segment"]].append({
            "customer_id": row["customer_id"],
            "eligible": bool(row["email_pass"]),
            "reasons": reasons,
            "next_step": SUPPORT_FIRST_GUIDANCE if row["open_support"] else "",
        })
    groups = {}
    for summary in summaries:
        group_id = summary["segment_id"]
        if group_id not in GROUP_NAMES:
            continue
        rows = members[group_id]
        passed = sum(row["eligible"] for row in rows)
        reasons = Counter(reason for row in rows for reason in row["reasons"])
        groups[group_id] = {
            "id": group_id,
            "number": group_id[-1],
            "name": GROUP_NAMES[group_id],
            "total": len(rows),
            "eligible": passed,
            "excluded": len(rows) - passed,
            "days_since_order": round(float(summary["median_days_since_last_delivered_order"])),
            "orders": int(float(summary["median_delivered_orders"])),
            "visits": int(float(summary["median_sessions_90d"])),
            "reasons": {label: reasons[label] for label in EXCLUSION_LABELS.values()},
            "members": rows,
        }
    return groups


def initial_copy():
    generated = sorted(DRAFT.parent.glob(f"{DRAFT.stem}.generated-*.json"))
    if generated:
        draft = json.loads(generated[-1].read_text(encoding="utf-8"))
        return {
            key: {
                "subject": variant["subject"].removeprefix("{category_subject_prefix}"),
                "body": variant["body"].removesuffix(" Browse {category_topic}."),
            }
            for key, variant in draft["variants"].items()
        }, draft["generation"]
    return {
        "A": {"subject": "Restock your essentials", "body": "Take a moment to revisit the things you use regularly."},
        "B": {"subject": "Explore ideas for your next order", "body": "Look for ideas that fit your routine."},
    }, None


def make_preview(base, copy):
    draft = apply_copy(base, copy)
    examples, total, personalized = build_preview(draft, max_lengths=PREVIEW_LIMITS)
    return draft, {"examples": examples, "total": total, "personalized": personalized}


def initialize_workspace(url, legacy, *, seed_legacy_copy=True):
    initialize(url, legacy)
    with connect(url) as db:
        lock_writes(db)
        initialize_staff(db)
        initialize_campaigns(db)
        initialize_experiment_workspace(db)
        if has_approvals_table(db):
            initialize_rollout(db)
        if seed_legacy_copy and latest_draft(db) is None:
            copy, generation = initial_copy()
            if generation:
                ensure_generation(db, copy, generation)


def ensure_groups(url):
    if not groups_ready():
        with connect(url) as db:
            lock_writes(db)
            if not groups_ready():
                prepare_groups()


async def read_payload(request: Request):
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise HTTPException(415, "Expected JSON.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 8192:
            raise HTTPException(413, "Draft request is too large.")
        body.extend(chunk)
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeError):
        raise HTTPException(400, "Invalid JSON.") from None
    if not isinstance(payload, dict):
        raise HTTPException(400, "Expected a JSON object.")
    return payload


def create_app(url=None, legacy=LEGACY_DB, provider: AIProvider | None = None, *,
               classroom_scopes=None, classroom_mailer=None, meter_models=True, synthetic_only=False,
               practice_host=None):
    @asynccontextmanager
    async def lifespan(app):
        app.state.database_url = url or database_url()
        try:
            await run_in_threadpool(ensure_groups, app.state.database_url)
            await run_in_threadpool(initialize_workspace, app.state.database_url, None if synthetic_only else legacy,
                                    seed_legacy_copy=not synthetic_only)
            if synthetic_only:
                app.state.classroom_urls = dict.fromkeys(CLASSROOM_LISTS, app.state.database_url)
            else:
                app.state.classroom_urls = classroom_scopes or await run_in_threadpool(classroom_urls, app.state.database_url)
            for target in set(app.state.classroom_urls.values()):
                await run_in_threadpool(initialize_classroom, target)
        except psycopg.Error:
            raise RuntimeError("Dashboard could not initialize PostgreSQL. "
                               "Check that the server is running and the connection is configured.") from None
        yield

    app = FastAPI(title="MarketLane Campaign Studio", lifespan=lifespan)
    allowed_hosts = ["127.0.0.1", "localhost"]
    if practice_host:
        allowed_hosts.append(practice_host)

        @app.middleware("http")
        async def practice_https(request, call_next):
            if request.url.hostname == practice_host and request.url.scheme != "https":
                return RedirectResponse(str(request.url.replace(scheme="https")))
            return await call_next(request)

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)
    app.mount("/static", StaticFiles(directory=CAMPAIGNS / "static"), name="static")
    templates = Jinja2Templates(directory=str(CAMPAIGNS / "templates"))
    base = json.loads(DRAFT.read_text(encoding="utf-8"))
    campaign_group = base["audience"]["segment_id"]

    @app.exception_handler(HTTPException)
    async def request_error(request, error):
        return JSONResponse({"error": error.detail}, status_code=error.status_code)

    @app.exception_handler(psycopg.Error)
    async def database_error(request, error):
        return JSONResponse({"error": "PostgreSQL is unavailable or could not complete the request."}, status_code=503)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        staff = actor_for(request)
        return templates.TemplateResponse(
            request=request, name="dashboard.html",
            context={"groups": load_groups(), "campaign_group": campaign_group,
                     "can_edit_draft": bool(staff and staff["role"] in WRITERS)},
        )

    @app.get("/experiment", response_class=HTMLResponse)
    def experiment_results(request: Request, run_id: str | None = None, experiment_id: str = EXPERIMENT_ID):
        staff = actor_for(request, "READ_CAMPAIGN_EXPERIMENT") if experiment_id != EXPERIMENT_ID else actor_for(request)
        with read_postgres(app.state.database_url) as db:
            experiment = read_experiment(db, experiment_id) if table_exists(db, "ml_experiments") else None
            if experiment_id != EXPERIMENT_ID and (not experiment or "campaign_revision" not in experiment["plan"]):
                raise HTTPException(404, "Campaign experiment unavailable.")
            choices = staff_experiments(db) if staff else []
            has_original = ((experiment is not None) if experiment_id == EXPERIMENT_ID else
                            db.execute("SELECT 1 FROM ml_experiments WHERE experiment_id = %s", (EXPERIMENT_ID,)).fetchone())
            run_id = run_id or (registered_run_id(experiment) if experiment else None)
            evaluation = read_evaluation(db, experiment, run_id) if experiment else None
            report = evaluation["report"] if evaluation else None
            rollout = rollout_status(db, experiment_id) if report and report["qualifying_variants"] else None
            if rollout and (rollout["status"] != "APPROVED" or rollout["approval"]["run_id"] != run_id):
                rollout = None
        plan = experiment["plan"] if experiment else None
        milestones = {}
        labels = {"A": "Restock email", "B": "Discovery email", "CONTROL": "No-email control",
                  "ROLLOUT": "Rollout reserve"}
        if experiment:
            for arm in ("A", "B"):
                variant = experiment["draft_snapshot"]["variants"][arm]
                labels[arm] = f'{variant["theme"]} email' if "theme" in variant else variant["subject"]
            if plan.get("discount_test"):
                labels["A"] = "Reminder without discount"
                labels["B"] = "Same reminder with discount"
            for key in ("eligible_as_of", "purchase_window_end_exclusive", "refund_maturity_end_exclusive"):
                milestones[key] = datetime.fromisoformat(plan[key]).strftime("%d %b %Y, %H:%M")
        return templates.TemplateResponse(request=request, name="experiment.html", context={
            "plan": plan, "milestones": milestones, "labels": labels, "experiment_id": experiment_id,
            "choices": choices, "original_id": EXPERIMENT_ID, "has_original": bool(has_original), "group_names": GROUP_NAMES,
            "can_simulate": bool(staff and staff["role"] in WRITERS and experiment_id != EXPERIMENT_ID),
            "rate_labels": RATE_LABELS,
            "report": report, "rollout": rollout,
            "rollout_workspace": bool(staff and experiment_id != EXPERIMENT_ID),
            "gate": evaluation.get("gate") if evaluation else None,
        })

    def classroom_target(scope):
        if scope not in app.state.classroom_urls:
            raise HTTPException(404, "Classroom list not found.")
        return app.state.classroom_urls[scope]

    def question_provider(request):
        saved = request.cookies.get(QUESTION_PROVIDER_COOKIE)
        return saved if saved in QUESTION_PROVIDERS else "default"

    def render_questions(request, topic="", group="", customer="", day="", mode="history", stage="", scope="classmates",
                         end_day="", question="", routing: QuestionMatch | None = None, selected_provider=None,
                         question_model=None):
        selected_provider = selected_provider or question_provider(request)
        provider_options = question_provider_options(QUESTION_PROVIDERS)
        customer = customer.strip().upper()
        plan = evaluation = answer = None
        sections = ()
        if routing and routing.message:
            answer = Answer(routing.message)
        else:
            with read_postgres(app.state.database_url) as db:
                experiment, evaluation = experiment_records(db, include_evaluation=topic in {"", "scale", "funnel", "summary"})
                plan = experiment["plan"] if experiment else None
                registered_group = plan["audience"]["segment_id"] if plan else campaign_group
                group = group or registered_group
                try:
                    if topic == "scale":
                        answer = rollout_answer(experiment, evaluation, group)
                    elif topic == "exclusion":
                        answer = exclusion_answer(db, plan, customer)
                    elif topic == "sends":
                        answer = sends_answer(db, day, mode, end_day)
                    elif topic == "funnel":
                        answer = funnel_answer(db, plan, evaluation, stage)
                    elif topic == "summary":
                        with read_postgres(classroom_target("rehearsal")) as classroom_db:
                            sections = rollout_rehearsal_sections(experiment, evaluation, classroom_records(classroom_db))
                    elif topic in {"classroom", "pending"} and scope in CLASSROOM_LISTS:
                        with read_postgres(classroom_target(scope)) as classroom_db:
                            answer = classroom_answer(classroom_records(classroom_db, scope), scope, topic == "pending")
                    elif topic:
                        answer = Answer("Choose a supported question and source. This page can only read saved records.")
                except (OSError, sqlite3.Error):
                    answer = Answer("The student pack snapshot or saved audience file is unavailable.")
        classroom_overview = {}
        if not topic and routing is None:
            for name in CLASSROOM_LISTS:
                with read_postgres(classroom_target(name)) as classroom_db:
                    classroom_overview[name] = classroom_records(classroom_db, name)
        headers = {"Cache-Control": "no-store"}
        summary_model = None
        if routing:
            calls = routing.model_calls
            completions = [routing.completion] if routing.completion else []
            if sections:
                sections, added_calls, completion, organized = organize_summary(
                    sections, question, question_model,
                    provider_name=None if selected_provider == "default" else selected_provider,
                )
                calls += added_calls
                if completion:
                    completions.append(completion)
                if organized:
                    summary_model = completion
            headers["X-MarketLane-Model-Calls"] = str(calls)
            for name, attr in (("Input-Tokens", "input_tokens"), ("Output-Tokens", "output_tokens"), ("Model-Ms", "latency_ms")):
                values = [getattr(completion, attr) for completion in completions]
                if values and all(type(value) is int for value in values):
                    headers[f"X-MarketLane-{name}"] = str(sum(values))
        return templates.TemplateResponse(request=request, name="marketing_questions.html", context={
            "plan": plan, "report": evaluation["report"] if evaluation else None,
            "gate": evaluation.get("gate") if evaluation else None,
            "classroom_overview": classroom_overview, "classroom_lists": CLASSROOM_LISTS,
            "questions": QUESTIONS, "group_names": GROUP_NAMES, "stages": FUNNEL_STAGES,
            "topic": topic, "group": group, "customer": customer[:8], "day": day[:10], "end_day": end_day[:10],
            "mode": mode, "stage": stage, "scope": scope, "answer": answer,
            "question": question, "routing": routing, "question_limit": MAX_QUESTION_LENGTH,
            "sections": sections, "summary_model": summary_model,
            "provider_options": provider_options, "selected_provider": selected_provider,
        }, headers=headers, status_code=403 if routing and routing.denied_action else 200)

    @app.get("/questions", response_class=HTMLResponse)
    def marketing_questions(request: Request, topic: str = "", group: str = "", customer: str = "",
                            day: str = "", mode: str = "history", stage: str = "", scope: str = "classmates",
                            end_day: str = ""):
        return render_questions(request, topic, group, customer, day, mode, stage, scope, end_day=end_day)

    @app.post("/questions/ask", response_class=HTMLResponse)
    async def ask_marketing_question(request: Request):
        origin = request.headers.get("origin")
        if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
            raise HTTPException(403, "Ask questions from the local dashboard.")
        if request.headers.get("content-type", "").partition(";")[0] != "application/x-www-form-urlencoded":
            raise HTTPException(415, "Submit the marketing question form.")
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 12 * MAX_QUESTION_LENGTH + 64:
                raise HTTPException(413, "The question form is too large.")
            body.extend(chunk)
        try:
            values = parse_qs(body.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                              max_num_fields=2, errors="strict")
            question, = values["question"]
            selected, = values.get("provider", [question_provider(request)])
            if values.keys() - {"question", "provider"} or selected not in {*QUESTION_PROVIDERS, "default"}:
                raise ValueError
        except (KeyError, ValueError):
            raise HTTPException(422, "Submit one marketing question and a supported provider.") from None
        name = None if selected == "default" else selected
        question_model = MeteredProvider(app.state.database_url, provider, name, 0.0) if meter_models else provider
        routing = await run_in_threadpool(match_question, question, question_model, provider_name=name)
        if routing.denied_action:
            await run_in_threadpool(record_authorization_denial, app.state.database_url, "experiment", routing.denied_action)
        response = await run_in_threadpool(render_questions, request, **routing.filters,
                                           question=routing.question, routing=routing, selected_provider=selected,
                                           question_model=question_model)
        if "provider" in values:
            if selected == "default":
                response.delete_cookie(QUESTION_PROVIDER_COOKIE, path="/questions")
            else:
                response.set_cookie(QUESTION_PROVIDER_COOKIE, selected, path="/questions", httponly=True, samesite="strict")
        return response

    @app.get("/classroom", response_class=HTMLResponse)
    def classroom(request: Request, scope: str = "classmates"):
        with connect(classroom_target(scope)) as db:
            approvals, recipients = classroom_records(db, scope)
        routes = link_routes(scope)
        return templates.TemplateResponse(request=request, name="classroom.html", context={
            "recipients": recipients, "groups": GROUP_NAMES, "routes": routes,
            "previews": {group: approvals[fixture_id]["copy"] if fixture_id in approvals else fixture_copy(fixture_id)
                         for group, fixture_id in routes.items()},
            "scope": scope, "public_ready": not synthetic_only and bool(public_origin()), "lab_time": lab_time,
        })

    @app.post("/api/classroom/{scope}/{action}")
    def classroom_action(scope: str, action: str, payload: dict = Depends(read_payload)):
        if synthetic_only:
            raise HTTPException(403, "Classroom actions are disabled in the synthetic workspace.")
        url = classroom_target(scope)
        token = os.getenv("MARKETLANE_CLASSROOM_APPROVER_TOKEN", "")
        supplied = payload.get("operator_token")
        if (len(token) < 16 or not isinstance(supplied, str)
                or not secrets.compare_digest(supplied.encode(), token.encode())):
            if action in CLASSROOM_ACTIONS:
                record_authorization_denial(app.state.database_url, scope, action)
            raise HTTPException(403, "Enter the local classroom approver token.")
        alias = payload.get("alias")
        if not isinstance(alias, str) or not 1 <= len(alias) <= 40:
            raise HTTPException(422, "Enter a short recipient alias.")
        origin = public_origin()
        link_root = f"{origin}/r/{scope}" if origin else None
        if action in {"invite", "send"} and not link_root:
            raise HTTPException(409, "Set MARKETLANE_RECIPIENT_URL before sending classroom links.")
        try:
            if action == "invite":
                address = payload.get("email")
                if payload.get("requested") is not True or not isinstance(address, str) or len(address) > 254:
                    raise ValueError("Enter the inbox and confirm that its owner requested the invitation.")
                persona = demo_persona(scope, payload.get("group", "group_2"))
                result = invite(url, (classroom_mailer or configured_mailer)(), alias.strip(), address,
                                persona, link_root=link_root)
            elif action == "approve":
                approve(url, [alias], fixture_id=recipient_link_fixture(url, scope, alias))
                result = "APPROVED"
            elif action == "send":
                fixture_id = recipient_link_fixture(url, scope, alias)
                result = send(url, (classroom_mailer or configured_mailer)(), alias,
                              fixture_id=fixture_id, link_root=link_root)
            elif action == "opt-out":
                opt_out(url, alias)
                result = "OPTED_OUT"
            else:
                raise HTTPException(404, "Classroom action not found.")
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        return {"status": result}

    @app.get("/api/audience/{group_id}")
    def audience(group_id: str, status: str = "all", search: str = "", page: int = 1):
        group = load_groups().get(group_id)
        if group is None:
            raise HTTPException(404, "Group not found.")
        if status not in {"all", "eligible", "excluded"}:
            raise HTTPException(400, "Invalid eligibility filter.")
        search = search.strip().upper()[:30]
        members = [
            row for row in group["members"]
            if search in row["customer_id"].upper()
            and (status == "all" or row["eligible"] == (status == "eligible"))
        ]
        pages = max(1, (len(members) + PAGE_SIZE - 1) // PAGE_SIZE)
        page = min(max(1, page), pages)
        group["members"] = members[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]
        return dict(**group, matches=len(members), page=page, pages=pages)

    @app.get("/api/draft")
    def load_draft():
        with read_postgres(app.state.database_url) as db:
            saved = latest_draft(db)
            if saved is None:
                copy, generation = initial_copy()
                generation_id = find_generation(db, copy, generation) if generation else None
                revision, saved_at, draft = 0, None, base
            else:
                copy, draft = saved["copy_json"], saved["draft_json"]
                generation = draft.get("generation")
                revision, generation_id, saved_at = saved["revision"], saved["generation_id"], saved["saved_at"]
        _, preview = make_preview(draft, copy)
        return dict(copy=copy, generation=generation, revision=revision, generation_id=generation_id,
                    saved_at=saved_at, preview=preview)

    @app.post("/api/draft/generate")
    def generate(request: Request, payload: dict = Depends(read_payload)):
        require_same_origin(request)
        actor_for(request, "GENERATE_LEGACY_DRAFT", roles=WRITERS)
        try:
            draft_model = MeteredProvider(app.state.database_url, provider) if meter_models else provider
            copy, generation = generate_copy(base, draft_model)
            _, preview = make_preview(base, copy)
        except ModelPaused as error:
            raise HTTPException(429, str(error)) from None
        except (ProviderError, OSError) as error:
            message = str(error) if isinstance(error, ProviderError) else "Could not read the generation settings."
            raise HTTPException(502, message) from None
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        with connect(app.state.database_url) as db:
            generation_id = insert_generation(db, copy, generation)
        return dict(copy=copy, generation=generation, generation_id=generation_id, preview=preview)

    @app.get("/api/model-usage")
    def model_usage():
        with read_postgres(app.state.database_url) as db:
            try:
                return usage_today(db)
            except ProviderError as error:
                raise HTTPException(503, str(error)) from None

    @app.get("/questions/usage", response_class=HTMLResponse)
    def model_usage_page(request: Request):
        return templates.TemplateResponse(request=request, name="model_usage.html",
                                          context={"usage": model_usage()})

    @app.post("/api/draft/preview")
    def preview(payload: dict = Depends(read_payload)):
        try:
            _, data = make_preview(base, payload.get("copy"))
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        return {"preview": data}

    @app.post("/api/draft/save")
    def save(request: Request, payload: dict = Depends(read_payload)):
        require_same_origin(request)
        actor_for(request, "SAVE_LEGACY_DRAFT", roles=WRITERS)
        expected = payload.get("revision")
        if type(expected) is not int:
            raise HTTPException(400, "Expected an integer draft revision.")
        copy, generation_id = payload.get("copy"), payload.get("generation_id")
        if generation_id is not None and type(generation_id) is not int:
            raise HTTPException(400, "Expected an integer generation ID.")
        try:
            draft, preview = make_preview(base, copy)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        with connect(app.state.database_url) as db:
            lock_writes(db)
            saved = latest_draft(db)
            latest = saved["revision"] if saved else 0
            if latest != expected:
                raise HTTPException(409, "A newer revision was saved. Reload before saving again.")
            if generation_id is not None:
                generated = db.execute("SELECT * FROM ml_draft_generations WHERE id = %s",
                                       (generation_id,)).fetchone()
                if generated is None:
                    raise HTTPException(422, "That generated draft could not be found.")
                draft["generation"] = {
                    **generated["metadata_json"],
                    "edited_after_generation": copy != generated["copy_json"],
                }
            revision = latest + 1
            saved_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            draft.update(dashboard_revision=revision, saved_at_utc=saved_at)
            insert_draft(db, revision, saved_at, copy, draft, generation_id)
        return dict(revision=revision, saved_at=saved_at, preview=preview)

    @app.get("/draft/export")
    def export():
        with connect(app.state.database_url) as db:
            saved = latest_draft(db)
        if saved is None:
            raise HTTPException(404, "No saved draft yet.")
        return JSONResponse(
            saved["draft_json"],
            headers={"Content-Disposition":
                     f'attachment; filename="repeat_buyers_email.revision-{saved["revision"]}.json"'},
        )

    install_campaign_routes(app, templates, provider=provider, meter=meter_models)
    install_campaign_question_routes(app, templates, question_provider, QUESTION_PROVIDERS, QUESTION_PROVIDER_COOKIE,
                                     provider=provider, meter=meter_models)
    install_rollout_routes(app, templates)
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--legacy-store", type=Path, default=LEGACY_DB)
    parser.add_argument("--synthetic", action="store_true", help="Skip legacy imports and disable all classroom writes.")
    parser.add_argument("--practice-host", help="Exact trycloudflare.com hostname for a separate synthetic practice database.")
    args = parser.parse_args()
    if args.synthetic and not os.getenv("MARKETLANE_DATABASE_URL", "").strip():
        parser.error("Set MARKETLANE_DATABASE_URL to the database for this synthetic workspace.")
    proxy = {}
    if args.practice_host:
        if not args.synthetic or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.trycloudflare\.com",
                                                  args.practice_host):
            parser.error("Use --synthetic and the exact hostname assigned by the Quick Tunnel.")
        fields = conninfo_to_dict(database_url())
        if (fields.get("host") not in {"127.0.0.1", "localhost", "::1"} or fields.get("hostaddr")
                or fields.get("service") or os.getenv("MARKETLANE_SYNTHETIC_SCHEMA")
                or not re.fullmatch(r"ml_peer_practice_[a-z0-9_]{1,40}", fields.get("dbname", ""))):
            parser.error("Use a dedicated local ml_peer_practice_ database for the public practice dashboard.")
        os.environ["MARKETLANE_MODEL_DAILY_CALL_LIMIT"] = "0"
        proxy = {"proxy_headers": True, "forwarded_allow_ips": "127.0.0.1"}
    uvicorn.run(create_app(legacy=args.legacy_store, synthetic_only=args.synthetic, practice_host=args.practice_host),
                host="127.0.0.1", port=args.port, **proxy)


if __name__ == "__main__":
    main()
