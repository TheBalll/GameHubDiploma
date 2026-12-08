from itertools import batched

from django.core.paginator import Paginator
from django.urls import reverse

from games.models import IgdbFeatureName

from .gaming_compatibility import WEIGHTS, compare_profiles, library_game_keys


PAGE_SIZE = 12


def _card_title(first, second):
    catalog = [game.catalog for game in (first, second) if game.catalog]
    if catalog:
        game = min(catalog, key=lambda item: (not item.igdb_id, item.pk))
        return game.title, game
    title = min((item.title for item in (first, second) if item.title), default="Game",
                key=lambda value: (value.casefold(), value))
    return title, None


def common_game_page(first, second, *, friend_id, page_number, keys=None):
    if keys is None:
        keys = library_game_keys(first) & library_game_keys(second)
    cards = []
    for key in keys:
        title, game = _card_title(first[key], second[key])
        cards.append((title, key, game))
    cards.sort(key=lambda card: (card[0].casefold(), card[1]))
    page = Paginator(cards, PAGE_SIZE).page(page_number)
    return {
        "common_games": [
            {
                "key": f"{kind}:{pk}",
                "title": title,
                "cover_url": game.background_image if game else None,
                "details_url": reverse("game_detail", args=[game.pk]) if game else None,
            }
            for title, (kind, pk), game in page
        ],
        "pagination": {
            "next_url": reverse("compatibility_data", args=[friend_id], query={"page": page.next_page_number()})
            if page.has_next() else None,
        },
    }


def _shared_interest_details(shared):
    names = {}
    for batch in batched(sorted({pk for ids in shared.values() for pk in ids}), 500):
        names.update({
            (kind, pk): name for kind, pk, name
            in IgdbFeatureName.objects.filter(igdb_id__in=batch).values_list("kind", "igdb_id", "name")
        })
    return {
        kind: {
            "count": len(ids),
            "names": sorted((names[kind, pk] for pk in ids if (kind, pk) in names), key=str.casefold),
        }
        for kind, ids in shared.items()
    }


def comparison_details(first, second, *, friend_id):
    result = compare_profiles(first, second)
    common_count = len(result.common_games)
    shared = _shared_interest_details(result.shared_interests)
    explanation = [
        "You have one game in common." if common_count == 1 else f"You have {common_count} games in common.",
    ]
    if shared["genres"]["count"]:
        explanation.append("Your gaming preferences include some of the same genres.")
    if result.components["ratings"] is None:
        explanation.append("Both players need to rate at least three of the same games to compare ratings.")
    elif result.components["ratings"] >= 75:
        explanation.append("Your ratings are similar across the games you have both rated.")
    else:
        explanation.append("Your ratings differ across the games you have both rated.")
    return {
        "compatibility_score": result.score,
        "data_coverage": result.coverage,
        "sufficient_data": result.score is not None,
        "components": [
            {"kind": kind, "weight": weight, "score": result.components[kind]} for kind, weight in WEIGHTS.items()
        ],
        "common_games_count": common_count,
        "shared_interests": shared,
        "explanations": explanation,
        **common_game_page(first, second, friend_id=friend_id, page_number=1, keys=result.common_games),
    }
