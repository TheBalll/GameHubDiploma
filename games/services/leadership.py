"""Role transitions for local game communities. Mutations run inside write_community."""
from datetime import timedelta
from zoneinfo import ZoneInfo

from django import forms
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.utils import timezone

from games.community_forms import validate_demo_text
from games.community_models import CommunityMembership as Membership, LeadershipNotice
from .community_actions import StaleSubmission, membership_for, write_community

SOFIA = ZoneInfo("Europe/Sofia")
Role = Membership.Role
DAY = timedelta(days=1)
LIMIT = 3
TRIAL = 7
MIN_MEMBERS = 10
MIN_DAYS = 3
WARNING = 2 * DAY
COOLDOWN = 2 * DAY


class RulesForm(forms.Form):
    welcome = forms.CharField(label="Welcome & rules", min_length=12, max_length=800,
                              validators=[validate_demo_text], widget=forms.Textarea(attrs={"rows": 4}))


def eligible(user):
    return user.is_active and not user.is_staff and not user.is_superuser


def leaders():
    return Membership.objects.filter(role__in=[Role.INTERIM, Role.LEADER])


def leader_id(row):
    if not row or not row.is_active or not row.game_id:
        return None
    return leaders().filter(community=row).values_list("user_id", flat=True).first()


def deadline(member):
    return member.last_leader_activity_at + (14 if member.role == Role.LEADER else TRIAL) * DAY


def release(member):
    member.role = Role.MEMBER
    member.role_assigned_at = member.last_leader_activity_at = None
    member.active_days = []
    member.save(update_fields=["role", "role_assigned_at", "last_leader_activity_at", "active_days"])


def member_count(row):
    return Membership.objects.filter(community=row, user__is_active=True).count()


def transition(member, now):
    if not eligible(member.user) or not member.community.is_active:
        release(member)
    elif now > deadline(member):
        LeadershipNotice.objects.update_or_create(
            community=member.community, user=member.user,
            defaults={"retry_at": deadline(member) + COOLDOWN, "unread": True},
        )
        release(member)
    elif (member.role == Role.INTERIM and now >= member.role_assigned_at + TRIAL * DAY
          and len(member.active_days) >= MIN_DAYS and member_count(member.community) >= MIN_MEMBERS):
        member.role = Role.LEADER
        member.save(update_fields=["role"])


def refresh_roles(row, user):
    # Include the viewer's other communities so expired roles never block a new claim.
    scope = Q(user=user)
    if row:
        scope |= Q(community=row)
    now = timezone.now()
    due = (Q(role=Role.INTERIM, role_assigned_at__lte=now-TRIAL*DAY)
           | Q(last_leader_activity_at__lt=now-14*DAY) | Q(user__is_active=False)
           | Q(user__is_staff=True) | Q(user__is_superuser=True) | Q(community__is_active=False))
    def refresh():
        for member in leaders().filter(scope & due).select_related("user", "community"):
            transition(member, timezone.now())
    if leaders().filter(scope & due).exists():
        write_community(refresh)


def note_activity(row, user):
    member = leaders().filter(community=row, user=user).first()
    if not member:
        return
    now = timezone.now()
    if now > deadline(member):
        transition(member, now)
        return
    day = timezone.localdate(now, SOFIA).isoformat()
    if len(member.active_days) < MIN_DAYS and day not in member.active_days:
        member.active_days.append(day)
    member.last_leader_activity_at = now
    member.save(update_fields=["last_leader_activity_at", "active_days"])
    transition(member, now)


def claim(row, user, welcome=None):
    if not eligible(user):
        raise PermissionDenied
    member = membership_for(row, user.pk, required=True)
    now = timezone.now()
    if leaders().filter(community=row).exists():
        raise StaleSubmission("Another member has already taken this role.")
    if leaders().filter(user=user).count() >= LIMIT:
        raise StaleSubmission("You already lead three communities.")
    notices = LeadershipNotice.objects.filter(community=row, user=user)
    if notices.filter(retry_at__gt=now).exists():
        raise StaleSubmission("Your 48-hour waiting period has not ended.")
    member.role = Role.INTERIM
    member.role_assigned_at = member.last_leader_activity_at = now
    member.active_days = []
    member.save(update_fields=["role", "role_assigned_at", "last_leader_activity_at", "active_days"])
    if welcome is not None:
        row.welcome = welcome
        row.save(update_fields=["welcome"])
    notices.update(unread=False)


def leadership_context(row, user, joined):
    if not row:
        return {}
    member = leaders().filter(community=row).first()
    mine = member and member.user_id == user.pk
    notice = LeadershipNotice.objects.filter(community=row, user=user).first()
    now = timezone.now()
    data = {"rules": row.welcome, "role_notice": notice if notice and notice.unread else None}
    if not member and joined and eligible(user):
        if notice and notice.retry_at > now:
            data["retry_at"] = notice.retry_at
        elif leaders().filter(user=user).count() >= LIMIT:
            data["at_limit"] = True
        else:
            data["can_claim"] = True
    if mine:
        end = deadline(member)
        data.update(my_role=member.role, role_label="Trial Leader" if member.role == Role.INTERIM else member.get_role_display(), expires=end,
                    warning=end-now <= WARNING, trial_days=min(TRIAL, (now-member.role_assigned_at).days),
                    activity_days=len(member.active_days), current_members=member_count(row),
                    rules_form=RulesForm(initial={"welcome": row.welcome}))
    return data


def current_role(row, user):
    if not row or not eligible(user):
        return Role.MEMBER
    member = leaders().filter(community=row, user=user).first()
    if member and timezone.now() <= deadline(member):
        return member.role
    return Role.MEMBER


def reminders(user):
    refresh_roles(None, user)
    notices = LeadershipNotice.objects.filter(user=user, unread=True, community__is_active=True,
                                              community__game__isnull=False).select_related("community")
    warnings = [m for m in leaders().filter(user=user).select_related("community")
                if deadline(m) - timezone.now() <= WARNING]
    return {"role_notices": notices, "role_warnings": warnings}
