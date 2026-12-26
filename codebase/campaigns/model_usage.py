"""Reserve model calls before sending and record usage without storing prompts."""

import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from time import perf_counter

from ai_provider import AIProvider, ProviderError, ProviderRateLimited, configured_provider, default_provider_name
from draft_store import connect


MODEL_LOCK = 81402651
DEFAULT_CALL_LIMIT = 50


class ModelPaused(ProviderError):
    def __init__(self, reason, retry_at, *, attempted=False):
        self.attempted = attempted
        self.retry_at = retry_at
        super().__init__(f"{reason} Try again after {retry_at:%H:%M UTC on %d %b}.")


def now_utc():
    return datetime.now(timezone.utc)


def daily_limit():
    try:
        limit = int(os.getenv("MARKETLANE_MODEL_DAILY_CALL_LIMIT", str(DEFAULT_CALL_LIMIT)))
    except ValueError as error:
        raise ProviderError("Set MARKETLANE_MODEL_DAILY_CALL_LIMIT to a nonnegative whole number.") from error
    if limit < 0:
        raise ProviderError("Set MARKETLANE_MODEL_DAILY_CALL_LIMIT to a nonnegative whole number.")
    return limit


def gross_estimate(completion, rates, provider):
    model_rates = rates.get(f"{provider}/{completion.model}")
    if not model_rates or completion.input_tokens is None or completion.output_tokens is None:
        return None
    return (model_rates[0] * completion.input_tokens + model_rates[1] * completion.output_tokens) / Decimal(1_000_000)


def configured_rates():
    try:
        raw = json.loads(os.getenv("MARKETLANE_MODEL_RATES_USD", "{}"), parse_float=Decimal)
        rates = {key: (Decimal(rate["input_per_million"]), Decimal(rate["output_per_million"]))
                 for key, rate in raw.items()}
        if any(not value.is_finite() or value < 0 for rate in rates.values() for value in rate):
            raise ValueError
    except (ValueError, TypeError, AttributeError, KeyError, InvalidOperation) as error:
        raise ProviderError("Model rates must be a JSON map of provider/model to nonnegative USD token rates.") from error
    return rates


@dataclass(frozen=True)
class MeteredProvider:
    url: str
    provider: AIProvider | None = None
    name: str | None = None
    temperature: float | None = None

    def complete_json(self, messages, schema):
        selected = self.name or default_provider_name()
        limit = daily_limit()
        rates = configured_rates()
        adapter = self.provider or configured_provider(name=selected, temperature=self.temperature)
        with connect(self.url) as db:
            db.execute("SELECT pg_advisory_xact_lock(%s)", (MODEL_LOCK,))
            now = now_utc()
            midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
            retry_at = db.execute(
                "SELECT max(retry_at) AS at FROM ml_model_attempts WHERE provider = %s AND retry_at > %s",
                (selected, now),
            ).fetchone()["at"]
            if retry_at:
                raise ModelPaused("The selected model provider is paused.", retry_at)
            calls = db.execute("SELECT count(*) AS n FROM ml_model_attempts WHERE started_at >= %s", (midnight,)).fetchone()["n"]
            if calls >= limit:
                raise ModelPaused("The daily model-call budget is exhausted.", midnight + timedelta(days=1))
            attempt = db.execute("""
                INSERT INTO ml_model_attempts (provider, model, started_at, status)
                VALUES (%s, %s, %s, 'RESERVED') RETURNING id
            """, (selected, getattr(adapter, "model", None), now)).fetchone()["id"]
        started = perf_counter()
        try:
            result = adapter.complete_json(messages, schema)
        except ProviderRateLimited as error:
            retry_at = now_utc() + timedelta(seconds=error.retry_after)
            self.finish(attempt, "RATE_LIMITED", started, retry_at=retry_at)
            raise ModelPaused("The selected model provider is paused.", retry_at, attempted=True) from error
        except Exception:
            self.finish(attempt, "FAILED", started)
            raise
        self.finish(attempt, "COMPLETED", started, completion=result, estimate=gross_estimate(result, rates, selected))
        return result

    def finish(self, attempt, status, started, *, completion=None, retry_at=None, estimate=None):
        with connect(self.url) as db:
            db.execute("""
                UPDATE ml_model_attempts SET status = %s, retry_at = %s, latency_ms = %s,
                    model = COALESCE(%s, model), input_tokens = %s, output_tokens = %s, gross_estimate_usd = %s
                WHERE id = %s
            """, (status, retry_at, round((perf_counter() - started) * 1000), completion.model if completion else None,
                  completion.input_tokens if completion else None, completion.output_tokens if completion else None,
                  estimate, attempt))


def usage_today(db):
    start = now_utc().replace(hour=0, minute=0, second=0, microsecond=0)
    rows = db.execute("""
        SELECT provider, count(*) AS attempts, count(*) FILTER (WHERE status = 'RATE_LIMITED') AS rate_limited,
               count(*) FILTER (WHERE status IN ('FAILED', 'RESERVED')) AS failed_or_unconfirmed,
               sum(input_tokens) AS input_tokens_reported, sum(output_tokens) AS output_tokens_reported,
               sum(latency_ms) AS elapsed_ms_reported, max(retry_at) AS last_retry_at,
               sum(gross_estimate_usd) AS known_gross_estimate_usd,
               count(*) FILTER (WHERE gross_estimate_usd IS NULL) AS attempts_without_estimate
        FROM ml_model_attempts WHERE started_at >= %s
        GROUP BY provider ORDER BY provider
    """, (start,)).fetchall()
    return {"day_utc": start.date().isoformat(), "attempt_limit": daily_limit(), "automatic_retries": 0,
            "attempts": sum(row["attempts"] for row in rows), "providers": rows, "cash_paid_usd": None}
