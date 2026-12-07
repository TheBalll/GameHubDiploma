from sqlite3 import SQLITE_BUSY, SQLITE_LOCKED

from django.db import connection


def is_sqlite_busy(error):
    """Recognize SQLite lock errors, including extended result codes."""
    code = getattr(error.__cause__ or error, "sqlite_errorcode", None)
    return connection.vendor == "sqlite" and type(code) is int and (code & 0xFF) in (SQLITE_BUSY, SQLITE_LOCKED)
