from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied

from .community_access import approved_account, demo_runtime, verified_demo_database


def teammates_demo(request):
    demo = demo_runtime(request)
    if demo and demo.teammates_enabled and approved_account(request.user, demo):
        return demo
    return None


def require_teammate_account(user):
    """Protect writes even when called outside the HTTP views."""
    demo = getattr(settings, "COMMUNITY_DEMO", None)
    if not (settings.DEBUG and demo and demo.teammates_enabled and approved_account(user, demo)
            and verified_demo_database(demo)):
        raise PermissionDenied
    return demo


def active_demo_ids(demo):
    users = get_user_model().objects.filter(pk__in=demo.accounts, is_active=True).values_list("pk", "username")
    return [pk for pk, username in users if demo.accounts[pk].username == username]
