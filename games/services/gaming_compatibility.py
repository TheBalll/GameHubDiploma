from collections import defaultdict
from dataclasses import dataclass
from math import fsum

from .preference_profile import STATUS_SIGNALS, game_preference_score, normalized_playtime


WEIGHTS = {
    "common_games": 40,
    "genres": 25,
    "ratings": 10,
    "activity": 15,
    "themes": 5,
    "game_modes": 5,
}
MIN_GAMES = 3
MIN_COVERAGE = 50
MIN_COMPONENTS = 2
INTERESTS = ("genres", "themes", "game_modes")


@dataclass(frozen=True)
class Comparison:
    score: float | None
    coverage: int
    components: dict[str, float | None]
    common_games: tuple
    shared_interests: dict[str, tuple[int, ...]]


def _distribution(values):
    total = fsum(values.values())
    return {key: mass / total for key, mass in values.items()} if total else {}


def _weighted_jaccard(first, second):
    keys = sorted(first.keys() | second.keys())
    intersection = fsum(min(first.get(key, 0), second.get(key, 0)) for key in keys)
    union = fsum(max(first.get(key, 0), second.get(key, 0)) for key in keys)
    return 100 * intersection / union


def _preferences(profile, feature):
    masses = defaultdict(float)
    support = 0
    for key in sorted(profile):
        game = profile[key]
        tags = getattr(game, feature)
        strength = game_preference_score(game.rating, game.status, game.playtime)
        if not tags or strength <= 0:
            continue
        support += 1
        for tag in tags:
            masses[tag] += strength / len(tags)
    return _distribution(masses) if support >= MIN_GAMES else {}


def _activity(profile):
    signals = {
        key: max(0, STATUS_SIGNALS.get(game.status, 0)) + normalized_playtime(game.playtime)
        for key, game in profile.items()
    }
    played = {key: value for key, value in signals.items() if value > 0}
    return _distribution(played) if len(played) >= MIN_GAMES else {}


def _ratings(first, second):
    differences = [
        abs(first[key].rating - second[key].rating) for key in sorted(first.keys() & second.keys())
        if first[key].rating is not None and second[key].rating is not None
    ]
    return 100 * (1 - sum(differences) / (9 * len(differences))) if len(differences) >= MIN_GAMES else None


def library_game_keys(profile):
    return {key for key, game in profile.items() if game.saved or game.owned}


def compare_profiles(first, second):
    first_games = library_game_keys(first)
    second_games = library_game_keys(second)
    common = tuple(sorted(first_games & second_games))
    components = {
        "common_games": (
            100 * len(common) / len(first_games | second_games)
            if min(len(first_games), len(second_games)) >= MIN_GAMES else None
        ),
        "ratings": _ratings(first, second),
    }
    first_activity, second_activity = _activity(first), _activity(second)
    components["activity"] = _weighted_jaccard(first_activity, second_activity) if first_activity and second_activity else None
    shared = {}
    for feature in INTERESTS:
        left, right = _preferences(first, feature), _preferences(second, feature)
        components[feature] = _weighted_jaccard(left, right) if left and right else None
        shared[feature] = tuple(sorted(left.keys() & right.keys()))

    available = {kind: score for kind, score in components.items() if score is not None}
    coverage = sum(WEIGHTS[kind] for kind in available)
    score = None
    if coverage >= MIN_COVERAGE and len(available) >= MIN_COMPONENTS:
        score = fsum(value * WEIGHTS[kind] for kind, value in available.items()) / coverage
    return Comparison(score, coverage, components, common, shared)
