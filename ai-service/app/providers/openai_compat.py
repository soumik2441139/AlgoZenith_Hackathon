"""Configurable OpenAI-compatible AI provider (OpenAI, Groq, Gemini OpenAI-compat, Ollama).

Uses httpx directly (no heavy agent frameworks) with:
- Host allowlist validation (enforced in Settings)
- Explicit timeouts and bounded retries on transient errors only (429 / 5xx / timeout)
- Never retries auth/config errors (401/403/400)
- Single bounded JSON repair attempt when output is malformed
- Secret redaction on all normalized errors
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import httpx

from app.config import Settings
from app.prompts import build_repair_messages
from app.providers.base import BaseAIProvider, ProviderError, ProviderErrorKind, ProviderResult
from app.security import redact_secrets
from app.security.budget import AIBudgetGuard


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Parse a JSON object from provider output, tolerating fenced JSON blocks."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        # Attempt substring extraction between first '{' and last '}'
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            parsed = json.loads(cleaned[start : end + 1])
        else:
            raise exc
    if not isinstance(parsed, dict):
        raise ValueError("Provider JSON output must be a top-level JSON object.")
    return parsed


class OpenAICompatProvider(BaseAIProvider):
    """Provider implementation for OpenAI-compatible chat completions APIs."""

    def __init__(self, settings: Settings, http_client: httpx.AsyncClient | None = None) -> None:
        self._settings = settings
        self._client = http_client

    @property
    def provider_name(self) -> str:
        return self._settings.ai_provider

    @property
    def model_name(self) -> str:
        return self._settings.ai_model

    def is_available(self) -> bool:
        return self._settings.ai_enabled and self._settings.has_credentials()

    def _build_headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        api_key = self._settings.resolved_api_key()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers

    async def _post_once(
        self,
        client: httpx.AsyncClient,
        messages: list[dict[str, str]],
        max_tokens: int,
        budget_guard: AIBudgetGuard | None = None,
        user_scope: str | None = None,
    ) -> tuple[str, dict[str, int] | None]:
        url = self._settings.resolved_endpoint_url()
        payload: dict[str, Any] = {
            "model": self._settings.ai_model,
            "messages": messages,
            "temperature": 0.1,
            "max_tokens": max_tokens,
        }
        if self._settings.ai_provider in {"openai", "groq", "gemini_compat"}:
            payload["response_format"] = {"type": "json_object"}

        reserved = 0.0
        reservation_id: str | None = None
        if budget_guard is not None:
            # UTF-8 bytes plus framing margin is a conservative token upper bound
            # for these byte-tokenized providers, unlike a fixed prompt estimate.
            prompt_bound = len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) + 512
            if hasattr(budget_guard, "reserve_live_call_with_id"):
                allowed, reason, reserved, reservation_id = budget_guard.reserve_live_call_with_id(
                    user_scope,
                    estimated_prompt_tokens=prompt_bound,
                    estimated_completion_tokens=max_tokens,
                )
            else:
                allowed, reason, reserved = budget_guard.reserve_live_call(
                    user_scope,
                    estimated_prompt_tokens=prompt_bound,
                    estimated_completion_tokens=max_tokens,
                )
            if not allowed:
                raise ProviderError(
                    ProviderErrorKind.COST_CONTROL,
                    f"AI cost control active ({reason}).",
                    retryable=False,
                )

        try:
            response = await client.post(
                url,
                headers=self._build_headers(),
                json=payload,
                timeout=self._settings.ai_timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            if budget_guard is not None and reservation_id and hasattr(budget_guard, "reconcile_reservation"):
                budget_guard.reconcile_reservation(reservation_id=reservation_id, billing_outcome="unknown")
            raise ProviderError(
                ProviderErrorKind.TIMEOUT,
                f"AI provider timed out after {self._settings.ai_timeout_seconds}s.",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            if budget_guard is not None and reservation_id and hasattr(budget_guard, "reconcile_reservation"):
                budget_guard.reconcile_reservation(reservation_id=reservation_id, billing_outcome="unknown")
            raise ProviderError(
                ProviderErrorKind.UNAVAILABLE,
                redact_secrets(f"AI provider network error: {type(exc).__name__}"),
                retryable=True,
            ) from exc

        status = response.status_code
        if status in {401, 403}:
            raise ProviderError(
                ProviderErrorKind.AUTH_ERROR,
                "AI provider authentication failed. Check AI_API_KEY configuration.",
                retryable=False,
                status_code=status,
            )
        if status == 429:
            raise ProviderError(
                ProviderErrorKind.RATE_LIMIT,
                "AI provider rate limit exceeded.",
                retryable=True,
                status_code=status,
            )
        if status == 400:
            body_preview = redact_secrets(response.text)[:300]
            kind = (
                ProviderErrorKind.CONTEXT_LENGTH
                if "context" in body_preview.lower() or "token" in body_preview.lower()
                else ProviderErrorKind.UNSUPPORTED_MODEL
                if "model" in body_preview.lower()
                else ProviderErrorKind.INVALID_CONFIG
            )
            raise ProviderError(
                kind,
                f"AI provider rejected request (HTTP 400): {body_preview}",
                retryable=False,
                status_code=status,
            )
        if status >= 500:
            raise ProviderError(
                ProviderErrorKind.UNAVAILABLE,
                f"AI provider server error (HTTP {status}).",
                retryable=True,
                status_code=status,
            )
        if status != 200:
            raise ProviderError(
                ProviderErrorKind.UNAVAILABLE,
                f"Unexpected AI provider HTTP status {status}.",
                retryable=False,
                status_code=status,
            )

        try:
            data = response.json()
            content = data["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise ValueError("Missing text content in provider choice.")
        except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ProviderError(
                ProviderErrorKind.MALFORMED_RESPONSE,
                "Provider response did not match expected chat completion format.",
                retryable=False,
            ) from exc

        usage_raw = data.get("usage")
        usage: dict[str, int] | None = None
        if isinstance(usage_raw, dict):
            usage = {
                k: int(v)
                for k, v in usage_raw.items()
                if k in {"prompt_tokens", "completion_tokens", "total_tokens"} and type(v) is int and v >= 0
            }
        # Unknown/partial usage, timeouts, and other failed requests retain their
        # entire reservation. Each retry and repair reserves independently.
        if budget_guard is not None and usage is not None and all(
            type(usage.get(k)) is int and usage[k] >= 0
            for k in ("prompt_tokens", "completion_tokens")
        ):
            if reservation_id and hasattr(budget_guard, "reconcile_reservation"):
                budget_guard.reconcile_reservation(
                    reservation_id=reservation_id,
                    prompt_tokens=usage["prompt_tokens"],
                    completion_tokens=usage["completion_tokens"],
                    billing_outcome="confirmed",
                )
            else:
                budget_guard.reconcile_usage(
                    reserved_usd=reserved,
                    prompt_tokens=usage["prompt_tokens"],
                    completion_tokens=usage["completion_tokens"],
                )
        elif budget_guard is not None and reservation_id and hasattr(budget_guard, "reconcile_reservation"):
            budget_guard.reconcile_reservation(reservation_id=reservation_id, billing_outcome="unknown")
        return content, usage

    async def generate_json(
        self,
        messages: list[dict[str, str]],
        task_name: str,
        max_output_tokens: int | None = None,
    ) -> ProviderResult:
        return await self._generate_json(messages, task_name, max_output_tokens)

    async def generate_json_budgeted(
        self,
        messages: list[dict[str, str]],
        task_name: str,
        budget_guard: AIBudgetGuard,
        user_scope: str,
        max_output_tokens: int | None = None,
    ) -> ProviderResult:
        """Pipeline entry point: account each transport attempt before sending it."""
        return await self._generate_json(messages, task_name, max_output_tokens, budget_guard, user_scope)

    async def _generate_json(
        self, messages: list[dict[str, str]], task_name: str,
        max_output_tokens: int | None = None,
        budget_guard: AIBudgetGuard | None = None, user_scope: str | None = None,
    ) -> ProviderResult:
        if not self.is_available():
            raise ProviderError(
                ProviderErrorKind.UNAVAILABLE,
                f"AI provider '{self.provider_name}' is not configured with credentials.",
                retryable=False,
            )

        max_tokens = min(
            max_output_tokens or self._settings.ai_max_output_tokens,
            self._settings.ai_max_output_tokens,
        )

        own_client = self._client is None
        client = self._client or httpx.AsyncClient(follow_redirects=False)
        retries_used = 0
        last_error: ProviderError | None = None

        try:
            content = ""
            usage: dict[str, int] | None = None
            for attempt in range(self._settings.ai_max_retries + 1):
                try:
                    content, usage = await self._post_once(client, messages, max_tokens, budget_guard, user_scope)
                    last_error = None
                    break
                except ProviderError as exc:
                    last_error = exc
                    if not exc.retryable or attempt >= self._settings.ai_max_retries:
                        raise
                    retries_used += 1
                    await asyncio.sleep(min(1.5, 0.25 * (2**attempt)))

            if last_error is not None:
                raise last_error

            try:
                parsed = extract_json_object(content)
            except (ValueError, json.JSONDecodeError) as first_err:
                # Single bounded repair attempt
                repair_msgs = build_repair_messages(content, str(first_err))
                repaired_content, repair_usage = await self._post_once(
                    client, repair_msgs, max_tokens, budget_guard, user_scope)
                if repair_usage is not None and usage is not None:
                    for k, v in repair_usage.items():
                        usage[k] = usage.get(k, 0) + v
                else:
                    usage = None
                try:
                    parsed = extract_json_object(repaired_content)
                    content = repaired_content
                except (ValueError, json.JSONDecodeError) as second_err:
                    raise ProviderError(
                        ProviderErrorKind.MALFORMED_RESPONSE,
                        f"AI provider returned malformed JSON for '{task_name}' even after 1 repair attempt.",
                        retryable=False,
                    ) from second_err

            return ProviderResult(
                provider=self.provider_name,
                model=self.model_name,
                parsed_json=parsed,
                raw_text=content,
                token_usage=usage,
                retries_used=retries_used,
                is_mock=False,
            )
        finally:
            if own_client:
                await client.aclose()
