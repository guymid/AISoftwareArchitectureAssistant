"""Retry policy for failed payment captures."""

MAX_ATTEMPTS = 5
BACKOFF_SECONDS = 30


def next_delay(attempt: int) -> int | None:
    """Seconds to wait before `attempt` (1-based), or None when the capture should be given up."""
    if attempt >= MAX_ATTEMPTS:
        return None
    return BACKOFF_SECONDS * 2 ** (attempt - 1)
