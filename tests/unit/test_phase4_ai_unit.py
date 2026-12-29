from __future__ import annotations

import math
from typing import Any
from uuid import uuid4

import pytest
from pydantic import BaseModel, Field

from framework.ai.llm_gateway import LiteLLMGateway
from framework.ai.rag import compute_deterministic_embedding
from framework.kernel.errors import AppError
from framework.runtime.config import Settings


class LeadScoreOutput(BaseModel):
    company: str = Field(min_length=2)
    score: int = Field(ge=0, le=100)
    tier: str


@pytest.mark.unit
async def test_litellm_gateway_structured_output_retry_and_accounting() -> None:
    calls: list[list[dict[str, str]]] = []

    async def fake_completion(_model: str, messages: list[dict[str, str]]) -> tuple[str, dict[str, Any]]:
        calls.append(list(messages))
        if len(calls) == 1:
            # First attempt returns invalid score > 100
            return '{"company": "Oracon", "score": 999, "tier": "A"}', {
                "total_tokens": 50,
                "estimated_cost_usd": 0.0001,
            }
        # Second attempt returns fenced valid JSON
        return '```json\n{"company": "Oracon", "score": 88, "tier": "A"}\n```', {
            "total_tokens": 70,
            "estimated_cost_usd": 0.0002,
        }

    gw = LiteLLMGateway(
        cfg=Settings(app_env="test", _env_file=None),
        completion_fn=fake_completion,
    )
    parsed, meta = await gw.complete_structured(
        messages=[{"role": "user", "content": "Score Oracon"}],
        output_schema=LeadScoreOutput,
        org_id=uuid4(),
        model_alias="fast",
        max_retries=2,
    )
    assert parsed.company == "Oracon"
    assert parsed.score == 88
    assert meta["attempts"] == 2
    assert meta["total_tokens"] == 120
    assert meta["estimated_cost_usd"] == 0.0003


@pytest.mark.unit
async def test_litellm_gateway_raises_502_after_max_retries() -> None:
    async def always_bad(_model: str, _messages: list[dict[str, str]]) -> tuple[str, dict[str, Any]]:
        return "not json at all", {"total_tokens": 10, "estimated_cost_usd": 0.0}

    gw = LiteLLMGateway(cfg=Settings(app_env="test", _env_file=None), completion_fn=always_bad)
    with pytest.raises(AppError) as exc:
        await gw.complete_structured(
            messages=[{"role": "user", "content": "Score"}],
            output_schema=LeadScoreOutput,
            org_id=uuid4(),
            max_retries=1,
        )
    assert exc.value.code == "ai.structured_output_failed"
    assert exc.value.status_code == 502


@pytest.mark.unit
def test_deterministic_embedding_supports_arabic_and_english_similarity() -> None:
    v_ar_1 = compute_deterministic_embedding("شركات المقاولات والبناء في القاهرة")
    v_ar_2 = compute_deterministic_embedding("شركات المقاولات في القاهرة")
    v_other = compute_deterministic_embedding("quantum astrophysics telescope spectra")

    assert len(v_ar_1) == 128
    assert math.isclose(math.sqrt(sum(x * x for x in v_ar_1)), 1.0, rel_tol=1e-5)

    sim_close = sum(a * b for a, b in zip(v_ar_1, v_ar_2, strict=True))
    sim_far = sum(a * b for a, b in zip(v_ar_1, v_other, strict=True))
    assert sim_close > sim_far
