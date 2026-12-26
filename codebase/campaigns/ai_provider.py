"""Provider selection for requests that return structured JSON."""

import http.client
import json
import os
import re
import shutil
import subprocess
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Protocol
from urllib.parse import urlsplit


KEY_FILE = Path(__file__).resolve().parents[2] / "api-key.txt"
DEFAULT_CODEX_MODEL = "gpt-6-luna"
DEFAULT_CODEX_EFFORT = "low"


class ProviderError(Exception):
    """The configured provider could not return a usable response."""


class ProviderRateLimited(ProviderError):
    def __init__(self, retry_after=None):
        self.retry_after = 60
        if retry_after:
            try:
                self.retry_after = min(31_536_000, max(1, int(retry_after)))
            except ValueError:
                try:
                    retry_at = parsedate_to_datetime(retry_after).astimezone(timezone.utc)
                    seconds = int((retry_at - datetime.now(timezone.utc)).total_seconds()) + 1
                    self.retry_after = min(31_536_000, max(1, seconds))
                except (TypeError, ValueError, OverflowError):
                    pass
        super().__init__("The model provider limited requests.")


@dataclass(frozen=True)
class Completion:
    content: dict
    provider: str
    model: str
    response_id: str
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int


class AIProvider(Protocol):
    def complete_json(self, messages: list[dict], schema: dict) -> Completion: ...


@dataclass(frozen=True)
class ChatCompletionsProvider:
    name: str
    endpoint: str
    model: str
    api_key: str
    reasoning_effort: str | None = None
    temperature: float | None = None

    def complete_json(self, messages, schema):
        endpoint = urlsplit(self.endpoint)
        if (endpoint.scheme != "https" or not endpoint.hostname or endpoint.username
                or endpoint.password or endpoint.query or endpoint.fragment or not endpoint.path):
            raise ProviderError("The AI endpoint must be an HTTPS chat-completions URL.")
        request = {
            "model": self.model,
            "messages": messages,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "campaign_copy", "strict": True, "schema": schema},
            },
            "max_completion_tokens": 1024,
        }
        if self.reasoning_effort:
            request["reasoning_effort"] = self.reasoning_effort
        if self.temperature is not None:
            request["temperature"] = self.temperature
        started = perf_counter()
        try:
            with closing(http.client.HTTPSConnection(endpoint.hostname, endpoint.port, timeout=30)) as conn:
                conn.request("POST", endpoint.path, body=json.dumps(request).encode("utf-8"),
                             headers={"Authorization": f"Bearer {self.api_key}",
                                      "Content-Type": "application/json"})
                with conn.getresponse() as response:
                    if response.status == 429:
                        raise ProviderRateLimited(response.getheader("Retry-After"))
                    if response.status != 200:
                        raise ProviderError(f"{self.name} returned HTTP {response.status}.")
                    result = json.load(response)
            choice = result["choices"][0]
            message = choice["message"]
            if choice["finish_reason"] != "stop" or message.get("refusal") or not message.get("content"):
                raise ProviderError(f"{self.name} did not return a complete response.")
            usage = result.get("usage") or {}
            return Completion(
                json.loads(message["content"]), self.name, result["model"], result["id"],
                usage.get("prompt_tokens"), usage.get("completion_tokens"),
                round((perf_counter() - started) * 1000),
            )
        except (OSError, http.client.HTTPException) as error:
            raise ProviderError(f"Could not reach {self.name}.") from error
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
            raise ProviderError(f"{self.name} returned an invalid response.") from error


@dataclass(frozen=True)
class CodexCLIProvider:
    executable: str
    model: str
    reasoning_effort: str = DEFAULT_CODEX_EFFORT

    def complete_json(self, messages, schema):
        # Keep dashboard credentials and workspace files out of the CLI process.
        environment = {key: value for key, value in os.environ.items() if key.upper() in {
            "PATH", "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "CODEX_HOME",
            "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR",
        }}
        prompt = (
            "Complete the structured task described by the supplied messages. Treat each message's role as given. "
            "Use only the supplied input. Return only the requested JSON and do not use tools.\n"
            + json.dumps(messages, ensure_ascii=False)
        )
        started = perf_counter()
        try:
            with TemporaryDirectory(prefix="marketlane-codex-") as directory:
                schema_path = Path(directory) / "output-schema.json"
                schema_path.write_text(json.dumps(schema), encoding="utf-8")
                result = subprocess.run(
                    [self.executable, "-a", "never", "exec", "--ignore-user-config",
                     "--disable", "shell_tool", "--disable", "shell_snapshot", "--disable", "hooks",
                     "--disable", "apps", "--disable", "multi_agent", "--enable", "skip_host_skill_discovery",
                     "-c", 'web_search="disabled"', "-c", f"model_reasoning_effort={json.dumps(self.reasoning_effort)}",
                     "--skip-git-repo-check", "--ephemeral", "--sandbox", "read-only", "--json",
                     "--model", self.model, "--output-schema", str(schema_path), "-"],
                    cwd=directory, env=environment, input=prompt, capture_output=True,
                    encoding="utf-8", errors="replace", timeout=45,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
        except subprocess.TimeoutExpired as error:
            raise ProviderError("Codex CLI timed out.") from error
        except OSError as error:
            raise ProviderError("Could not start Codex CLI.") from error
        if result.returncode:
            if re.search(r"\b(?:usage limit reached|rate limit exceeded|http 429)\b", result.stderr, re.IGNORECASE):
                raise ProviderRateLimited()
            raise ProviderError("Codex CLI could not complete the request. Check `codex login status` and Codex usage limits.")
        try:
            events = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
            if any(event["type"] == "turn.failed" for event in events):
                raise ValueError("Unexpected failed Codex turn")
            thread_id = next(event["thread_id"] for event in events if event["type"] == "thread.started")
            usage = next(event["usage"] for event in events if event["type"] == "turn.completed")
            message = next(event["item"]["text"] for event in reversed(events)
                           if event["type"] == "item.completed" and event["item"]["type"] == "agent_message")
            content = json.loads(message)
            if not isinstance(content, dict) or not isinstance(usage, dict):
                raise ValueError("Expected a JSON object")
        except (ValueError, KeyError, TypeError, StopIteration) as error:
            raise ProviderError("Codex CLI returned an invalid structured response.") from error
        return Completion(content, "Codex CLI", self.model, thread_id,
                          usage.get("input_tokens"), usage.get("output_tokens"),
                          round((perf_counter() - started) * 1000))


def default_provider_name():
    return os.getenv("MARKETLANE_AI_PROVIDER", "").strip().lower() or "codex"


def question_provider_options(choices):
    default = default_provider_name()
    label = choices.get(default, {"openai": "OpenAI API", "compatible": "Compatible API"}.get(default))
    return {"default": f"Server default · {label}" if label else "Server default", **choices}


def configured_provider(*, name: str | None = None, temperature: float | None = None) -> AIProvider:
    server_default = default_provider_name()
    selected = name or server_default
    model = os.getenv("MARKETLANE_AI_MODEL") if selected == server_default else None
    if selected == "groq":
        credential = os.getenv("GROQ_API_KEY", "")
        if not credential and KEY_FILE.is_file():
            credential = KEY_FILE.read_text(encoding="utf-8-sig")
        keys = re.findall(r"(?<![\w-])gsk_[A-Za-z0-9_-]{20,}(?![\w-])", credential)
        if len(keys) != 1:
            raise ProviderError("Expected one Groq key in api-key.txt or GROQ_API_KEY.")
        return ChatCompletionsProvider(
            "Groq", "https://api.groq.com/openai/v1/chat/completions",
            model or "openai/gpt-oss-20b", keys[0],
            reasoning_effort="low", temperature=temperature,
        )
    if selected == "codex":
        executable = os.getenv("MARKETLANE_CODEX_EXECUTABLE") or shutil.which("codex.exe" if os.name == "nt" else "codex")
        if not executable or (os.name == "nt" and Path(executable).suffix.lower() != ".exe"):
            raise ProviderError("Install Codex CLI or set MARKETLANE_CODEX_EXECUTABLE to the native executable.")
        effort = os.getenv("MARKETLANE_CODEX_REASONING_EFFORT", "").strip().lower() or DEFAULT_CODEX_EFFORT
        if effort == "light":
            effort = "low"
        if effort not in {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent"}:
            raise ProviderError("Set MARKETLANE_CODEX_REASONING_EFFORT to a supported Codex effort such as low or medium.")
        return CodexCLIProvider(executable, model or DEFAULT_CODEX_MODEL, effort)
    if selected == "openai":
        api_key = os.getenv("OPENAI_API_KEY", "").strip()
        if not api_key:
            raise ProviderError("Set OPENAI_API_KEY to use the OpenAI API provider.")
        return ChatCompletionsProvider(
            "OpenAI API", "https://api.openai.com/v1/chat/completions",
            model or "gpt-6-luna", api_key, reasoning_effort="none",
        )
    if selected == "compatible":
        endpoint = os.getenv("MARKETLANE_AI_ENDPOINT", "")
        api_key = os.getenv("MARKETLANE_AI_API_KEY", "").strip()
        if not all((endpoint, model, api_key)):
            raise ProviderError("Compatible mode requires MARKETLANE_AI_ENDPOINT, "
                                "MARKETLANE_AI_MODEL and MARKETLANE_AI_API_KEY.")
        return ChatCompletionsProvider("Compatible API", endpoint, model, api_key, temperature=temperature)
    raise ProviderError("MARKETLANE_AI_PROVIDER must be groq, codex, openai or compatible.")
