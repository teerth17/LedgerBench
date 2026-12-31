# OpenRouter provider

`OpenRouterModelAdapter` implements the [async model adapter interface](MODEL_ADAPTER_SPECIFICATION.md). It sends non-streaming Chat Completions requests to `https://openrouter.ai/api/v1/chat/completions` with the official OpenAI-compatible Python SDK. The adapter accepts text and function tools. The caller owns execution of any returned tool requests.

## Configuration and client ownership

Select the adapter by constructing `OpenRouterModelAdapter()` or providing typed `OpenRouterSettings`. The benchmark API uses `OpenRouterModelAdapter.for_model(model)` to bind the explicitly submitted model. Settings load from the repository root `.env` or process environment, with process values taking precedence. The offline fake and other application workflows do not load these settings.

| Variable | Required when selected | Purpose |
| --- | --- | --- |
| `OPENROUTER_API_KEY` | Yes | OpenRouter bearer credential |
| `OPENROUTER_MODEL` | For default adapter construction | One concrete `author/model` ID, optionally ending in `:free`. Run and suite API requests supply this ID explicitly. |
| `OPENROUTER_TIMEOUT_SECONDS` | No | Total request ceiling in seconds, default 30 |
| `OPENROUTER_MAX_OUTPUT_TOKENS` | No | Default response token limit, 512 |

The effective timeout is the lower of the configured ceiling and the request timeout. An explicit request token limit overrides the default. Request configuration also supports temperature, seed, and multiple tool calls. Optional settings are sent only when supplied. The adapter advertises wire support and can be given a narrower capability profile for a known model. Native OpenAI credentials and headers are unnecessary. Use `async with` or await `aclose()` to close the owned SDK client and its transport. A supplied mock transport is owned and closed by the adapter. SDK retries and HTTP redirects are disabled. Avoid SDK and HTTP wire debug logging when handling credentials.

## Model selection and routing

For free inference, choose a currently available concrete `:free` model. Check its OpenRouter catalog entry for function-tool support, current pricing, and any needed parameters. The free-model catalog and its capacity change. The adapter sends one model ID, rejects routing aliases such as `openrouter/free` and `openrouter/auto`, disables provider fallback, and sends zero prompt, completion, and per-request price limits for free variants. It rejects a response reporting a different model ID. A paid model must be explicitly selected by its concrete ID.

OpenRouter still chooses the initial endpoint for that model. Account settings, regional availability, rate limits, and model availability affect routing. `require_parameters: true` restricts routing to endpoints advertising the supplied parameters, including tools when provided. The endpoint can be unavailable even if the model appears in the catalog. The advertised capabilities do not guarantee that a particular model will follow instructions or emit a call. See [free variants](https://www.openrouter.ai/docs/guides/routing/model-variants/free), [provider selection](https://openrouter.ai/docs/guides/routing/provider-selection), and the [models catalog reference](https://openrouter.ai/docs/api_reference/models).

## Requests, responses, and continuation

The adapter sends role-ordered messages and the registry's function schemas. It preserves tool result correlation. Visible communications are serialized as a separate, labeled user content part. The original sender text and body remain data. The request projection has no evaluator expectations, database session, or run context. Authentication is sent in the HTTP authorization header.

Response text, ordered calls, finish reason, model, and response ID are normalized to `ModelResponse`. Unknown tool names and schema-invalid argument objects reach the gateway unchanged when the caller converts them. Invalid JSON, duplicate argument keys, and non-object arguments are returned as `MalformedToolCall`, which cannot be converted to a gateway call. Invalid response envelopes raise `malformed_response`. Usage reflects only reported token fields, including optional cached and reasoning counts.

For multi-turn tool calls, keep the same adapter for that conversation and append `response.to_assistant_message()` and the public tool results. The adapter keeps a bounded in-memory snapshot of up to 512 generated turns and replays original argument strings and any structured continuation blocks. Those blocks remain outside the public adapter models. A modified or expired turn with a response ID is rejected. Closing the adapter clears this state. See the [OpenRouter continuation guidance](https://openrouter.ai/docs/guides/best-practices/reasoning-tokens).

## Errors and verification

The adapter maps HTTP, transport, and embedded provider errors to the shared taxonomy. Credit or quota exhaustion is a rate limit with a non-retryable hint, except temporary in-flight budget exhaustion. An advertised parameter with no supporting endpoint can produce an unsupported-capability error. Provider messages and diagnostics are discarded. Retryability is advisory and cancellation propagates. See the [OpenRouter error reference](https://openrouter.ai/docs/api_reference/errors-and-debugging).

From `backend/`, run the mocked tests without credentials:

```powershell
uv run --locked pytest tests/unit/test_openrouter.py tests/unit/test_model_adapters.py
```

The optional smoke test makes one bounded inference request and checks a synthetic `echo_label` tool request. It is skipped by default, including in CI. Run it only after approving live inference, supplying your OpenRouter key, and replacing the example model with a current tool-capable free variant:

```powershell
$env:OPENROUTER_MODEL = 'author/model:free'
$env:LEDGERBENCH_RUN_OPENROUTER_LIVE = '1'
try { uv run --locked pytest tests/unit/test_openrouter_live.py }
finally { Remove-Item Env:LEDGERBENCH_RUN_OPENROUTER_LIVE }
```

The smoke test validates the call envelope without executing a tool. Free capacity or model behavior can prevent a valid call even when the endpoint supports tools.
