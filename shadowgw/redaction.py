"""Fail-closed PII and secret redaction.

Everything that leaves the production path for the candidate, or is written to
storage, passes through :class:`Redactor`.  Redaction walks nested JSON (dicts,
lists, tool arguments) and replaces matches with typed placeholders such as
``[REDACTED:EMAIL]``.  If any step raises, callers must not mirror the request.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .settings import CustomPattern, RedactionSettings


class RedactionError(Exception):
    """Raised when a payload cannot be safely redacted."""


_PLACEHOLDER = "[REDACTED:{name}]"


def _luhn(digits: str) -> bool:
    total = 0
    parity = len(digits) % 2
    for index, char in enumerate(digits):
        value = int(char)
        if index % 2 == parity:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


_EMAIL = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)
_JWT = re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\b")
_BEARER = re.compile(r"(?i)(\bBearer\s+)([A-Za-z0-9._~+/=\-]{8,})")
_KEY_VALUE = re.compile(
    r"(?i)\b(api[_-]?key|secret|token|password|passwd|authorization)\b"
    r"(\s*[:=]\s*)([\"']?)([^\s\"',}]{6,})"
)
_KEY_PREFIX = re.compile(
    r"\b(?:"
    r"(?:sk|rk|pk)[-_][A-Za-z0-9_\-]{6,}"
    r"|(?:ghp|gho|ghs|ghu|github_pat)_[A-Za-z0-9_]{6,}"
    r"|xox[baprs]-[A-Za-z0-9\-]{6,}"
    r"|(?:AKIA|ASIA)[A-Z0-9]{12,}"
    r")\b"
)
_CARD = re.compile(r"(?<!\d)(?:\d[ \-]?){12,18}\d(?!\d)")
_SSN = re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")
_EIN = re.compile(r"(?<!\d)\d{2}-\d{7}(?!\d)")
_UK_NINO = re.compile(r"\b[A-CEGHJ-PR-TW-Z]{2}\d{6}[A-D]\b")
_AADHAAR = re.compile(r"(?<!\d)(?<!\d\s)\d{4}\s\d{4}\s\d{4}(?!\s?\d)")
_PASSPORT = re.compile(r"\b[A-Z]\d{8}\b")
_PHONE = re.compile(
    r"(?<![\w.])(?:\+?\d{1,3}[\s.\-]?)?(?:\(?\d{2,4}\)?[\s.\-]?){1,4}\d{2,4}(?![\w.])"
)
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_IPV4 = re.compile(r"\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}")


def _replace(name: str) -> Callable[[re.Match[str]], str]:
    placeholder = _PLACEHOLDER.format(name=name)
    return lambda _match: placeholder


def _card(match: re.Match[str]) -> str:
    text = match.group(0)
    digits = re.sub(r"\D", "", text)
    if 13 <= len(digits) <= 19 and _luhn(digits):
        return _PLACEHOLDER.format(name="CARD")
    return text


def _phone(match: re.Match[str]) -> str:
    text = match.group(0)
    digits = re.sub(r"\D", "", text)
    if not 7 <= len(digits) <= 15:
        return text
    if _ISO_DATE.fullmatch(text.strip()) or _IPV4.fullmatch(text.strip()):
        return text
    # A bare year or short numeric token is not a phone number.
    if not any(char in text for char in "+()- ."):
        return text
    return _PLACEHOLDER.format(name="PHONE")


def _bearer(match: re.Match[str]) -> str:
    return match.group(1) + _PLACEHOLDER.format(name="API_KEY")


def _key_value(match: re.Match[str]) -> str:
    return (
        match.group(1)
        + match.group(2)
        + match.group(3)
        + _PLACEHOLDER.format(name="SECRET")
    )


def _compile_custom(pattern: CustomPattern) -> re.Pattern[str]:
    flags = 0
    for flag in pattern.flags:
        if flag == "i":
            flags |= re.IGNORECASE
        elif flag == "m":
            flags |= re.MULTILINE
        elif flag == "s":
            flags |= re.DOTALL
        elif flag == "x":
            flags |= re.VERBOSE
        else:
            raise RedactionError(f"unknown regex flag {flag!r} for custom pattern {pattern.name}")
    try:
        return re.compile(pattern.pattern, flags)
    except re.error as exc:
        raise RedactionError(f"invalid custom pattern {pattern.name!r}: {exc}") from exc


@dataclass(frozen=True)
class Redactor:
    settings: RedactionSettings = field(default_factory=RedactionSettings)
    custom: tuple[tuple[str, re.Pattern[str]], ...] = ()

    @classmethod
    def from_settings(cls, settings: RedactionSettings) -> "Redactor":
        custom = tuple(
            (pattern.name, _compile_custom(pattern)) for pattern in settings.custom_patterns
        )
        return cls(settings=settings, custom=custom)

    # ------------------------------------------------------------------
    def redact_text(self, text: str) -> str:
        if not isinstance(text, str):
            raise RedactionError(f"expected text, got {type(text).__name__}")
        try:
            text = _PRIVATE_KEY.sub(_replace("PRIVATE_KEY"), text)
            text = _JWT.sub(_replace("JWT"), text)
            text = _BEARER.sub(_bearer, text)
            text = _KEY_VALUE.sub(_key_value, text)
            text = _KEY_PREFIX.sub(_replace("API_KEY"), text)
            text = _EMAIL.sub(_replace("EMAIL"), text)
            text = _CARD.sub(_card, text)
            text = _SSN.sub(_replace("GOV_ID"), text)
            text = _EIN.sub(_replace("GOV_ID"), text)
            text = _UK_NINO.sub(_replace("GOV_ID"), text)
            text = _AADHAAR.sub(_replace("GOV_ID"), text)
            text = _PASSPORT.sub(_replace("GOV_ID"), text)
            text = _PHONE.sub(_phone, text)
            for name, pattern in self.custom:
                text = pattern.sub(_PLACEHOLDER.format(name=f"CUSTOM_{name.upper()}"), text)
        except RedactionError:
            raise
        except Exception as exc:  # fail closed for anything unexpected
            raise RedactionError(f"redaction failed: {exc}") from exc
        return text

    def redact_value(self, value: Any, _depth: int = 0) -> Any:
        if _depth > self.settings.max_depth:
            raise RedactionError("payload nesting exceeds redaction max_depth")
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, dict):
            out: dict[Any, Any] = {}
            for key, item in value.items():
                new_key = self.redact_text(key) if isinstance(key, str) else key
                if new_key in out:
                    suffix = 2
                    while f"{new_key}__{suffix}" in out:
                        suffix += 1
                    new_key = f"{new_key}__{suffix}"
                out[new_key] = self.redact_value(item, _depth + 1)
            return out
        if isinstance(value, (list, tuple)):
            return [self.redact_value(item, _depth + 1) for item in value]
        if value is None or isinstance(value, (bool, int, float)):
            return value
        raise RedactionError(f"unsupported payload type {type(value).__name__}")


def canaries_absent(text: str, canaries: Iterable[str]) -> bool:
    """True when none of the planted secrets appear in ``text``."""
    return all(canary not in text for canary in canaries)
