"""Resend adapter for explicitly authorized classroom email."""

import http.client
import json
import os
from contextlib import closing


class EmailRejected(Exception):
    """The provider explicitly rejected this request."""


class EmailUncertain(Exception):
    """The provider may already have processed this request."""


class Resend:
    provider_name = "resend"

    def __init__(self):
        self.key = os.getenv("RESEND_API_KEY", "").strip()
        self.sender = os.getenv("MARKETLANE_CLASSROOM_FROM", "").strip()
        self.reply_to = os.getenv("MARKETLANE_CLASSROOM_REPLY_TO", "").strip()
        if not all((self.key, self.sender, self.reply_to)):
            raise ValueError("Configure RESEND_API_KEY, MARKETLANE_CLASSROOM_FROM and MARKETLANE_CLASSROOM_REPLY_TO.")

    def send(self, destination, subject, body, request_key, *, html=None):
        payload = {"from": self.sender, "to": [destination], "subject": subject, "text": body,
                   "reply_to": self.reply_to}
        if html:
            payload["html"] = html
        if request_key.startswith("classroom-delivery/"):
            payload["tags"] = [{"name": "marketlane_attempt", "value": request_key.split("/", 1)[1]}]
        try:
            with closing(http.client.HTTPSConnection("api.resend.com", timeout=10)) as connection:
                connection.request("POST", "/emails", body=json.dumps(payload).encode("utf-8"), headers={
                    "Authorization": f"Bearer {self.key}", "Content-Type": "application/json",
                    "Idempotency-Key": request_key,
                })
                with connection.getresponse() as response:
                    if response.status in {400, 401, 403, 404, 422, 429}:
                        raise EmailRejected(f"Resend HTTP {response.status}")
                    if not 200 <= response.status < 300:
                        raise EmailUncertain(f"Resend HTTP {response.status}")
                    result = json.load(response)
                    if not isinstance(result.get("id"), str) or not result["id"]:
                        raise EmailUncertain("Recipient acceptance could not be confirmed.")
                    return result["id"]
        except (OSError, http.client.HTTPException, ValueError, AttributeError) as error:
            raise EmailUncertain("Provider response could not be confirmed.") from error
