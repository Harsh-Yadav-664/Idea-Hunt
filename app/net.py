"""Rate-limit-aware HTTP client — shared by every source (PRD §10).

Baked in from Phase 1 on purpose: the build plan flags that adding backoff later is
easy to skip and easy to regret. Two behaviours:
  * a fixed minimum delay between requests (politeness / staying under per-minute caps)
  * exponential backoff with jitter on 429 / 5xx, honouring `Retry-After` and GitHub's
    `X-RateLimit-Reset` when the remaining quota hits zero.
"""

from __future__ import annotations

import random
import time

import httpx

_RETRYABLE_STATUS = {429, 500, 502, 503, 504}
_MAX_BACKOFF_SECONDS = 60.0


def _github_rate_limited(resp: httpx.Response) -> bool:
    """GitHub signals a primary rate-limit hit as 403 with remaining quota 0."""
    return resp.status_code == 403 and resp.headers.get("X-RateLimit-Remaining") == "0"


def _sleep_seconds(resp: httpx.Response, attempt: int) -> float:
    """How long to wait before the next retry, most-authoritative signal first."""
    retry_after = resp.headers.get("Retry-After")
    if retry_after:
        try:
            return min(float(retry_after), _MAX_BACKOFF_SECONDS)
        except ValueError:
            pass  # HTTP-date form is rare here; fall through to backoff

    reset = resp.headers.get("X-RateLimit-Reset")
    if reset and resp.headers.get("X-RateLimit-Remaining") == "0":
        try:
            wait = float(reset) - time.time()
            if wait > 0:
                return min(wait, _MAX_BACKOFF_SECONDS)
        except ValueError:
            pass

    # Exponential backoff (1, 2, 4, 8, …) capped, plus jitter to avoid lockstep retries.
    return min(2.0**attempt, _MAX_BACKOFF_SECONDS) + random.uniform(0, 0.5)


class RateLimitedClient:
    def __init__(self, delay_seconds: float = 1.5, timeout: float = 30.0, max_retries: int = 4):
        self.delay = delay_seconds
        self.max_retries = max_retries
        self._client = httpx.Client(
            timeout=timeout,
            headers={"User-Agent": "project-finder/0.1 (personal sourcing tool)"},
            follow_redirects=True,
        )
        self._last_request_at = 0.0

    def _respect_delay(self) -> None:
        wait = self.delay - (time.monotonic() - self._last_request_at)
        if wait > 0:
            time.sleep(wait)

    def get_json(self, url: str, *, headers: dict | None = None, params: dict | None = None) -> dict:
        attempt = 0
        while True:
            self._respect_delay()
            self._last_request_at = time.monotonic()
            resp = self._client.get(url, headers=headers, params=params)

            if resp.status_code == 200:
                return resp.json()

            retryable = resp.status_code in _RETRYABLE_STATUS or _github_rate_limited(resp)
            if retryable and attempt < self.max_retries:
                time.sleep(_sleep_seconds(resp, attempt))
                attempt += 1
                continue

            resp.raise_for_status()  # non-retryable, or out of retries

    def get_text(self, url: str, *, headers: dict | None = None, params: dict | None = None) -> str:
        """GET a URL and return the raw response text. Same politeness delay and backoff
        as get_json, but returns the raw body string (for XML, RSS, HTML responses)."""
        attempt = 0
        while True:
            self._respect_delay()
            self._last_request_at = time.monotonic()
            resp = self._client.get(url, headers=headers, params=params)

            if resp.status_code == 200:
                return resp.text

            # Silently return empty string on 4xx non-retryable errors (e.g. 404, 403)
            # so sources like Upwork can handle the empty case without crashing the run.
            if resp.status_code in (401, 403, 404, 410):
                return ""

            retryable = resp.status_code in _RETRYABLE_STATUS or _github_rate_limited(resp)
            if retryable and attempt < self.max_retries:
                time.sleep(_sleep_seconds(resp, attempt))
                attempt += 1
                continue

            resp.raise_for_status()

    def post_json(self, url: str, *, json: dict | None = None, headers: dict | None = None) -> dict:
        """POST a JSON body, return the JSON response — same politeness delay and 429/5xx
        backoff as get_json. The LLM layer (§15) needs this: chat/completions endpoints are
        POST-only, and Groq's free tier enforces per-minute limits worth backing off on."""
        attempt = 0
        while True:
            self._respect_delay()
            self._last_request_at = time.monotonic()
            resp = self._client.post(url, json=json, headers=headers)

            if resp.status_code == 200:
                return resp.json()

            retryable = resp.status_code in _RETRYABLE_STATUS
            if retryable and attempt < self.max_retries:
                time.sleep(_sleep_seconds(resp, attempt))
                attempt += 1
                continue

            resp.raise_for_status()  # non-retryable, or out of retries

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "RateLimitedClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
