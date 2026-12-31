"""Public error responses for model selection at submission."""

from fastapi import HTTPException, status

from ledgerbench.model_adapters import (
    ModelAdapterError,
    ModelErrorCode,
    UnsupportedModelProviderError,
)


def model_submission_error(error: ModelAdapterError) -> HTTPException:
    if isinstance(error, UnsupportedModelProviderError):
        return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Unsupported model provider.")
    if error.code in (ModelErrorCode.INVALID_REQUEST, ModelErrorCode.UNSUPPORTED_CAPABILITY):
        return HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Invalid model or unsupported model settings."
        )
    if error.code is ModelErrorCode.AUTHENTICATION:
        return HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Model provider credentials are missing or invalid.",
        )
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The model adapter is unavailable.")
