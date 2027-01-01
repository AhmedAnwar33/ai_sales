from __future__ import annotations

import json
import os
import re
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar
from uuid import UUID

import structlog
from pydantic import BaseModel, ValidationError

from framework.kernel.errors import AppError
from framework.runtime.config import Settings, get_settings

logger = structlog.get_logger(__name__)

TModel = TypeVar("TModel", bound=BaseModel)

CompletionCallable = Callable[[str, list[dict[str, str]]], Awaitable[tuple[str, dict[str, Any]]]]

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def _strip_json_fences(raw_text: str) -> str:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = _CODE_FENCE_RE.sub("", cleaned).strip()
    return cleaned


class LiteLLMGateway:
    """
    Model-agnostic LLM gateway backed by LiteLLM with strict Pydantic v2 structured output
    validation, automatic validation-error retry, and token/cost accounting.
    """

    def __init__(
        self,
        *,
        cfg: Settings | None = None,
        alias_map: dict[str, str] | None = None,
        completion_fn: CompletionCallable | None = None,
    ) -> None:
        self._cfg = cfg or get_settings()
        default_model = self._cfg.litellm_default_model
        self._aliases: dict[str, str] = {
            "fast": default_model,
            "balanced": default_model,
            "reasoning": default_model,
            **(alias_map or {}),
        }
        self._completion_fn = completion_fn

    @property
    def is_langfuse_enabled(self) -> bool:
        return bool(
            self._cfg.langfuse_host.strip()
            and self._cfg.langfuse_public_key.strip()
            and self._cfg.langfuse_secret_key.strip()
        )

    def _configure_langfuse_callbacks(self, litellm_mod: Any) -> None:
        if not self.is_langfuse_enabled:
            return
        os.environ.setdefault("LANGFUSE_HOST", self._cfg.langfuse_host.strip())
        os.environ.setdefault("LANGFUSE_PUBLIC_KEY", self._cfg.langfuse_public_key.strip())
        os.environ.setdefault("LANGFUSE_SECRET_KEY", self._cfg.langfuse_secret_key.strip())
        for attr in ("success_callback", "failure_callback"):
            existing = list(getattr(litellm_mod, attr, []) or [])
            if "langfuse" not in existing:
                existing.append("langfuse")
                setattr(litellm_mod, attr, existing)

    def resolve_model(self, model_alias: str) -> str:
        return self._aliases.get(model_alias, model_alias)

    def _effective_api_key(self, model: str, api_key: str = "") -> str:
        explicit = (api_key or "").strip()
        if explicit and "change_me" not in explicit.lower():
            return explicit
        if model.startswith("gemini/"):
            for cand in (
                self._cfg.gemini_api_key,
                os.environ.get("GEMINI_API_KEY", ""),
                os.environ.get("GOOGLE_API_KEY", ""),
            ):
                val = (cand or "").strip()
                if val and "change_me" not in val.lower():
                    return val
            return ""
        if model.startswith("openai/") or model.startswith("gpt-"):
            return (os.environ.get("OPENAI_API_KEY", "") or "").strip()
        if model.startswith("anthropic/") or model.startswith("claude-"):
            return (os.environ.get("ANTHROPIC_API_KEY", "") or "").strip()
        return explicit or (self._cfg.gemini_api_key or "").strip()

    def has_api_key(self, model_alias: str = "fast", *, api_key: str = "") -> bool:
        """Return True when a custom completion_fn or a real provider API key is available."""
        if self._completion_fn is not None:
            return True
        model = self.resolve_model(model_alias)
        return bool(self._effective_api_key(model, api_key=api_key))

    async def _call_provider(
        self,
        model: str,
        messages: list[dict[str, str]],
        *,
        api_key: str = "",
    ) -> tuple[str, dict[str, Any]]:
        if self._completion_fn is not None:
            return await self._completion_fn(model, messages)

        import litellm

        self._configure_langfuse_callbacks(litellm)
        kwargs: dict[str, Any] = {"model": model, "messages": messages, "temperature": 0.1}
        resolved_key = self._effective_api_key(model, api_key=api_key)
        if resolved_key:
            kwargs["api_key"] = resolved_key

        resp = await litellm.acompletion(**kwargs)
        content = str(resp.choices[0].message.content or "")
        usage = getattr(resp, "usage", None)
        prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        total_tokens = int(getattr(usage, "total_tokens", prompt_tokens + completion_tokens) or 0)
        try:
            cost = float(litellm.completion_cost(completion_response=resp) or 0.0)
        except Exception as exc:  # noqa: BLE001
            logger.debug("litellm_cost_estimation_unavailable", model=model, error=str(exc))
            cost = 0.0
        return content, {
            "model": model,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "estimated_cost_usd": cost,
        }

    async def complete_structured(
        self,
        messages: list[dict[str, str]],
        output_schema: type[TModel],
        *,
        org_id: UUID,
        model_alias: str = "fast",
        max_retries: int = 2,
        api_key: str = "",
    ) -> tuple[TModel, dict[str, Any]]:
        model = self.resolve_model(model_alias)
        schema_json = json.dumps(output_schema.model_json_schema(), ensure_ascii=False)
        working_messages = [
            {
                "role": "system",
                "content": (
                    "Respond ONLY with valid JSON matching this JSON Schema (no extra prose):\n"
                    f"{schema_json}"
                ),
            },
            *messages,
        ]

        total_tokens = 0
        total_cost = 0.0
        last_error = ""

        for attempt in range(max_retries + 1):
            raw_text, meta = await self._call_provider(model, working_messages, api_key=api_key)
            total_tokens += int(meta.get("total_tokens", 0))
            total_cost += float(meta.get("estimated_cost_usd", 0.0))

            cleaned = _strip_json_fences(raw_text)
            try:
                parsed = output_schema.model_validate_json(cleaned)
                return parsed, {
                    "org_id": str(org_id),
                    "model": model,
                    "attempts": attempt + 1,
                    "total_tokens": total_tokens,
                    "estimated_cost_usd": round(total_cost, 6),
                    "langfuse_enabled": self.is_langfuse_enabled,
                }
            except ValidationError as exc:
                last_error = exc.json()
                working_messages.append({"role": "assistant", "content": raw_text})
                working_messages.append(
                    {
                        "role": "user",
                        "content": f"Your JSON failed schema validation: {last_error}. Return corrected JSON only.",
                    }
                )

        raise AppError(
            "ai.structured_output_failed",
            status_code=502,
            params={"model": model, "error": last_error[:300]},
        )
