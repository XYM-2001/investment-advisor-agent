"""Low-cost LLM backend wrapper: gemini_cli (default $0), gemini_api (free tier), or none."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from invest_agent.store import PortfolioStore

# Hide the console window when launched from Task Scheduler / pythonw (0 elsewhere)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


class LLMError(RuntimeError):
    """Base error for LLM invocation failures."""


class LLMUnavailableError(LLMError):
    """Raised when the configured LLM CLI or API key is missing."""


class LLMBudgetExceededError(LLMError):
    """Raised when LLM_MAX_CALLS_PER_RUN is exhausted."""


class LLMBackend(ABC):
    @abstractmethod
    def generate(self, prompt: str, model: str) -> str:
        """Generate text from prompt using model."""


class NullBackend(LLMBackend):
    def generate(self, prompt: str, model: str) -> str:
        raise LLMUnavailableError("LLM backend is set to 'none'.")


class GeminiCLIBackend(LLMBackend):
    """Headless Gemini CLI backend using Google AI Pro login ($0 incremental cost)."""

    def __init__(self, timeout: int = 600) -> None:
        self.timeout = timeout

    def _find_exe(self) -> str:
        candidates = ["gemini.cmd", "gemini"] if os.name == "nt" else ["gemini"]
        for name in candidates:
            path = shutil.which(name)
            if path:
                return path
        raise LLMUnavailableError(
            "Gemini CLI not found on PATH. Install it with: "
            "npm.cmd install -g @google/gemini-cli  "
            "then run `gemini` once interactively to log in with your Google AI Pro account."
        )

    def generate(self, prompt: str, model: str) -> str:
        exe = self._find_exe()
        # Windows cmd.exe has ~32k char command-line limit; pass large prompts via stdin
        if len(prompt) > 8000:
            cmd = [
                exe,
                "-p",
                "Follow the instructions provided via stdin.",
                "-m",
                model,
                "--output-format",
                "json",
            ]
            stdin_data: str | None = prompt
        else:
            cmd = [exe, "-p", prompt, "-m", model, "--output-format", "json"]
            stdin_data = None

        sub_env = {
            k: v
            for k, v in os.environ.items()
            if k not in {"GEMINI_API_KEY", "GOOGLE_API_KEY"}
        }

        try:
            proc = subprocess.run(
                cmd,
                input=stdin_data,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                encoding="utf-8",
                env=sub_env,
                creationflags=_NO_WINDOW,
            )
        except OSError as exc:
            raise LLMError(f"Gemini CLI could not be launched: {exc}") from exc
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise LLMError(f"Gemini CLI exited with code {proc.returncode}: {err}")

        raw_out = (proc.stdout or "").strip()
        if not raw_out:
            raise LLMError("Gemini CLI returned empty output.")
        try:
            parsed = json.loads(raw_out)
        except json.JSONDecodeError:
            # Some CLI versions print log lines before JSON; find last JSON object
            idx = raw_out.rfind("{")
            if idx != -1:
                try:
                    parsed = json.loads(raw_out[idx:])
                except json.JSONDecodeError as exc:
                    raise LLMError(f"Failed to parse Gemini CLI JSON output: {raw_out[:300]}") from exc
            else:
                raise LLMError(f"Failed to parse Gemini CLI JSON output: {raw_out[:300]}")

        if isinstance(parsed, dict) and parsed.get("error"):
            raise LLMError(f"Gemini CLI error: {parsed['error']}")
        if isinstance(parsed, dict) and "response" in parsed:
            return str(parsed["response"])
        raise LLMError(f"Unexpected Gemini CLI JSON shape: {list(parsed.keys()) if isinstance(parsed, dict) else type(parsed)}")


class AgyCLIBackend(LLMBackend):
    """Headless Antigravity CLI (`agy`) backend using Google AI Pro login ($0)."""

    MODEL_ALIASES = {
        "gemini-2.5-flash": "gemini-3.8-flash-medium",
        "gemini-2.5-pro": "gemini-4-neon-medium",
    }
    # Prompts longer than this go over stdin (stream-json) instead of the command line.
    LONG_PROMPT_CHARS = 24000

    def __init__(self, timeout: int = 300) -> None:
        self.timeout = timeout

    def _find_exe(self) -> str:
        candidates = ["agy.exe", "agy.cmd", "agy"] if os.name == "nt" else ["agy"]
        for name in candidates:
            path = shutil.which(name)
            if path:
                return path
        if os.name == "nt":
            local_app = os.environ.get("LOCALAPPDATA", "")
            if local_app:
                fallback = Path(local_app) / "agy" / "bin" / "agy.exe"
                if fallback.exists():
                    return str(fallback)
        raise LLMUnavailableError(
            "Antigravity CLI (agy) not found. Install it with: "
            "irm https://antigravity.google/cli/install.ps1 | iex  "
            "then run `agy` once to sign in with your Google AI Pro account."
        )

    def generate(self, prompt: str, model: str) -> str:
        exe = self._find_exe()
        resolved_model = self.MODEL_ALIASES.get(model, model)
        wrapped_prompt = (
            "CRITICAL: Do NOT call any tools, do NOT inspect files, and do NOT run commands. "
            "Answer directly in your response based ONLY on the prompt below.\n\n"
            + prompt
        )
        sub_env = {
            k: v
            for k, v in os.environ.items()
            if k not in {"GEMINI_API_KEY", "GOOGLE_API_KEY"}
        }
        print_timeout = f"{max(30, min(self.timeout, 300))}s"
        stdin_data: str | None = None
        use_stream = len(wrapped_prompt) > self.LONG_PROMPT_CHARS
        if use_stream:
            # Windows limits the command line to ~32k chars, so send long prompts as one
            # stream-json user message on stdin instead of a -p argument.
            cmd = [
                exe,
                "--model",
                resolved_model,
                "--input-format",
                "stream-json",
                "--output-format",
                "stream-json",
                "--disable-slash-commands",
                "--print-timeout",
                print_timeout,
                "--print=",
            ]
            stdin_data = (
                json.dumps(
                    {"event": "user", "message": {"content": wrapped_prompt}},
                    ensure_ascii=False,
                )
                + "\n"
            )
        else:
            cmd = [
                exe,
                "--model",
                resolved_model,
                "--output-format",
                "json",
                "--disable-slash-commands",
                "--print-timeout",
                print_timeout,
                "-p",
                wrapped_prompt,
            ]
        try:
            proc = subprocess.run(
                cmd,
                input=stdin_data,
                cwd=tempfile.gettempdir(),
                capture_output=True,
                text=True,
                timeout=self.timeout,
                encoding="utf-8",
                env=sub_env,
                creationflags=_NO_WINDOW,
            )
        except OSError as exc:
            raise LLMError(f"Antigravity CLI could not be launched: {exc}") from exc
        raw_out = (proc.stdout or "").strip()
        if proc.returncode != 0 and not raw_out:
            err = (proc.stderr or "").strip()
            raise LLMError(f"Antigravity CLI exited with code {proc.returncode}: {err}")
        if not raw_out:
            raise LLMError("Antigravity CLI returned empty output.")

        if use_stream:
            parsed = self._parse_stream_result(raw_out)
        else:
            try:
                parsed = json.loads(raw_out)
            except json.JSONDecodeError:
                idx = raw_out.rfind("{")
                if idx != -1:
                    try:
                        parsed = json.loads(raw_out[idx:])
                    except json.JSONDecodeError as exc:
                        raise LLMError(f"Failed to parse Antigravity CLI JSON output: {raw_out[:300]}") from exc
                else:
                    raise LLMError(f"Failed to parse Antigravity CLI JSON output: {raw_out[:300]}")

        if isinstance(parsed, dict) and (parsed.get("status") == "ERROR" or parsed.get("error")):
            raise LLMError(f"Antigravity CLI error: {parsed.get('error') or parsed}")
        if isinstance(parsed, dict) and "response" in parsed:
            return str(parsed["response"])
        raise LLMError(
            f"Unexpected Antigravity CLI JSON shape: {list(parsed.keys()) if isinstance(parsed, dict) else type(parsed)}"
        )

    @staticmethod
    def _parse_stream_result(raw_out: str) -> dict[str, Any]:
        """Return the `result` payload of the final `{"event":"result",...}` NDJSON line."""
        for line in reversed(raw_out.splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                evt = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(evt, dict) and evt.get("event") == "result" and isinstance(evt.get("result"), dict):
                return evt["result"]
        raise LLMError(f"Antigravity CLI stream had no result event: {raw_out[:300]}")


class GeminiAPIBackend(LLMBackend):
    """Google AI Studio free-tier backend via google-genai SDK with 429 retry backoff."""

    def __init__(self, api_key: str, max_retries: int = 3, base_delay: float = 2.0) -> None:
        self.api_key = api_key
        self.max_retries = max_retries
        self.base_delay = base_delay

    def generate(self, prompt: str, model: str) -> str:
        if not self.api_key:
            raise LLMUnavailableError("GEMINI_API_KEY is not set for LLM_BACKEND=gemini_api.")
        try:
            from google import genai
        except ImportError as exc:
            raise LLMUnavailableError("google-genai package is not installed.") from exc

        client = genai.Client(api_key=self.api_key)
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                resp = client.models.generate_content(model=model, contents=prompt)
                text = getattr(resp, "text", None)
                if text:
                    return str(text)
                raise LLMError("Gemini API returned empty response text.")
            except Exception as exc:
                last_exc = exc
                msg = str(exc).lower()
                is_rate_limit = "429" in msg or "resource_exhausted" in msg or "quota" in msg
                if is_rate_limit and attempt < self.max_retries:
                    time.sleep(self.base_delay * (2**attempt))
                    continue
                raise LLMError(f"Gemini API failed: {exc}") from exc
        raise LLMError(f"Gemini API failed after retries: {last_exc}")


class LLMClient:
    """Caching, budget-enforced wrapper over the configured LLMBackend."""

    def __init__(
        self,
        backend: LLMBackend,
        store: PortfolioStore | None = None,
        max_calls_per_run: int = 6,
    ) -> None:
        self.backend = backend
        self.store = store
        self.max_calls_per_run = max_calls_per_run
        self.calls_made = 0
        self.cache_hits = 0

    @staticmethod
    def hash_prompt(prompt: str, model: str) -> str:
        return hashlib.sha256(f"{model}\n{prompt}".encode("utf-8")).hexdigest()

    def complete(self, prompt: str, model: str) -> str:
        prompt_hash = self.hash_prompt(prompt, model)
        if self.store is not None:
            cached = self.store.get_llm_cache(prompt_hash)
            if cached is not None:
                self.cache_hits += 1
                return cached

        if self.calls_made >= self.max_calls_per_run:
            raise LLMBudgetExceededError(
                f"LLM call budget reached ({self.max_calls_per_run} calls per run)."
            )

        self.calls_made += 1
        response = self.backend.generate(prompt, model)
        if self.store is not None:
            self.store.set_llm_cache(prompt_hash, model, response)
        return response


def build_llm_client(
    backend_name: str,
    store: PortfolioStore | None = None,
    gemini_api_key: str = "",
    max_calls_per_run: int = 6,
) -> LLMClient:
    name = (backend_name or "agy_cli").strip().lower()
    if name == "agy_cli":
        backend: LLMBackend = AgyCLIBackend()
    elif name == "gemini_cli":
        backend = GeminiCLIBackend()
    elif name == "gemini_api":
        backend = GeminiAPIBackend(api_key=gemini_api_key)
    elif name == "none":
        backend = NullBackend()
    else:
        raise ValueError(f"Unknown LLM_BACKEND: {backend_name}")
    return LLMClient(backend=backend, store=store, max_calls_per_run=max_calls_per_run)


def extract_json_block(text: str) -> dict[str, Any]:
    """Parse JSON from raw or markdown-fenced LLM output."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            return json.loads(cleaned[start : end + 1])
        raise
