from django.http import HttpResponse, JsonResponse

from .services.database import is_sqlite_busy


LIBRARY_BUSY = "Your library is busy right now. Please try again."


def database_busy_response(error, *, message=LIBRARY_BUSY, payload=None):
    if not is_sqlite_busy(error):
        raise error
    headers = {"Retry-After": "1"}
    if payload is None:
        return HttpResponse(message, status=503, headers=headers)
    return JsonResponse(payload, status=503, headers=headers)
