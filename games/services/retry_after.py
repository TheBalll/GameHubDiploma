from datetime import UTC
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
