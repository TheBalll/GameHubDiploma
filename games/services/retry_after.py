from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from math import ceil


def retry_after_seconds(value, now, default=60):
    if value:
        try:
            value = value.strip()
            if value.isascii() and value.isdecimal():
                return int(value)
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=UTC)
            return max(0, ceil((retry_at - now).total_seconds()))
        except (ValueError, OverflowError):
            pass
    return default


def provider_retry_seconds(error, now):
    response = getattr(error, "response", None)
    if response is None:
        return None
    header = response.headers.get("Retry-After")
    if response.status_code == 429 or (response.status_code == 503 and header):
        latest = int((datetime.max.replace(tzinfo=UTC) - now).total_seconds()) - 1
        return min(max(1, retry_after_seconds(header, now)), max(1, latest))
    return None
