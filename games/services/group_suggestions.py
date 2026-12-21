"""Prioritize up to two communities using local signals only."""
from collections import Counter

from django.db.models import Count, F
from django.utils import timezone

from games.community_models import CommunityEvent, CommunityMembership, Moderation
from .preference_profile import GENRE_PLACEHOLDERS, build_user_preference_profile


def genres(game):
    return {name.strip().casefold(): name.strip() for name in game.genre.split(",")
            if name.strip() and name.strip().casefold() not in GENRE_PLACEHOLDERS}


def suggest_groups(user, rows, joined, identities):
    candidates = [g for g in rows if g.pk not in joined]
    if not candidates:
        return rows
    signals = {}
    for item in build_user_preference_profile(user).games:
        signals[item.identity] = item
        for pk in item.gamehub_ids:
            signals["gamehub", pk] = item
        for app in item.steam_app_ids:
            signals["steam", app] = item

    interests = Counter()
    direct = {}
    for game in rows:
        item = (signals.get(("igdb", identities[game.pk])) or
                signals.get(("gamehub", game.pk)) or signals.get(("steam", game.steam_id)))
        if item and (item.score < 0 or item.library_status == "dropped" or
                     (item.rating is not None and item.rating <= 4)):
            direct[game.pk] = None
            continue
        if game.pk in joined or (item and item.score > 0):
            interests.update(genres(game).keys())
        if item and item.rating and item.rating >= 7:
            direct[game.pk] = (5, f"You rated this game {item.rating}/10")
        elif item and item.library_status:
            direct[game.pk] = (4, "In your GameHub library")
        elif item and item.owned_on_steam:
            direct[game.pk] = (4, "In your Steam library")

    counts = dict(CommunityMembership.objects.filter(
        community__is_active=True, community__game__isnull=False,
    ).values_list("community__game_id").annotate(total=Count("pk")))
    events = dict(CommunityEvent.objects.filter(
        community__is_active=True, community__game_id=F("game_id"), removed_at=None,
        moderation_status=Moderation.APPROVED, event_status=CommunityEvent.State.SCHEDULED,
        scheduled_at__gt=timezone.now(),
    ).values_list("game_id").annotate(total=Count("pk")))
    ranked = []
    for game in candidates:
        size = counts.get(game.pk, 0)
        upcoming = events.get(game.pk, 0)
        match = direct.get(game.pk)
        if game.pk in direct and not match:
            continue
        if match:
            priority, reason = match
        else:
            labels = genres(game)
            shared = max(labels, key=interests.__getitem__, default=None)
            if shared and interests[shared]:
                priority, reason = 3, f"Matches your interest in {labels[shared]}"
            elif upcoming:
                priority, reason = 2, "Upcoming community activity"
            elif size:
                priority, reason = 1, "Explore a community with members"
            else:
                continue
        ranked.append(((priority, bool(upcoming), size), game, reason, upcoming))

    picks = []
    for _, game, reason, upcoming in sorted(ranked, key=lambda row: row[0], reverse=True)[:2]:
        game.suggestion = reason
        game.upcoming_count = upcoming
        picks.append(game)
    return picks + [game for game in rows if not hasattr(game, "suggestion")]
