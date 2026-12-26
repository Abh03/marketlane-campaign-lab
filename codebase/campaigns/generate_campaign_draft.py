"""Generate and preview one pair of campaign message templates through the configured AI provider."""

import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import psycopg

from ai_provider import AIProvider, ProviderError, configured_provider
from draft_store import connect, database_url, initialize_model_usage, lock_writes
from model_usage import MeteredProvider
from preview_campaign import DRAFT, build_preview, write_preview


CAMPAIGNS = Path(__file__).resolve().parent
PROMPT = CAMPAIGNS / "prompts" / "email_drafting_v1.txt"
VARIANT_IDS = ("A", "B")
COPY_LIMITS = {"subject": 52, "body": 150}
NO_OFFER_CHECK = re.compile(
    r"https?://|www\.|[@<>{}\d%$₹€£]|"
    r"\b(discounts?|coupons?|deals?|offers?|sales?|free|guaranteed?|guarantees|"
    r"stock|availability|noticed|tracked|we know|we saw|you’ve been|you have been|"
    r"limited time|today only|right now|cheapest|lowest price|save money|new arrivals|new products)\b",
    re.IGNORECASE,
)


def campaign_context(draft):
    if draft["status"] != "DRAFT" or draft["mode"] != "SIMULATED":
        raise ValueError("Generation requires a simulated draft.")
    if draft["audience"]["channel"] != "EMAIL" or draft["offer_id"] is not None:
        raise ValueError("This drafting prompt supports email campaigns without an offer.")
    return {
        "campaign_objective": draft["objective"],
        "channel": "email",
        "offer": None,
        "audience_description": "Repeat buyers with relatively few recent app visits.",
    }


def schema_object(properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def assemble_variants(copy):
    if not isinstance(copy, dict) or set(copy) != set(VARIANT_IDS):
        raise ValueError("Draft needs exactly two variants, A and B.")
    variants = {}
    for variant_id in VARIANT_IDS:
        fields = copy[variant_id]
        if not isinstance(fields, dict) or set(fields) != set(COPY_LIMITS):
            raise ValueError(f"Variant {variant_id} needs a subject and body.")
        for field, limit in COPY_LIMITS.items():
            text = fields[field]
            if (not isinstance(text, str) or not text or not text[0].isalpha()
                    or not text.isprintable() or len(text) > limit or NO_OFFER_CHECK.search(text)):
                raise ValueError(f"{variant_id} {field} did not pass the plain-text or no-offer checks.")
        body = fields["body"].strip()
        punctuation = "" if body.endswith((".", "!", "?")) else "."
        variants[variant_id] = {
            "subject": "{category_subject_prefix}" + fields["subject"].strip(),
            "body": body + punctuation + " Browse {category_topic}.",
        }
    if any(variants["A"][field].casefold() == variants["B"][field].casefold() for field in COPY_LIMITS):
        raise ValueError("A and B need distinct subject lines and bodies.")
    return variants


def generate_copy(draft, provider: AIProvider | None = None):
    return generate_context_copy(campaign_context(draft), provider)


def generate_context_copy(context, provider: AIProvider | None = None):
    messages = [
        {"role": "system", "content": PROMPT.read_text(encoding="utf-8")},
        {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
    ]
    variant_schema = schema_object({field: {"type": "string"} for field in COPY_LIMITS})
    schema = schema_object({variant: variant_schema for variant in VARIANT_IDS})
    result = (provider or configured_provider()).complete_json(messages, schema)
    assemble_variants(result.content)
    generation = {
        "provider": result.provider,
        "model": result.model,
        "response_id": result.response_id,
        "prompt_version": PROMPT.stem,
        "campaign_brief": context,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "latency_ms": result.latency_ms,
        "requests": 1,
        "review_status": "PENDING",
    }
    return result.content, generation


def apply_copy(draft, copy):
    return {
        **draft,
        "variants": {
            variant: {**draft["variants"][variant], **fields}
            for variant, fields in assemble_variants(copy).items()
        },
    }


def generate(source_path):
    draft = json.loads(source_path.read_text(encoding="utf-8"))
    url = database_url()
    with connect(url) as db:
        lock_writes(db)
        initialize_model_usage(db)
    copy, generation = generate_copy(draft, MeteredProvider(url))
    draft = apply_copy(draft, copy)
    draft["draft_version"] += 1
    draft["generation"] = generation
    examples, audience_size, personalized = build_preview(draft, max_lengths={"subject": 80, "body": 240})
    stamp = datetime.fromisoformat(generation["created_at_utc"]).strftime("%Y%m%dT%H%M%S%fZ")
    generated = source_path.with_name(f"{source_path.stem}.generated-{stamp}.json")
    with generated.open("x", encoding="utf-8") as file:
        json.dump(draft, file, indent=2, ensure_ascii=False)
        file.write("\n")
    preview = write_preview(generated, examples)
    print(f"Saved draft: {generated}")
    print(f"Saved preview: {preview}")
    print(f"Email screen: {audience_size} | category wording: {personalized} | general wording: {audience_size - personalized}")
    print(f"{generation['provider']}: {generation['input_tokens']} input tokens, "
          f"{generation['output_tokens']} output tokens, {generation['latency_ms']} ms.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--draft", type=Path, default=DRAFT)
    args = parser.parse_args()
    try:
        generate(args.draft)
    except (OSError, ProviderError, ValueError, KeyError, IndexError, psycopg.Error, RuntimeError) as error:
        if isinstance(error, OSError):
            parser.exit(1, "Generation failed while accessing the API or local files.\n")
        if isinstance(error, psycopg.Error):
            parser.exit(1, "Generation could not access the model usage ledger.\n")
        if isinstance(error, (KeyError, IndexError, json.JSONDecodeError)):
            parser.exit(1, "Generation returned an incomplete API response or read an invalid draft.\n")
        parser.exit(1, f"Generation failed: {error}\n")


if __name__ == "__main__":
    main()
