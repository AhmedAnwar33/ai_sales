# ADR-002: Defer PydanticAI in Core v1 While Keeping the Node Port Open

- **Status:** Accepted
- **Date:** 2026-12-29

## Context
Combining `LangGraph` (macro orchestration + durable HITL checkpoints) with `PydanticAI` (micro agent node engine) is viable, but introduces a second agent framework and a second tracing path (`Logfire` vs `Langfuse`) in Phase 0–4.

## Decision
Use **`LangGraph` (hosted on `Aegra` Apache-2.0) + `LiteLLM` + `Pydantic v2`** structured outputs with bounded validation retries in Core v1. Isolate all model and agent interactions behind `LLMGatewayPort` and `AgentRuntimePort` in `framework/kernel/ports.py`.

## Consequences
- Single unified observability pipeline (`OpenTelemetry -> Langfuse`).
- Fewer framework upgrades and simpler onboarding for new modules.
- **Reversible:** Any module can opt into `PydanticAI` inside an individual LangGraph node later without modifying `framework/kernel` or database schemas.
