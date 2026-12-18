"""Local presentation gateway. Only the normal server sees the signed-in user."""

import atexit
import multiprocessing
import re
from threading import Lock
from time import monotonic

from django.contrib.auth.signals import user_logged_out
from django.dispatch import receiver
from django.http import HttpResponse, HttpResponseNotFound, HttpResponseRedirect
from django.middleware.csrf import get_token
from django.shortcuts import render
from django.urls import reverse
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_http_methods
from django.views.decorators.vary import vary_on_headers

from .services.community_access import presentation_allowed
from .services.presentation_catalog import catalog_sample
from .presentation_worker import serve

# A private pipe per browser session and mode. Never send the key down the pipe.
_workers = {}
# This follows the worker lifetime and does not go into Django's session database.
_active_modes = {}
_lock = Lock()
_IDLE_SECONDS = 30 * 60
_MAX_WORKERS = 4


def _session(request):
    return salted_hmac("gamehub.presentation", request.session.session_key, algorithm="sha256").digest()


def _close(key):
    process, channel, _ = _workers.pop(key)
    if _active_modes.get(key[0]) == key[1]:
        _active_modes.pop(key[0], None)
    channel.close()
    process.join(5)
    if process.is_alive():
        process.terminate()
        process.join(3)
    process.close()


def shutdown():
    with _lock:
        for key in list(_workers):
            _close(key)


@receiver(user_logged_out)
def end_presentation(sender, request, **kwargs):
    if request and _workers and request.session.session_key:
        with _lock:
            for key in list(_workers):
                if key[0] == _session(request):
                    _close(key)


def _exchange(key, message):
    # Serialise messages and replies, including parallel image requests from Chrome.
    with _lock:
        now = monotonic()
        for other, (process, _, last) in list(_workers.items()):
            if not process.is_alive() or now - last > _IDLE_SECONDS:
                _close(other)
        if key not in _workers:
            if message["method"] != "GET" or len(_workers) >= _MAX_WORKERS:
                raise RuntimeError("Open a fresh presentation page.")
            context = multiprocessing.get_context("spawn")
            channel, child = context.Pipe()
            process = context.Process(target=serve, args=(child, key[1], catalog_sample()), name="GameHub presentation")
            process.start()
            child.close()
            if not _workers:
                atexit.unregister(shutdown)
                atexit.register(shutdown)
        else:
            process, channel, _ = _workers[key]
        _workers[key] = process, channel, now
        try:
            channel.send(message)
            if not channel.poll(45):
                raise TimeoutError
            return channel.recv()
        except (EOFError, OSError):
            _close(key)
            raise


@never_cache
@require_GET
def continue_presentation(request, page):
    allowed = page in {"friends/", "communities/", "teammates/"} or re.fullmatch(
        r"communities/game/[1-9][0-9]{0,9}/", page
    )
    if not presentation_allowed(request) or not allowed:
        return HttpResponseNotFound()
    session = _session(request)
    with _lock:
        mode = _active_modes.get(session)
        worker = _workers.get((session, mode))
        sandbox = bool(mode and worker and worker[0].is_alive() and monotonic() - worker[2] <= _IDLE_SECONDS)
    return HttpResponseRedirect(reverse("sandbox_page" if sandbox else "demo_page", args=[page]))


@never_cache
@vary_on_headers("Cookie", "Accept", "X-Community-Fragment", "X-Teammates-Fragment")
@require_http_methods(["GET", "POST"])
@csrf_protect
def social_page(request, page, sandbox):
    if not presentation_allowed(request) or not re.fullmatch(r"[a-zA-Z0-9_/-]+|games-demo-assets/[a-z0-9-]+\.png", page):
        return HttpResponseNotFound()
    if not page.startswith(("friends/", "users/", "compatibility/", "communities/", "teammates/",
                            "games/", "games-demo-assets/")) or "//" in page:
        return HttpResponseNotFound()
    if request.FILES or len(request.META.get("QUERY_STRING", "")) > 4096:
        return HttpResponse(status=400)
    account = request.headers.get("X-GameHub-Account", "") if page.startswith("compatibility/") else ""
    if account and not re.fullmatch(r"[0-9]{1,19}", account):
        return HttpResponseNotFound()

    # Forward only form data for the synthetic module, never the outer credentials or headers.
    def fields(data):
        return {k: values for k, values in data.lists()
                if k not in {"csrfmiddlewaretoken", "username", "password", "sessionid"}}

    message = {
        "method": request.method, "page": page, "query": fields(request.GET), "form": fields(request.POST),
        "fragment": request.headers.get("X-Community-Fragment") == "1" if page.startswith("communities/")
        else request.headers.get("X-Teammates-Fragment") == "1" and page.startswith("teammates/"),
        "json": request.get_preferred_type(("text/html", "application/json")) == "application/json",
        "account": account,
    }
    key = (_session(request), sandbox)
    try:
        status, kind, body = _exchange(key, message)
    except (OSError, EOFError, RuntimeError):
        return HttpResponse("Demo Data unavailable. Reload the page or restart the local presentation.", status=503)
    prefix = "/sandbox/" if sandbox else "/demo/"
    if kind == "redirect" and body.startswith(prefix):
        response = HttpResponseRedirect(body)
    elif kind in {"image/png", "application/json"}:
        response = HttpResponse(body, content_type=kind, status=status)
    elif kind == "html":
        # The outer form must pass the normal session's CSRF check.
        content = body.replace('name="csrfmiddlewaretoken" value=""',
                               f'name="csrfmiddlewaretoken" value="{get_token(request)}"')
        if message["fragment"] or page.startswith("teammates/related/"):
            response = HttpResponse(content, status=status)
        else:
            response = render(request, "games/presentation/page.html", {
                "social_html": content, "sandbox": sandbox, "social_prefix": prefix,
                "other_page": page if not sandbox else (
                    "teammates/" if page.startswith("teammates/") else
                    "communities/" if page.startswith(("communities/", "games/")) else "friends/"
                ),
            }, status=status)
            # Only a successfully rendered page changes the context. Prefetched fragments and images do not.
            if request.method == "GET" and status == 200:
                with _lock:
                    if key in _workers:
                        _active_modes[key[0]] = sandbox
    else:
        response = HttpResponse("This action is unavailable here.", status=status if status >= 400 else 404)
    response["Referrer-Policy"] = "same-origin"
    response["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data: https://images.igdb.com; style-src 'self' 'unsafe-inline'; "
        "script-src 'self' 'unsafe-inline'; connect-src 'self'; form-action 'self'; "
        "base-uri 'self'; object-src 'none'; frame-ancestors 'none'"
    )
    return response
