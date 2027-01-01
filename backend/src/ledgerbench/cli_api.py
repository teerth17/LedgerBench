"""Bounded HTTP requests to the local benchmark API."""

from collections.abc import Iterator
from contextlib import contextmanager

import httpx
from pydantic import BaseModel, ValidationError

DEFAULT_API_URL = "http://127.0.0.1:8000/api/v1"
_UNCONFIRMED = (
    "Submission could not be confirmed. The server may have queued the run. "
    "Check the server before submitting again."
)
_REJECTIONS = {
    "Background execution is not configured.": "Configure the scenario root and restart the API.",
    "Run options are unavailable.": "Configure the scenario root and restart the API.",
    "The background run queue is full.": "Wait for active runs to finish before starting another.",
    "Unsupported model provider.": "Select a provider registered on the API.",
    "Invalid model or unsupported model settings.": "Check the model ID and generation settings.",
    "Model provider credentials are missing or invalid.": "Configure credentials on the API server.",
    "The model adapter is unavailable.": "Check the model adapter on the API server.",
    "Unknown scenario or mismatched model.": "Check the exact scenario revision and model.",
}


class ApiError(RuntimeError):
    """A safe diagnostic for an unsuccessful API operation."""


class InvalidApiUrl(ValueError):
    """The CLI API address is invalid."""


@contextmanager
def open_api(raw_url: str) -> Iterator[httpx.Client]:
    try:
        url = httpx.URL(raw_url)
        if (
            url.scheme not in {"http", "https"}
            or not url.host
            or url.userinfo
            or url.query
            or url.fragment
        ):
            raise InvalidApiUrl
    except (httpx.InvalidURL, InvalidApiUrl):
        raise InvalidApiUrl(
            "Use an HTTP(S) LedgerBench API base URL, such as http://127.0.0.1:8000/api/v1."
        ) from None
    with httpx.Client(
        base_url=url,
        timeout=httpx.Timeout(10.0, connect=3.0),
        follow_redirects=False,
        trust_env=False,
    ) as client:
        yield client


def request[T: BaseModel](
    client: httpx.Client,
    path: str,
    schema: type[T],
    *,
    submission: BaseModel | None = None,
) -> T:
    try:
        if submission is None:
            response = client.get(path)
        else:
            response = client.post(path, json=submission.model_dump(mode="json"))
    except (httpx.ConnectError, httpx.ConnectTimeout):
        raise ApiError(
            "Could not connect to the LedgerBench API. Check its address and startup."
        ) from None
    except httpx.RequestError:
        message = _UNCONFIRMED if submission is not None else "The LedgerBench API request failed."
        raise ApiError(message) from None

    if response.status_code == (202 if submission is not None else 200):
        try:
            return schema.model_validate_json(response.content)
        except ValidationError:
            message = (
                _UNCONFIRMED
                if submission is not None
                else "The LedgerBench API response was invalid."
            )
            raise ApiError(message) from None

    try:
        data = response.json()
    except ValueError:
        data = None
    detail = data.get("detail") if isinstance(data, dict) else None
    if response.status_code in {422, 503} and isinstance(detail, str) and detail in _REJECTIONS:
        raise ApiError(_REJECTIONS[detail])
    if response.status_code == 404:
        raise ApiError("The API resource was not found. Check the ID and API base URL.")
    if response.status_code == 409 and detail == "Recorded results did not pass export validation.":
        raise ApiError("Recorded results did not pass export validation.")
    if response.status_code == 422:
        raise ApiError(
            "The API rejected the configuration. Check the scenario, model, and settings."
        )
    if submission is not None and (response.status_code >= 500 or response.is_success):
        raise ApiError(_UNCONFIRMED)
    raise ApiError(f"The LedgerBench API returned HTTP {response.status_code}. Check the server.")
