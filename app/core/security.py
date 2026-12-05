"""Webhook signature verification and sender authorization helpers."""

from __future__ import annotations

import hashlib
import hmac
from typing import Iterable, Optional


def verify_meta_signature(
    raw_body: bytes,
    signature_header: Optional[str],
    app_secret: str,
) -> bool:
    """Verify Meta's X-Hub-Signature-256 header using constant-time HMAC-SHA256.

    Header format: ``sha256=<hex_digest>``.
    """
    if not app_secret or not signature_header:
        return False

    prefix = "sha256="
    if not signature_header.startswith(prefix):
        return False

    provided_sig = signature_header[len(prefix) :].strip()
    expected_sig = hmac.new(
        key=app_secret.encode("utf-8"),
        msg=raw_body,
        digestmod=hashlib.sha256,
    ).hexdigest()

    return hmac.compare_digest(provided_sig, expected_sig)


def normalize_phone_number(number: str) -> str:
    """Strip whitespace, dashes, and leading '+' so E.164 comparisons are consistent."""
    return "".join(ch for ch in number if ch.isdigit())


def is_sender_allowed(sender_wa_id: str, allowed_numbers: Iterable[str]) -> bool:
    """Return True if sender is in the configured allowlist.

    If ``allowed_numbers`` is empty, access is denied by default (fail-closed)
    to prevent unauthorized users from invoking your personal assistant.
    """
    normalized_allowlist = {
        normalize_phone_number(num) for num in allowed_numbers if num.strip()
    }
    if not normalized_allowlist:
        return False
    return normalize_phone_number(sender_wa_id) in normalized_allowlist
