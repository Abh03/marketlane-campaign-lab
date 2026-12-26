"""Dashboard screens for local staff accounts and campaign review."""

from collections import Counter
from subprocess import SubprocessError
from urllib.parse import parse_qs
from uuid import UUID

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from ai_provider import ProviderError
from campaign_builder import (
    ACTIONS, CampaignConflict, audience_snapshot, campaign_action, campaign_state, campaign_version,
    draft_snapshot, eligible_count, list_campaigns, read_catalog, save_campaign, terms_line, validate_message,
)
from campaign_experiments import campaign_experiment, register_campaign_experiment, run_campaign_experiment, suggested_plan
from campaign_workflow import next_step, saved_progress, suggested_draft
from draft_store import connect, lock_writes
from generate_campaign_draft import generate_context_copy
from inspect_beauty_audience import SOURCE
from marketing_questions import GROUP_NAMES
from model_usage import MeteredProvider
from prepare_segments import group_run, prepare_groups
from rollout import source_snapshot
from staff import COOKIE, SESSION_SECONDS, WRITERS, actor_for, audit, delete_session, require_same_origin, sign_in


async def read_form(request):
    require_same_origin(request)
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/x-www-form-urlencoded":
        raise HTTPException(415, "Use the Campaign Studio form.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 8192:
            raise HTTPException(413, "This form is too large.")
        body.extend(chunk)
    try:
        fields = parse_qs(body.decode("utf-8"), keep_blank_values=True, max_num_fields=20, errors="strict")
    except ValueError:
        raise HTTPException(400, "The form could not be read.") from None
    if any(len(values) != 1 for values in fields.values()):
        raise HTTPException(400, "Submit one value for each field.")
    return {name: values[0] for name, values in fields.items()}


def read_revision(form):
    value = form.get("revision", "")
    if not value.isascii() or not value.isdecimal() or not 1 <= len(value) <= 9 or int(value) < 1:
        raise HTTPException(400, "Open the saved campaign revision and try again.")
    return int(value)


def install_campaign_routes(app, templates, *, provider=None, meter=True):
    def render(request, section, *, actor=None, code=200, **values):
        return templates.TemplateResponse(request=request, name="campaigns.html", status_code=code,
                                          headers={"Cache-Control": "no-store"}, context={
                                              "section": section, "staff": actor, "groups": GROUP_NAMES,
                                              "can_write": bool(actor and actor["role"] in WRITERS),
                                              "campaign_state": campaign_state, **values,
                                          })

    def editor(request, actor, values, *, campaign=None, error=None, suggestion=None):
        return render(request, "edit", actor=actor, code=422 if error else 200, values=values, campaign=campaign,
                      offers=read_catalog(), terms_line=terms_line, error=error, suggestion=suggestion)

    def campaign_list(request, actor, *, error=None):
        with connect(app.state.database_url) as db:
            rows = list_campaigns(db)
            progress = saved_progress(db, rows)
            verified = db.execute("""
                SELECT recorded_at FROM ml_staff_audit
                WHERE action = 'PREPARE_CUSTOMER_GROUPS' AND outcome = 'ALLOWED'
                ORDER BY recorded_at DESC LIMIT 1
            """).fetchone()
        steps = {row["campaign_id"]: next_step(row, progress.get((row["campaign_id"], row["revision"])))
                 for row in rows}
        return render(request, "list", actor=actor, campaigns=rows, steps=steps, groups_run=group_run(),
                      error=error, groups_verified=verified, code=409 if error else 200)

    @app.get("/staff/sign-in", response_class=HTMLResponse)
    def staff_login(request: Request):
        if actor_for(request):
            return RedirectResponse("/campaigns", status_code=303)
        return render(request, "sign-in")

    @app.post("/staff/sign-in", response_class=HTMLResponse)
    async def staff_sign_in(request: Request):
        form = await read_form(request)
        token = await run_in_threadpool(sign_in, app.state.database_url, form.get("username", ""),
                                        form.get("password", ""), request.cookies.get(COOKIE))
        if token is None:
            return render(request, "sign-in", code=401, error="Check your username and password.")
        response = RedirectResponse("/campaigns", status_code=303)
        response.set_cookie(COOKIE, token, httponly=True, secure=request.url.scheme == "https", samesite="strict",
                            max_age=SESSION_SECONDS, path="/")
        return response

    @app.post("/staff/sign-out")
    def staff_logout(request: Request):
        require_same_origin(request)
        with connect(app.state.database_url) as db:
            delete_session(db, request.cookies.get(COOKIE))
        response = RedirectResponse("/staff/sign-in", status_code=303)
        response.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict")
        return response

    @app.get("/campaigns", response_class=HTMLResponse)
    def campaigns(request: Request):
        actor = actor_for(request)
        if not actor:
            return RedirectResponse("/staff/sign-in", status_code=303)
        return campaign_list(request, actor)

    @app.post("/campaigns/customer-groups")
    def campaign_prepare_groups(request: Request):
        require_same_origin(request)
        actor = actor_for(request, "PREPARE_CUSTOMER_GROUPS", roles={"MANAGER"})
        try:
            with connect(app.state.database_url) as db:
                lock_writes(db)
                prepare_groups()
                audit(db, actor, "PREPARE_CUSTOMER_GROUPS", "ALLOWED")
        except ValueError as error:
            return campaign_list(request, actor, error=str(error))
        except (OSError, SubprocessError):
            return campaign_list(request, actor, error="Could not rebuild groups. Check the student-pack data and Python setup.")
        return RedirectResponse("/campaigns", status_code=303)

    @app.get("/campaigns/new", response_class=HTMLResponse)
    def campaign_new(request: Request):
        actor = actor_for(request, "OPEN_CAMPAIGN_EDITOR", roles=WRITERS)
        return editor(request, actor, {"group_id": "group_2"})

    @app.post("/campaigns/suggest-draft", response_class=HTMLResponse)
    async def campaign_suggest_draft(request: Request):
        form = await read_form(request)

        def suggest():
            actor = actor_for(request, "SUGGEST_CAMPAIGN_DRAFT", roles=WRITERS)
            campaign = None
            if form.get("campaign_id"):
                try:
                    campaign_id = UUID(form["campaign_id"])
                except ValueError:
                    raise HTTPException(400, "Open a saved campaign and try again.") from None
                with connect(app.state.database_url) as db:
                    campaign = campaign_version(db, campaign_id)
                if not campaign or campaign["revision"] != read_revision(form):
                    raise HTTPException(409, "Open the current campaign revision and try again.")
            group = form.get("group_id", "")
            if group not in GROUP_NAMES:
                return editor(request, actor, form, campaign=campaign, error="Choose a customer group first.")
            suggested = suggested_draft(group)
            values = {**form, **suggested}
            for field in ("name", "objective"):
                if form.get(field, "").strip():
                    values[field] = form[field]
            message = "Starter emails are ready. Edit them and save the draft when you are happy with them."
            if form.get("suggestion") == "ai":
                context = {"campaign_objective": suggested["objective"], "audience_description": GROUP_NAMES[group],
                           "channel": "email", "offer": None}
                adapter = MeteredProvider(app.state.database_url, provider) if meter else provider
                try:
                    copy, _ = generate_context_copy(context, adapter)
                    checked = {arm: validate_message(fields["subject"], fields["body"], arm)
                               for arm, fields in copy.items()}
                    for arm, (subject, body) in checked.items():
                        values[f"subject_{arm}"] = subject
                        values[f"body_{arm}"] = body
                    message = "AI draft ready. Review, edit and save it before requesting approval."
                except (ProviderError, ValueError):
                    message = "AI drafting was unavailable. Starter emails are ready to edit and save."
            return editor(request, actor, values, campaign=campaign, suggestion=message)

        return await run_in_threadpool(suggest)

    @app.get("/campaigns/audience/{group_id}", response_class=HTMLResponse)
    def campaign_audience(request: Request, group_id: str, status: str = "all", page: int = 1,
                          campaign_id: UUID | None = None, revision: int | None = None):
        actor = actor_for(request, "READ_CAMPAIGN_AUDIENCE")
        if group_id not in GROUP_NAMES or status not in {"all", "eligible", "excluded"}:
            raise HTTPException(404, "Audience view unavailable.")
        snapshot = None
        if campaign_id:
            with connect(app.state.database_url) as db:
                version = campaign_version(db, campaign_id, revision)
            if not version or version["content"]["group_id"] != group_id:
                raise HTTPException(404, "Campaign revision unavailable.")
            if "REQUEST_REVIEW" in version["actions"]:
                snapshot = version["actions"]["REQUEST_REVIEW"]["detail"]["audience"]
        frozen = snapshot is not None
        if snapshot is None:
            with source_snapshot(SOURCE) as lab:
                snapshot = audience_snapshot(lab, group_id)
        members = [row for row in snapshot["members"] if status == "all" or bool(row["reasons"]) == (status == "excluded")]
        page_size = 20
        pages = max(1, (len(members) + page_size - 1) // page_size)
        page = min(max(1, page), pages)
        summary = Counter(reason for row in snapshot["members"] for reason in row["reasons"])
        return render(request, "audience", actor=actor, snapshot=snapshot, summary=summary, eligible=eligible_count(snapshot),
                      members=members[(page - 1) * page_size:page * page_size], page=page, pages=pages, status=status,
                      campaign_id=campaign_id, revision=revision, frozen=frozen)

    @app.get("/campaigns/{campaign_id}", response_class=HTMLResponse)
    def campaign_detail(request: Request, campaign_id: UUID, revision: int | None = None):
        actor = actor_for(request, "READ_CAMPAIGN")
        with connect(app.state.database_url) as db:
            saved = campaign_version(db, campaign_id, revision)
            revisions = db.execute("""
                SELECT revision FROM ml_campaign_versions WHERE campaign_id = %s ORDER BY revision DESC
            """, (campaign_id,)).fetchall()
            experiment = campaign_experiment(db, campaign_id, saved["revision"]) if saved else None
            progress = saved_progress(db, [saved]).get((campaign_id, saved["revision"])) if experiment else None
        if not saved:
            raise HTTPException(404, "Campaign revision unavailable.")
        frozen = saved["actions"].get("REQUEST_REVIEW")
        if frozen:
            audience = frozen["detail"]["audience"]
        else:
            with source_snapshot(SOURCE) as lab:
                audience = audience_snapshot(lab, saved["content"]["group_id"])
        latest = saved["revision"] == revisions[0]["revision"]
        eligible = eligible_count(audience)
        design = (suggested_plan(audience) if latest and not experiment and eligible >= 7
                  and actor["role"] == "MANAGER" and campaign_state(saved) == "Scheduled" else None)
        return render(request, "detail", actor=actor, campaign=saved, revisions=revisions,
                      latest=latest, audience=audience, eligible=eligible, experiment=experiment,
                      terms_line=terms_line, step=next_step(saved, progress, latest=latest), design=design)

    @app.get("/campaigns/{campaign_id}/edit", response_class=HTMLResponse)
    def campaign_edit(request: Request, campaign_id: UUID):
        actor = actor_for(request, "OPEN_CAMPAIGN_EDITOR", roles=WRITERS, campaign_id=campaign_id)
        with connect(app.state.database_url) as db:
            saved = campaign_version(db, campaign_id)
        if not saved:
            raise HTTPException(404, "Campaign not found.")
        content = saved["content"]
        values = dict(content, budget=f"{content['budget_paise'] / 100:.2f}" if content["offer"] else "",
                      offer_scope="discount_test" if content.get("discount_test") else "shared")
        for arm, copy in content["variants"].items():
            values[f"subject_{arm}"] = copy["subject"]
            values[f"body_{arm}"] = copy["draft_body"]
        return editor(request, actor, values, campaign=saved)

    @app.post("/campaigns", response_class=HTMLResponse)
    @app.post("/campaigns/{campaign_id}/edit", response_class=HTMLResponse)
    async def campaign_save(request: Request, campaign_id: UUID | None = None):
        form = await read_form(request)

        def save():
            actor = actor_for(request, "SAVE_CAMPAIGN", roles=WRITERS, campaign_id=campaign_id)
            expected = read_revision(form) if campaign_id else 0
            try:
                content, _ = draft_snapshot(form)
                with connect(app.state.database_url) as db:
                    saved_id, revision = save_campaign(db, actor, content, campaign_id=campaign_id, expected=expected)
            except LookupError as error:
                raise HTTPException(404, str(error)) from None
            except CampaignConflict as error:
                return render(request, "action-error", actor=actor, code=409, error=str(error), campaign_id=campaign_id)
            except ValueError as error:
                old = {"campaign_id": campaign_id, "revision": expected} if campaign_id else None
                return editor(request, actor, form, campaign=old, error=str(error))
            return RedirectResponse(f"/campaigns/{saved_id}?revision={revision}", status_code=303)

        return await run_in_threadpool(save)

    @app.post("/campaigns/{campaign_id}/action", response_class=HTMLResponse)
    async def campaign_review(request: Request, campaign_id: UUID):
        form = await read_form(request)
        action = form.get("action")
        if action not in ACTIONS:
            raise HTTPException(400, "Choose a supported campaign action.")
        revision = read_revision(form)

        def review():
            actor = actor_for(request, action, roles=ACTIONS[action], campaign_id=campaign_id)
            try:
                with connect(app.state.database_url) as db:
                    campaign_action(db, actor, campaign_id, revision, action, note=form.get("note", ""))
            except LookupError as error:
                raise HTTPException(404, str(error)) from None
            except (CampaignConflict, PermissionError, ValueError) as error:
                with connect(app.state.database_url) as db:
                    audit(db, actor, action, "DENIED", campaign_id=campaign_id, revision=revision)
                code = 403 if isinstance(error, PermissionError) else 409 if isinstance(error, CampaignConflict) else 422
                return render(request, "action-error", actor=actor, code=code, error=str(error), campaign_id=campaign_id)
            return RedirectResponse(f"/campaigns/{campaign_id}?revision={revision}", status_code=303)

        return await run_in_threadpool(review)

    @app.post("/campaigns/{campaign_id}/experiment", response_class=HTMLResponse)
    async def campaign_register_experiment(request: Request, campaign_id: UUID):
        form = await read_form(request)
        revision = read_revision(form)

        def register():
            actor = actor_for(request, "REGISTER_EXPERIMENT", roles={"MANAGER"}, campaign_id=campaign_id)
            try:
                with connect(app.state.database_url) as db:
                    experiment_id = register_campaign_experiment(db, actor, campaign_id, revision, form)
            except LookupError as error:
                raise HTTPException(404, str(error)) from None
            except ValueError as error:
                return render(request, "action-error", actor=actor, code=409 if isinstance(error, CampaignConflict) else 422,
                              error=str(error), campaign_id=campaign_id)
            return RedirectResponse(f"/experiment?experiment_id={experiment_id}", status_code=303)

        return await run_in_threadpool(register)

    @app.post("/campaigns/experiments/{experiment_id}/simulate")
    def campaign_simulate(request: Request, experiment_id: str):
        require_same_origin(request)
        actor = actor_for(request, "RUN_SIMULATION", roles=WRITERS)
        try:
            run_campaign_experiment(app.state.database_url, actor, experiment_id)
        except LookupError as error:
            raise HTTPException(404, str(error)) from None
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        return RedirectResponse(f"/experiment?experiment_id={experiment_id}", status_code=303)
