from sqlite3 import SQLITE_BUSY, SQLITE_LOCKED
from time import sleep

from django.db import OperationalError, connection, transaction


def is_sqlite_busy(error):
    """Recognize SQLite lock errors, including extended result codes."""
    code = getattr(error.__cause__ or error, "sqlite_errorcode", None)
    return connection.vendor == "sqlite" and type(code) is int and (code & 0xFF) in (SQLITE_BUSY, SQLITE_LOCKED)


def serialized_write(operation, acquire_sqlite_write, *, wait=sleep):
    for attempt in range(4):
        try:
            with transaction.atomic():
                if connection.vendor == "sqlite":
                    acquire_sqlite_write()
                return operation()
        except OperationalError as error:
            if not is_sqlite_busy(error) or attempt == 3:
                raise
            wait(0.025 * (attempt + 1))
