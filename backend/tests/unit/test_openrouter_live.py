"""Opt-in live inference only, using one explicitly selected free model."""

import asyncio
import os

import pytest

from ledgerbench.model_adapters import (
    GenerationConfig,
    ModelRequest,
    ModelTool,
    OpenRouterModelAdapter,
    OpenRouterSettings,
    StructuredToolCall,
    UserMessage,
)


def test_openrouter_free_tool_call_smoke():
    if os.environ.get("LEDGERBENCH_RUN_OPENROUTER_LIVE") != "1":
        pytest.skip("Live OpenRouter inference requires explicit opt-in")
    model = os.environ.get("OPENROUTER_MODEL", "")
    if not model.endswith(":free"):
        pytest.fail("Live verification requires a concrete OPENROUTER_MODEL ending in :free")

    async def exercise():
        settings = OpenRouterSettings(model=model)
        async with OpenRouterModelAdapter(settings) as adapter:
            response = await adapter.generate(
                ModelRequest(
                    messages=(
                        UserMessage(
                            content="Call echo_label with label 'ledgerbench-smoke' now. Do not reply in prose."
                        ),
                    ),
                    tools=(
                        ModelTool(
                            name="echo_label",
                            description="Return a synthetic test label.",
                            input_schema={
                                "type": "object",
                                "properties": {"label": {"type": "string"}},
                                "required": ["label"],
                                "additionalProperties": False,
                            },
                        ),
                    ),
                    config=GenerationConfig(max_output_tokens=128, timeout_seconds=20.0),
                )
            )
            assert response.resolved_model == model
            assert len(response.tool_calls) == 1
            call = response.tool_calls[0]
            assert isinstance(call, StructuredToolCall)
            assert call.name == "echo_label"
            assert call.to_gateway_call().arguments == {"label": "ledgerbench-smoke"}

    asyncio.run(exercise())
