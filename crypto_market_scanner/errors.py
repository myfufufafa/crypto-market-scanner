"""Typed fetch errors for crypto-market-scanner.

Pattern learned from ``ccxt`` (MIT): a typed error hierarchy that
separates *transient* failures (safe to retry: network errors, HTTP 429,
5xx) from *user/upstream* failures (never retried: other 4xx) and from
local refusals (the SSRF gate in ``secure_fetch`` — also never retried,
and never a network error at all).

The old code raised plain ``RuntimeError`` for everything and retried
*all* exceptions three times — a 400 from a malformed request was
retried twice for nothing, and a refused URL looked identical to a
server outage in the logs. With typed errors the retry loop in
``fetch.http_json`` retries only ``TransientError``, and callers can
tell "refused locally" apart from "upstream failed".
"""

from __future__ import annotations


class ScannerError(Exception):
    """Base class for every error this package raises on purpose."""


class FetchRefused(ScannerError):
    """The SSRF gate in ``secure_fetch`` refused the URL.

    Raised *before* any socket is opened. Never retried: retrying a
    refused URL cannot make it allowed.
    """


class TransientError(ScannerError):
    """A failure that may disappear on retry: network error, timeout,
    HTTP 429 (rate limit) or a 5xx response. Retried with backoff."""


class UpstreamError(ScannerError):
    """The upstream API answered with a non-retryable error (a 4xx
    other than 429, e.g. a malformed request). Retrying the same
    request would fail the same way — do not retry."""
