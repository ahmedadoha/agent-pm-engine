"""Multi-provider LLM router with HTTP 429 Retry-After backoff and Claude CLI support."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from engine.schemas import ModelRoleConfig, PortfolioState


class BudgetExceededError(RuntimeError):
    """Raised when estimated monthly spend reaches monthly_budget_usd_cap."""


class LLMProviderError(RuntimeError):
    """Raised when an LLM provider fails or is misconfigured."""


@dataclass
class LLMResponse:
    content: str
    provider: str
    model: str
    estimated_cost_usd: float = 0.0
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None


def locate_claude_binary() -> Optional[str]:
    direct = shutil.which("claude")
    if direct:
        return direct
    home = Path.home()
    for cand in (
        home / ".local" / "bin" / "claude.exe",
        home / ".local" / "bin" / "claude",
    ):
        if cand.is_file():
            return str(cand)
    return None


def _post_json_with_retry(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: int = 120,
    max_retries: int = 2,
) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    for attempt in range(max_retries + 1):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            detail = err.read().decode("utf-8", errors="replace")[:500]
            if err.code == 429 and attempt < max_retries:
                retry_after = err.headers.get("Retry-After")
                try:
                    wait_s = min(30.0, max(1.0, float(retry_after))) if retry_after else float(2 ** (attempt + 1))
                except ValueError:
                    wait_s = float(2 ** (attempt + 1))
                time.sleep(wait_s)
                continue
            raise LLMProviderError(f"HTTP {err.code} from {url}: {detail}") from err
        except urllib.error.URLError as err:
            raise LLMProviderError(f"Network error calling {url}: {err.reason}") from err
    raise LLMProviderError(f"Exhausted retries calling {url}")


def _estimate_cost(provider: str, input_chars: int, output_chars: int) -> float:
    if provider == "claude_cli" or provider == "mock":
        return 0.0
    in_tok = input_chars / 4.0
    out_tok = output_chars / 4.0
    if provider == "gemini":
        return round((in_tok * 0.15 + out_tok * 0.60) / 1_000_000, 6)
    if provider == "anthropic":
        return round((in_tok * 3.0 + out_tok * 15.0) / 1_000_000, 6)
    return round((in_tok * 0.30 + out_tok * 1.20) / 1_000_000, 6)


def call_gemini(role_cfg: ModelRoleConfig, system_prompt: str, user_prompt: str) -> LLMResponse:
    env_name = role_cfg.api_key_env or "GEMINI_API_KEY"
    api_key = os.environ.get(env_name, "").strip()
    if not api_key:
        raise LLMProviderError(f"Missing API key environment variable: {env_name}")
    base = (role_cfg.base_url or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
    url = f"{base}/models/{role_cfg.model}:generateContent?key={urllib.parse.quote(api_key, safe='')}"
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {"maxOutputTokens": 4096},
    }
    data = _post_json_with_retry(url, {"Content-Type": "application/json"}, payload)
    candidates = data.get("candidates") or []
    if not candidates:
        raise LLMProviderError("Gemini returned no candidates.")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "\n".join(p["text"] for p in parts if isinstance(p, dict) and "text" in p).strip()
    cost = _estimate_cost("gemini", len(system_prompt) + len(user_prompt), len(text))
    usage = data.get("usageMetadata") or {}
    return LLMResponse(
        content=text, provider="gemini", model=role_cfg.model, estimated_cost_usd=cost,
        input_tokens=usage.get("promptTokenCount"), output_tokens=usage.get("candidatesTokenCount"),
    )


def call_openai_compat(role_cfg: ModelRoleConfig, system_prompt: str, user_prompt: str) -> LLMResponse:
    env_name = role_cfg.api_key_env or "OPENAI_API_KEY"
    api_key = os.environ.get(env_name, "").strip()
    base = (role_cfg.base_url or "https://api.openai.com/v1").rstrip("/")
    url = f"{base}/chat/completions"
    is_local = "localhost" in url or "127.0.0.1" in url
    if not api_key and not is_local:
        raise LLMProviderError(f"Missing API key environment variable: {env_name}")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {
        "model": role_cfg.model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "max_tokens": 4096,
    }
    data = _post_json_with_retry(url, headers, payload)
    choices = data.get("choices") or []
    if not choices:
        raise LLMProviderError("OpenAI-compatible endpoint returned no choices.")
    text = ((choices[0].get("message") or {}).get("content") or "").strip()
    cost = _estimate_cost("openai_compat", len(system_prompt) + len(user_prompt), len(text))
    usage = data.get("usage") or {}
    return LLMResponse(
        content=text, provider="openai_compat", model=role_cfg.model, estimated_cost_usd=cost,
        input_tokens=usage.get("prompt_tokens"), output_tokens=usage.get("completion_tokens"),
    )


def call_anthropic(role_cfg: ModelRoleConfig, system_prompt: str, user_prompt: str) -> LLMResponse:
    env_name = role_cfg.api_key_env or "ANTHROPIC_API_KEY"
    api_key = os.environ.get(env_name, "").strip()
    if not api_key:
        raise LLMProviderError(f"Missing API key environment variable: {env_name}")
    base = (role_cfg.base_url or "https://api.anthropic.com/v1").rstrip("/")
    url = f"{base}/messages"
    headers = {
        "Content-Type": "application/json",
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    }
    payload = {
        "model": role_cfg.model,
        "max_tokens": 4096,
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_prompt}],
    }
    data = _post_json_with_retry(url, headers, payload)
    blocks = data.get("content") or []
    text = "\n".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text").strip()
    cost = _estimate_cost("anthropic", len(system_prompt) + len(user_prompt), len(text))
    usage = data.get("usage") or {}
    return LLMResponse(
        content=text, provider="anthropic", model=role_cfg.model, estimated_cost_usd=cost,
        input_tokens=usage.get("input_tokens"), output_tokens=usage.get("output_tokens"),
    )


def call_claude_cli(
    role_cfg: ModelRoleConfig,
    system_prompt: str,
    user_prompt: str,
    cwd: Optional[str] = None,
    timeout_seconds: int = 180,
) -> LLMResponse:
    binary = locate_claude_binary()
    if not binary:
        raise LLMProviderError("Claude CLI not found on PATH or at ~/.local/bin/claude.exe.")
    cmd = [
        binary,
        "-p",
        "--output-format",
        "text",
        "--tools",
        "Read,Glob,Grep",
    ]
    if role_cfg.model:
        cmd.extend(["--model", role_cfg.model])
    combined_prompt = f"{system_prompt}\n\n---\n\n{user_prompt}"
    proc = subprocess.run(
        cmd,
        input=combined_prompt,
        cwd=cwd if cwd and Path(cwd).exists() else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout_seconds,
    )
    if proc.returncode != 0:
        err_msg = (proc.stderr or proc.stdout or "").strip()[:400]
        raise LLMProviderError(f"Claude CLI exited {proc.returncode}: {err_msg}")
    return LLMResponse(
        content=(proc.stdout or "").strip(),
        provider="claude_cli",
        model=role_cfg.model,
        estimated_cost_usd=0.0,
    )


def locate_codex_binary() -> Optional[str]:
    import shutil

    return shutil.which("codex")


def call_codex_cli(
    role_cfg: ModelRoleConfig,
    system_prompt: str,
    user_prompt: str,
    timeout_seconds: int = 180,
) -> LLMResponse:
    """Codex CLI signed in with the owner's ChatGPT plan: read-only sandbox, prompt on stdin."""
    binary = locate_codex_binary()
    if not binary:
        raise LLMProviderError("Codex CLI not found on PATH.")
    cmd = [binary, "exec", "--skip-git-repo-check", "--sandbox", "read-only"]
    if role_cfg.model:
        cmd.extend(["--model", role_cfg.model])
    cmd.append("-")  # read the prompt from stdin
    proc = subprocess.run(
        cmd,
        input=f"{system_prompt}\n\n---\n\n{user_prompt}",
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout_seconds,
    )
    if proc.returncode != 0:
        raise LLMProviderError(f"Codex CLI exited {proc.returncode}: {(proc.stderr or '').strip()[:400]}")
    return LLMResponse(
        content=(proc.stdout or "").strip(),
        provider="codex_cli",
        model=role_cfg.model,
        estimated_cost_usd=0.0,
    )


SUBSCRIPTION_PROVIDERS = frozenset({"claude_cli", "codex_cli"})


def price_response(role_cfg: ModelRoleConfig, resp: LLMResponse) -> float:
    """Cost of one call: 0 for free tiers and subscriptions; settings prices × reported tokens;
    otherwise the built-in character-based estimate."""
    if role_cfg.free_tier or resp.provider in SUBSCRIPTION_PROVIDERS or resp.provider == "mock":
        return 0.0
    if (
        role_cfg.price_in_per_million is not None
        and role_cfg.price_out_per_million is not None
        and resp.input_tokens is not None
        and resp.output_tokens is not None
    ):
        return round(
            (resp.input_tokens * role_cfg.price_in_per_million + resp.output_tokens * role_cfg.price_out_per_million)
            / 1_000_000,
            6,
        )
    return resp.estimated_cost_usd


class LLMRouter:
    """Routes partner and portfolio calls with budget cap enforcement."""

    def __init__(
        self,
        mock_handler: Optional[Callable[[ModelRoleConfig, str, str], str]] = None,
        usage_log: Optional[Path] = None,
    ) -> None:
        self.mock_handler = mock_handler
        self.usage_log = usage_log  # USAGE_LOG.jsonl: one line per call (for the scorecard)

    def complete(
        self,
        role_cfg: ModelRoleConfig,
        system_prompt: str,
        user_prompt: str,
        cwd: Optional[str] = None,
        state: Optional[PortfolioState] = None,
        monthly_budget_cap: float = 15.0,
        job: str = "",
    ) -> LLMResponse:
        if state is not None and state.monthly_spend_usd >= monthly_budget_cap:
            raise BudgetExceededError(
                f"Monthly LLM spend (${state.monthly_spend_usd:.2f}) reached cap (${monthly_budget_cap:.2f})."
            )

        if self.mock_handler is not None or role_cfg.provider == "mock":
            text = self.mock_handler(role_cfg, system_prompt, user_prompt) if self.mock_handler else "{}"
            resp = LLMResponse(content=text, provider="mock", model=role_cfg.model, estimated_cost_usd=0.0)
        elif role_cfg.provider == "gemini":
            resp = call_gemini(role_cfg, system_prompt, user_prompt)
        elif role_cfg.provider == "openai_compat":
            resp = call_openai_compat(role_cfg, system_prompt, user_prompt)
        elif role_cfg.provider == "anthropic":
            resp = call_anthropic(role_cfg, system_prompt, user_prompt)
        elif role_cfg.provider == "claude_cli":
            resp = call_claude_cli(role_cfg, system_prompt, user_prompt, cwd=cwd)
        elif role_cfg.provider == "codex_cli":
            resp = call_codex_cli(role_cfg, system_prompt, user_prompt)
        else:
            raise LLMProviderError(f"Unsupported provider: {role_cfg.provider}")

        resp.estimated_cost_usd = price_response(role_cfg, resp)
        if state is not None:
            state.monthly_spend_usd = round(state.monthly_spend_usd + resp.estimated_cost_usd, 6)
        self._log_usage(role_cfg, resp, job)
        return resp

    def _log_usage(self, role_cfg: ModelRoleConfig, resp: LLMResponse, job: str) -> None:
        if self.usage_log is None:
            return
        import json
        from datetime import datetime, timezone

        entry = {
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "job": job,
            "provider": resp.provider,
            "model": resp.model,
            "in": resp.input_tokens,
            "out": resp.output_tokens,
            "cost": resp.estimated_cost_usd,
            "free": bool(role_cfg.free_tier),
            "subscription": resp.provider in SUBSCRIPTION_PROVIDERS,
        }
        try:
            self.usage_log.parent.mkdir(parents=True, exist_ok=True)
            with open(self.usage_log, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry) + "\n")
        except OSError:
            pass

    def complete_chain(
        self,
        chain: list[ModelRoleConfig],
        system_prompt: str,
        user_prompt: str,
        state: Optional[PortfolioState] = None,
        monthly_budget_cap: float = 15.0,
    ) -> LLMResponse:
        """Try each provider in order; move to the next one when a provider fails or hits a limit."""
        errors: list[str] = []
        for role_cfg in chain:
            try:
                return self.complete(
                    role_cfg, system_prompt, user_prompt, state=state,
                    monthly_budget_cap=monthly_budget_cap, job="telegram",
                )
            except BudgetExceededError:
                raise
            except Exception as exc:  # provider down, missing key, rate limit, CLI missing …
                errors.append(f"{role_cfg.provider}: {exc}")
        raise LLMProviderError("All providers in the chain failed: " + " | ".join(errors))
