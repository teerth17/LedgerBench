# Model adapter interface

`ModelAdapter` is a provider-independent protocol with `identity`, `capabilities`, and async `generate(request: ModelRequest) -> ModelResponse`. The identity names the adapter, its version, and its configured model. The response carries its own ID and resolved model identifier. The caller owns tool execution, run state, and transactions.

## Provider selection

`ModelProviderRegistry` is configured by the server. Both trial and suite submissions select an exact provider key and model ID. The registry passes that model to the selected factory and verifies the returned adapter identity. A new adapter instance serves each trial. Trial initialization verifies the pinned provider, model, and adapter version again before seeding the scenario. There is no provider or model fallback.

The default registry contains OpenRouter and the offline `fake` provider. OpenRouter binds the exact supplied model and reads credentials from the server environment. The built-in `fake/scripted` model returns one stop response without business actions so local operators can exercise submission, persistence, and evaluation offline. Custom registries can supply other scripted adapter factories through `create_app(provider_registry=...)`. A factory receives the requested model and must return the same model under its registered provider identity.

Unknown providers, invalid model IDs, and unsupported generation settings return HTTP 422 before a trial or suite is persisted. Missing or invalid local credentials return HTTP 503 with a safe message. Provider errors during inference retain the existing trace code and execution failure semantics, with no score for a failed trial. If setup fails after dispatch, the worker records an initialization failure. Provider credentials and raw diagnostics stay out of trial metadata, API status, and traces.

## Requests and messages

`ModelRequest` takes an ordered message history, the exact model-facing shape returned by `ToolRegistry.export_model_tools()`, and a `GenerationConfig`. Contracts forbid extra fields and snapshot supplied JSON values when validated.

| Role | Fields |
| --- | --- |
| System | Trusted instruction text supplied by the caller |
| User | Instruction text and optional structured communications labeled `untrusted` |
| Assistant | Text, an ordered batch of tool calls, or both |
| Tool | A public gateway success or failure with its original call ID |

Create a user message with `UserMessage.from_task(definition.to_agent_task())`. The projection contains the task and visible communications. Keep those communications in the user message data field so the original content and trust label are preserved. Pass only `ToolExecution.response` when constructing a tool message. Internal task evidence is for the evaluator. The request has no field for private evaluation criteria, credentials, run context, or sessions. The caller is responsible for the content it puts in text fields.

Call IDs are unique within a response and across the supplied history. Every call in a historical assistant batch must have one result before the next message or inference turn. Results can arrive in any order within the batch. The adapter checks that newly generated IDs do not collide with the supplied history.

Use `response.to_assistant_message()` for a generated turn with text or calls. It retains the response ID so an adapter can recover continuation state from the original turn. Synthetic assistant messages can omit it. See the [OpenRouter provider specification](OPENROUTER_PROVIDER_SPECIFICATION.md).

## Generation and capabilities

| Setting | Contract |
| --- | --- |
| Temperature | Optional number from 0 through 2 |
| Max output tokens | Optional integer from 1 through 131,072 |
| Timeout | Positive seconds up to 600, default 30 |
| Seed | Optional integer from 0 through 2,147,483,647 |
| Allow multiple tool calls | Optional boolean controlling the returned batch |

Every adapter honors the timeout and advertises whether it accepts tools, multiple calls, temperature, output token limits, and seeds. Use `require_supported_request` before starting generation and `require_compatible_response` before returning a normalized response. Explicit settings require advertised support, including zero and false. Multiple-call capability also covers batch history. A seed is a generation setting with provider-dependent behavior. Contracts bound history to 512 messages, tools to 128 definitions, communications to 1,000 per user message, and calls to 64 per batch. Text and raw argument payloads accept up to 1,048,576 characters.

## Responses and usage

`ModelResponse` includes optional text, ordered calls, and a finish reason of `stop`, `tool_calls`, `length`, `content_filter`, or `unknown`. A stop signal is independent of task completion. Use `StructuredToolCall.to_gateway_call()` to obtain a standard `ToolCall`. Unknown names and JSON argument objects that fail a tool's schema are preserved for gateway validation. Represent arguments that cannot be parsed as an object with `MalformedToolCall`, keeping the original argument text. It has no gateway conversion. A caller continuing the conversation can correlate a sanitized argument-error result with its call ID.

Usage can be absent. Each of input, output, total, cached, and reasoning token counts can independently be null or a nonnegative integer. Provider counts can overlap or use different accounting conventions. The contract preserves supplied counts and computes no totals or costs.

## Errors and offline tests

`ModelAdapterError` exposes a code, a fixed safe message, and a retryability flag. Codes cover authentication, rate limit, timeout, connection, invalid request, unsupported capability, provider unavailable, malformed response, and unknown failure. Retryability is advisory and adapters preserve cancellation. Normalize provider failures without exposing raw error content or credentials.

`FakeModelAdapter` snapshots an ordered script of responses or errors. Accepted calls are captured as defensive request snapshots. Each call consumes one scripted step, and exhaustion raises `FakeAdapterExhaustedError`. Unsupported and canceled requests leave the script untouched. Fake instances have independent cursors and record only the usage supplied by the test. The fake simulates inference and leaves scripted baseline strategies available for benchmark execution.

From `backend/`, run the offline adapter tests with `uv run --locked pytest tests/unit/test_model_adapters.py`. Full regression instructions use the disposable PostgreSQL database described in the [README](../README.md).
