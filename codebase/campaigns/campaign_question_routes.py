"""Staff dashboard for the read-only cross-campaign assistant."""

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from ai_provider import question_provider_options
from campaign_assistant import GUIDED, answer_campaigns
from campaign_question_tools import choices
from campaign_routes import read_form
from marketing_questions import read_postgres
from model_usage import MeteredProvider
from question_router import MAX_QUESTION_LENGTH
from staff import actor_for
from draft_store import record_authorization_denial


def install_campaign_question_routes(app, templates, get_provider, offered, cookie_name, provider=None, meter=True):
    def page(request, staff, form, *, submitted=False):
        with read_postgres(app.state.database_url) as db:
            campaigns = choices(db)
        selected_provider = form.get("provider", get_provider(request))
        if selected_provider not in {*offered, "default"}:
            raise HTTPException(422, "Choose a supported AI provider.")
        selected = tuple(value for key in ("campaign", "compare_to") if (value := form.get(key, "")))
        question = form.get("question", "")
        guide = form.get("guide", "")
        headers = {"Cache-Control": "no-store"}
        answer = None
        if submitted:
            if len(question) > MAX_QUESTION_LENGTH:
                raise HTTPException(422, f"Use at most {MAX_QUESTION_LENGTH} characters.")
            name = None if selected_provider == "default" else selected_provider
            model = MeteredProvider(app.state.database_url, provider, name, 0.0) if meter else provider
            answer = answer_campaigns(app.state.database_url, campaigns, question=question, selected=selected,
                                      guide=guide, provider=model, provider_name=name)
            if answer.denied_action:
                record_authorization_denial(app.state.database_url, "experiment", answer.denied_action)
            headers["X-MarketLane-Model-Calls"] = str(answer.calls)
        response = templates.TemplateResponse(
            request=request, name="campaign_questions.html", headers=headers,
            status_code=403 if answer and answer.denied_action else 200, context={
                "staff": staff, "campaigns": campaigns, "selected": form.get("campaign", ""),
                "compare_to": form.get("compare_to", ""), "question": question, "question_limit": MAX_QUESTION_LENGTH,
                "answer": answer, "guided": GUIDED, "selected_provider": selected_provider,
                "providers": question_provider_options(offered),
            },
        )
        if submitted and "provider" in form:
            if selected_provider == "default":
                response.delete_cookie(cookie_name, path="/questions")
            else:
                response.set_cookie(cookie_name, selected_provider, path="/questions", httponly=True, samesite="strict")
        return response

    @app.get("/questions/campaigns", response_class=HTMLResponse)
    def campaign_questions(request: Request, campaign: str = ""):
        staff = actor_for(request)
        if not staff:
            return RedirectResponse("/staff/sign-in", status_code=303)
        return page(request, staff, {"campaign": campaign})

    @app.post("/questions/campaigns", response_class=HTMLResponse)
    async def ask_campaign_questions(request: Request):
        form = await read_form(request)
        if set(form) - {"question", "campaign", "compare_to", "guide", "provider"}:
            raise HTTPException(422, "Submit the campaign question form.")
        staff = await run_in_threadpool(actor_for, request, "READ_CAMPAIGN_QUESTIONS")
        return await run_in_threadpool(page, request, staff, form, submitted=True)
