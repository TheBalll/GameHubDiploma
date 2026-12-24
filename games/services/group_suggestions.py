"""Prioritize game communities using local signals only."""
from collections import Counter
from datetime import timedelta
from heapq import nlargest

from django.db.models import Count, F
from django.utils import timezone

from games.community_models import CommunityEvent, CommunityMembership, CommunityPost, Moderation
from .preference_profile import GENRE_PLACEHOLDERS, build_user_preference_profile, normalized_playtime


def genres(game):
    return {name.strip().casefold(): name.strip() for name in game.genre.split(",")
            if name.strip() and name.strip().casefold() not in GENRE_PLACEHOLDERS}


def hidden_key(user):
    return f"hidden_suggestions_{user.pk}"


def suggest_groups(user, rows, joined, identities, *, limit=6, hidden=(), picks_only=False, profile=None):
    for game in rows:
        game.suggestion = ""
    candidates = [g for g in rows if g.pk not in joined and g.pk not in hidden]
    if not candidates:
        return [] if picks_only else rows
    signals = {}
    for item in (profile or build_user_preference_profile(user)).games:
        signals[item.identity] = item
        for pk in item.gamehub_ids:
            signals["gamehub", pk] = item
        for app in item.steam_app_ids:
            signals["steam", app] = item

    # Many titles use exactly the same genre list. Parse each distinct list once per request.
    genre_labels = {}

    def labels_for(game):
        if game.genre not in genre_labels:
            genre_labels[game.genre] = genres(game)
        return genre_labels[game.genre]

    interests = Counter()
    direct = {}
    strength = {}
    for game in rows:
        item = (signals.get(("igdb", identities[game.pk])) or
                signals.get(("gamehub", game.pk)) or signals.get(("steam", game.steam_id)))
        if item and (item.score < 0 or item.library_status == "dropped" or
                     (item.rating is not None and item.rating <= 4)):
            direct[game.pk] = None
            continue
        if game.pk in joined or (item and item.score > 0):
            interests.update(labels_for(game).keys())
        if item:
            strength[game.pk] = (item.rating or 0, normalized_playtime(item.playtime_minutes))
        if item and item.rating and item.rating >= 7:
            direct[game.pk] = (5, f"You rated this game {item.rating}/10")
        elif item and item.library_status:
            status = {"playing": "Playing", "completed": "Completed", "plan_to_play": "Plan to play"}
            label = status.get(item.library_status)
            direct[game.pk] = (4 if item.library_status != "plan_to_play" else 3,
                               "In your GameHub library" + (f" · {label}" if label else ""))
        elif item and item.owned_on_steam:
            direct[game.pk] = (4 if item.playtime_minutes else 2, "In your Steam library")

    now = timezone.now()
    recent = dict(CommunityPost.objects.filter(
        community__is_active=True, community__game_id=F("game_id"), removed_at=None,
        moderation_status=Moderation.APPROVED, created_at__gte=now - timedelta(days=7),
        created_at__lte=now,
    ).order_by().values_list("game_id").annotate(total=Count("pk")))
    counts = dict(CommunityMembership.objects.filter(
        community__is_active=True, community__game__isnull=False,
    ).order_by().values_list("community__game_id").annotate(total=Count("pk")))
    events = dict(CommunityEvent.objects.filter(
        community__is_active=True, community__game_id=F("game_id"), removed_at=None,
        moderation_status=Moderation.APPROVED, event_status=CommunityEvent.State.SCHEDULED,
        scheduled_at__gt=now,
    ).order_by().values_list("game_id").annotate(total=Count("pk")))
    ranked = []
    for game in candidates:
        size = counts.get(game.pk, 0)
        upcoming = events.get(game.pk, 0)
        discussions = recent.get(game.pk, 0)
        labels = labels_for(game)
        shared = max(labels, key=interests.__getitem__, default=None)
        affinity = interests[shared] if shared else 0
        match = direct.get(game.pk)
        if game.pk in direct and not match:
            continue
        if match:
            priority, reason = match
        else:
            if affinity:
                priority, reason = 3, f"Matches your interest in {labels[shared]}"
            elif upcoming or discussions:
                priority = 1
                reason = "Upcoming community activity" if upcoming else "Active discussions this week"
            elif size:
                priority, reason = 1, "Explore a community with members"
            else:
                continue
        # Prefer a conversation a player can join over an equally relevant quiet group.
        rank = (priority, bool(upcoming or discussions), bool(upcoming),
                strength.get(game.pk, (0, 0)), affinity, discussions, size)
        ranked.append((rank, game, reason, upcoming))

    picks = []
    # Both paths keep the original catalog order when scores tie.
    best = (sorted(ranked, key=lambda row: row[0], reverse=True) if limit is None
            else nlargest(limit, ranked, key=lambda row: row[0]))
    for _, game, reason, upcoming in best:
        game.suggestion = reason
        game.upcoming_count = upcoming
        game.suggested_members = counts.get(game.pk, 0)
        game.suggested_recent = recent.get(game.pk, 0)
        picks.append(game)
    if picks_only:
        return picks
    return picks + [game for game in rows if not game.suggestion]
