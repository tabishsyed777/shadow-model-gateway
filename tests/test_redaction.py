from __future__ import annotations

import pytest

from shadowgw.redaction import RedactionError, Redactor
from shadowgw.settings import CustomPattern, RedactionSettings


def redactor(*patterns: CustomPattern, max_depth: int = 64) -> Redactor:
    return Redactor.from_settings(
        RedactionSettings(custom_patterns=tuple(patterns), max_depth=max_depth)
    )


@pytest.mark.parametrize(
    "secret, placeholder",
    [
        ("person@example.com", "[REDACTED:EMAIL]"),
        ("+1 (415) 555-2671", "[REDACTED:PHONE]"),
        ("123-45-6789", "[REDACTED:GOV_ID]"),
        ("4111 1111 1111 1111", "[REDACTED:CARD]"),
        ("sk-live-abc123DEF456", "[REDACTED:API_KEY]"),
        ("AKIAIOSFODNN7EXAMPLE", "[REDACTED:API_KEY]"),
        ("Bearer abcdefghijklmnop", "[REDACTED:API_KEY]"),
        (
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
            "[REDACTED:JWT]",
        ),
        ("AB123456C", "[REDACTED:GOV_ID]"),
        ("A12345678", "[REDACTED:GOV_ID]"),
    ],
)
def test_default_patterns(secret: str, placeholder: str) -> None:
    out = redactor().redact_text(f"before {secret} after")
    assert secret not in out
    assert placeholder in out
    assert out.startswith("before ") and out.endswith(" after")


def test_private_key_block() -> None:
    text = "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----"
    out = redactor().redact_text(text)
    assert "MIIEow" not in out
    assert "[REDACTED:PRIVATE_KEY]" in out


def test_key_value_and_custom_patterns() -> None:
    red = redactor(
        CustomPattern("acme_key", r"ACME-[A-Z0-9]{10}"),
        CustomPattern("ticket", r"TICKET-\d{6}", "i"),
    )
    out = red.redact_text(
        'password="hunter2hunter2" token: abcdef123456 ACME-ABCDEFGHIJ ticket-123456'
    )
    assert "hunter2hunter2" not in out
    assert "abcdef123456" not in out
    assert "ACME-ABCDEFGHIJ" not in out
    assert "ticket-123456" not in out
    assert "[REDACTED:CUSTOM_ACME_KEY]" in out
    assert "[REDACTED:CUSTOM_TICKET]" in out


def test_nested_json_and_tool_arguments() -> None:
    payload = {
        "messages": [
            {
                "role": "tool",
                "content": {
                    "contact": {"email": "a@example.com", "phone": "+44 20 7946 0958"},
                    "payment": {"card": "4111 1111 1111 1111", "ssn": "123-45-6789"},
                    "headers": {"authorization": "Bearer supersecrettoken"},
                    "items": [{"key": "sk-live-abc123DEF456"}],
                },
            }
        ],
        "tools": [
            {
                "function": {
                    "name": "lookup",
                    "parameters": {"example": "ACME-ABCDEFGHIJ"},
                }
            }
        ],
    }
    red = redactor(CustomPattern("acme_key", r"ACME-[A-Z0-9]{10}"))
    out = red.redact_value(payload)
    dumped = str(out)
    for secret in (
        "a@example.com",
        "+44 20 7946 0958",
        "4111 1111 1111 1111",
        "123-45-6789",
        "supersecrettoken",
        "sk-live-abc123DEF456",
        "ACME-ABCDEFGHIJ",
    ):
        assert secret not in dumped
    # Structure is preserved.
    assert out["messages"][0]["content"]["contact"]["email"] == "[REDACTED:EMAIL]"
    assert isinstance(out["messages"][0]["content"]["items"], list)


def test_non_pii_is_unchanged() -> None:
    red = redactor()
    for text in (
        "Version 1.2.3 released on 2026-12-22",
        "Order 12345 has 3 items",
        "The quick brown fox jumps over the lazy dog.",
        "4111 1111 1111 1112",  # fails Luhn
    ):
        assert red.redact_text(text) == text


def test_idempotent() -> None:
    red = redactor()
    once = red.redact_text("mail a@example.com card 4111 1111 1111 1111")
    assert red.redact_text(once) == once


def test_fail_closed_on_invalid_custom_pattern() -> None:
    with pytest.raises(RedactionError):
        redactor(CustomPattern("bad", "("))


def test_fail_closed_on_unsupported_type_and_depth() -> None:
    red = redactor()
    with pytest.raises(RedactionError):
        red.redact_value({"bad": {1, 2, 3}})
    with pytest.raises(RedactionError):
        redactor(max_depth=1).redact_value({"a": {"b": {"c": "deep"}}})
