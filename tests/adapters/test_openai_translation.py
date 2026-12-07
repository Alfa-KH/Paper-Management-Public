from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from openai import (
    APIConnectionError,
    APITimeoutError,
    AuthenticationError,
    RateLimitError,
)

from src.adapters.openai_translation import (
    OpenAITranslator,
    TranslationFailure,
    TranslationOutput,
)


def test_responses_schema_and_no_stored_response():
    parsed = TranslationOutput(units=[], glossary=[])
    response = SimpleNamespace(
        status="completed",
        output_parsed=parsed,
        usage=SimpleNamespace(input_tokens=20, output_tokens=10),
    )
    parse = Mock(return_value=response)
    client = SimpleNamespace(responses=SimpleNamespace(parse=parse))
    translator = OpenAITranslator("gpt-6.2-sol", client=client)
    result, usage = translator.translate([], [], "context")
    assert result == {"units": [], "glossary": []}
    assert usage["input_tokens"] == 20
    assert parse.call_args.kwargs["store"] is False
    assert parse.call_args.kwargs["text_format"] is TranslationOutput
    assert "context_only" in parse.call_args.kwargs["input"]


def test_network_retries_are_bounded_and_errors_redacted():
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    parse = Mock(
        side_effect=APIConnectionError(message="secret-api-key", request=request)
    )
    sleep = Mock()
    translator = OpenAITranslator(
        "test",
        client=SimpleNamespace(responses=SimpleNamespace(parse=parse)),
        sleep=sleep,
    )
    with pytest.raises(TranslationFailure, match="^connection_failed$"):
        translator.translate([], [], "")
    assert parse.call_count == 4
    assert sleep.call_count == 3


@pytest.mark.parametrize(
    "exception,code",
    [
        (AuthenticationError, "authentication_failed"),
        (RateLimitError, "insufficient_quota"),
    ],
)
def test_auth_and_quota_failures_are_not_retried(exception, code):
    response = httpx.Response(
        401 if exception is AuthenticationError else 429,
        request=httpx.Request("POST", "https://api.openai.com/v1/responses"),
    )
    error = exception(
        "do-not-log-secret", response=response, body={"code": "insufficient_quota"}
    )
    parse = Mock(side_effect=error)
    translator = OpenAITranslator(
        "test",
        client=SimpleNamespace(responses=SimpleNamespace(parse=parse)),
        sleep=Mock(),
    )
    with pytest.raises(TranslationFailure, match=code):
        translator.translate([], [], "")
    assert parse.call_count == 1


def test_refusal_or_truncation_does_not_become_translation():
    response = SimpleNamespace(status="incomplete", output_parsed=None)
    translator = OpenAITranslator(
        "test",
        client=SimpleNamespace(
            responses=SimpleNamespace(parse=Mock(return_value=response))
        ),
    )
    with pytest.raises(TranslationFailure, match="incomplete_response"):
        translator.translate([], [], "")


def test_timeout_has_specific_safe_reason_and_retry_progress():
    parse = Mock(
        side_effect=APITimeoutError(
            request=httpx.Request("POST", "https://api.openai.com/v1/responses")
        )
    )
    progress = Mock()
    translator = OpenAITranslator(
        "test",
        client=SimpleNamespace(responses=SimpleNamespace(parse=parse)),
        sleep=Mock(),
        on_progress=progress,
    )
    with pytest.raises(TranslationFailure, match="request_timeout"):
        translator.translate([], [], "")
    assert progress.call_count == 3
