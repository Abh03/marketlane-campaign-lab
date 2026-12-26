"""Authorize and send classroom email through a personal Gmail account."""

import argparse
import base64
from email.message import EmailMessage
import json
import os
from pathlib import Path

from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from oauthlib.oauth2 import OAuth2Error
from requests import RequestException

from classroom_email import EmailRejected, EmailUncertain
from draft_store import RUNTIME


GMAIL_SEND = "https://www.googleapis.com/auth/gmail.send"
SCOPES = ("openid", "https://www.googleapis.com/auth/userinfo.email", GMAIL_SEND)
TOKEN_FILE = RUNTIME / "gmail-oauth.json"


def authorize(client_json, sender):
    if TOKEN_FILE.exists():
        raise ValueError("Gmail authorization already exists. Review or remove the local token before reconnecting.")
    flow = InstalledAppFlow.from_client_secrets_file(str(client_json), scopes=SCOPES)
    credentials = flow.run_local_server(
        host="127.0.0.1", port=0, timeout_seconds=300,
        authorization_prompt_message="Open the Google authorization window in your browser.",
        success_message="Authorization received. Return to MarketLane to check the connected account.",
        prompt="select_account consent",
    )
    with AuthorizedSession(credentials, max_refresh_attempts=0) as session:
        response = session.get("https://openidconnect.googleapis.com/v1/userinfo", timeout=10)
        response.raise_for_status()
        identity = response.json()
    if identity.get("email", "").casefold() != sender.casefold() or not identity.get("email_verified"):
        raise ValueError("The authorized account did not match the verified sender you specified.")
    if not credentials.refresh_token:
        raise ValueError("Google did not return an authorization that can be reused.")
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    with TOKEN_FILE.open("x", encoding="utf-8") as file:
        json.dump({"sender": identity["email"], "credentials": json.loads(credentials.to_json())}, file)
    print("Gmail connected for send-only email.")


class Gmail:
    provider_name = "gmail"

    def __init__(self):
        if not TOKEN_FILE.is_file():
            raise ValueError("Authorize the Gmail sender before choosing the Gmail provider.")
        data = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
        self.sender = data["sender"]
        self.credentials = Credentials.from_authorized_user_info(data["credentials"], SCOPES)
        if not self.credentials.has_scopes([GMAIL_SEND]):
            raise ValueError("The saved Gmail authorization lacks send permission.")
        self.reply_to = os.getenv("MARKETLANE_CLASSROOM_REPLY_TO", "").strip() or self.sender

    def send(self, destination, subject, body, request_key, *, html=None):
        message = EmailMessage()
        message["From"] = self.sender
        message["To"] = destination
        message["Reply-To"] = self.reply_to
        message["Subject"] = subject
        message["Message-ID"] = f"<{request_key.rsplit('/', 1)[-1]}@marketlane.invalid>"
        message.set_content(body)
        if html:
            message.add_alternative(html, subtype="html")
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
        try:
            if not self.credentials.valid:
                self.credentials.refresh(Request())
        except (RequestException, GoogleAuthError) as error:
            raise EmailRejected("Gmail authorization could not be refreshed before sending.") from error
        try:
            with AuthorizedSession(self.credentials, max_refresh_attempts=0) as session:
                response = session.post(
                    "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                    json={"raw": raw}, timeout=12, allow_redirects=False,
                )
            if response.status_code in {400, 401, 403, 404, 429}:
                raise EmailRejected(f"Gmail HTTP {response.status_code}")
            if response.status_code != 200:
                raise EmailUncertain(f"Gmail HTTP {response.status_code}")
            result = response.json()
            if not isinstance(result.get("id"), str) or not result["id"]:
                raise EmailUncertain("Gmail acceptance could not be confirmed.")
            return result["id"]
        except (RequestException, GoogleAuthError, AttributeError, ValueError) as error:
            raise EmailUncertain("Gmail acceptance could not be confirmed.") from error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=Path, required=True)
    parser.add_argument("--sender", required=True)
    args = parser.parse_args()
    try:
        authorize(args.client, args.sender)
    except (ValueError, OSError, RequestException, GoogleAuthError, OAuth2Error):
        parser.exit(1, "Gmail authorization did not complete. Check the browser prompt and the selected account.\n")


if __name__ == "__main__":
    main()
