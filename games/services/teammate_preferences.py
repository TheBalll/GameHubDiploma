"""Short-lived fit answers for one authenticated demo session."""

import re
from secrets import token_urlsafe

from django.core.cache import cache
from django.utils.crypto import salted_hmac


def _key(request, token):
    session = f"{request.user.pk}:{request.session.session_key}:{token}"
    return "team-fit:" + salted_hmac("teammates.fit", session, algorithm="sha256").hexdigest()


def remember_answers(request, answers):
    token = token_urlsafe(18)
    cache.set(_key(request, token), answers, timeout=15 * 60)
    return token


def read_answers(request, token):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{24}", token):
        return None
    return cache.get(_key(request, token))
