"""Recipient-only MarketLane pages. Run this app on a separate port for sharing."""

import argparse
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from classroom_delivery import audit, confirm, initialize_classroom, mark_opted_out, now_utc, rehearsal_url, token_digest
from classroom_updates import resend_webhook
from draft_store import connect, database_url, lock_writes


def classroom_urls(url):
    return {"classmates": url, "rehearsal": rehearsal_url(url, link_rehearsal=True)}


def create_recipient_app(url=None, *, scopes=None):
    @asynccontextmanager
    async def lifespan(app):
        app.state.urls = scopes or await run_in_threadpool(classroom_urls, url or database_url())
        for target in app.state.urls.values():
            await run_in_threadpool(initialize_classroom, target)
        yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    templates = Jinja2Templates(directory=str(Path(__file__).with_name("templates")))

    @app.middleware("http")
    async def private_response(request, call_next):
        response = await call_next(request)
        response.headers.update({
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Robots-Tag": "noindex, nofollow",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
            "script-src 'unsafe-inline'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'",
        })
        return response

    def target(scope, action, token):
        if (scope not in app.state.urls or action not in {"opt-in", "unsubscribe", "catalog"}
                or not re.fullmatch(r"[A-Za-z0-9_-]{24,32}", token)):
            raise HTTPException(404, "Link unavailable.")
        return app.state.urls[scope]

    def lookup(db, action, token):
        if action == "opt-in":
            return db.execute("""
                SELECT alias FROM ml_classroom_recipients
                WHERE verification_digest = %s AND verification_expires_at > %s AND opted_out_at IS NULL
            """, (token_digest(token), now_utc())).fetchone()
        return db.execute("""
            SELECT l.*, d.status FROM ml_classroom_links l LEFT JOIN ml_classroom_deliveries d
              ON d.alias = l.alias AND d.fixture_id = l.fixture_id
            WHERE l.token_digest = %s AND l.action = %s AND l.expires_at > %s
              AND (l.action <> 'catalog' OR d.status IN ('ACCEPTED', 'REPLIED', 'UNCERTAIN', 'IN_FLIGHT'))
        """, (token_digest(token), action, now_utc())).fetchone()

    def page(request, action, available=True, done=False):
        return templates.TemplateResponse(
            request=request, name="recipient.html",
            context={"action": action, "available": available, "done": done},
            status_code=200 if available else 404,
        )

    @app.get("/r/{scope}/{action}/{token}")
    def show(request: Request, scope: str, action: str, token: str):
        with connect(target(scope, action, token)) as db:
            return page(request, action, bool(lookup(db, action, token)))

    @app.post("/r/{scope}/{action}/{token}")
    def act(request: Request, scope: str, action: str, token: str):
        url = target(scope, action, token)
        if action == "opt-in":
            with connect(url) as db:
                link = lookup(db, action, token)
            if link:
                try:
                    confirm(url, link["alias"], token)
                except ValueError:
                    return page(request, action, available=False)
            return page(request, action, available=bool(link), done=bool(link))

        with connect(url) as db:
            lock_writes(db)
            link = lookup(db, action, token)
            if not link:
                return page(request, action, available=False)
            if action == "catalog" and request.headers.get("X-MarketLane-Visit") != "1":
                raise HTTPException(400, "Expected a catalog visit.")
            if not link["used_at"]:
                if action == "unsubscribe":
                    mark_opted_out(db, link["alias"], "email link")
                else:
                    audit(db, link["alias"], "CATALOG_VISITED", link["fixture_id"])
                db.execute("UPDATE ml_classroom_links SET used_at = CURRENT_TIMESTAMP WHERE token_digest = %s",
                           (token_digest(token),))
        return Response(status_code=204) if action == "catalog" else page(request, action, done=True)

    @app.post("/webhooks/resend/{scope}")
    async def delivery_update(request: Request, scope: str):
        settings = {"classmates": "MARKETLANE_RESEND_WEBHOOK_SECRET",
                    "rehearsal": "MARKETLANE_RESEND_REHEARSAL_WEBHOOK_SECRET"}
        secret = os.getenv(settings[scope], "").strip() if scope in settings else ""
        if not secret or scope not in app.state.urls:
            raise HTTPException(404, "Callback unavailable.")
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 64 * 1024:
                raise HTTPException(413, "Callback is too large.")
            body.extend(chunk)
        try:
            await run_in_threadpool(resend_webhook, app.state.urls[scope], bytes(body), request.headers, secret)
        except PermissionError:
            raise HTTPException(401, "Callback could not be verified.") from None
        except ValueError:
            raise HTTPException(422, "Invalid callback.") from None
        return Response(status_code=204)

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    uvicorn.run(create_recipient_app(), host="127.0.0.1", port=args.port, access_log=False)
