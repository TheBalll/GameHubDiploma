"""Editable examples for the protected demo, independent of official game rules."""

from django.db.models import Q

from games.models import IgdbFeatureName, IgdbGameMetadata
from games.teammate_options import GameMode, Playstyle, RoleCategory as Category, TeamObjective as Goal


# Suggested objective, organizer and teammate places. Repeated roles share one row.
TEMPLATES = {
    Category.GENERAL: (Goal.CASUAL_PLAY, "general_player", {"flex": 1, "general_player": 1}),
    Category.RPG: (Goal.CAMPAIGN_PROGRESSION, "tank", {"healer": 1, "dps": 2}),
    Category.TACTICAL: (Goal.RANKED_PRACTICE, "in_game_leader", {"scout": 1, "defender": 1, "support": 1}),
    Category.MOBA: (Goal.RANKED_PRACTICE, "mid_laner", {"top_laner": 1, "jungler": 1, "carry": 1, "support": 1}),
    Category.STRATEGY: (Goal.CHALLENGE_COMPLETION, "strategist", {"resource_manager": 1, "builder": 2}),
    Category.SURVIVAL: (Goal.RESOURCE_GATHERING, "explorer", {"gatherer": 2, "crafter": 1}),
    Category.RACING: (Goal.TRAINING, "driver", {"navigator": 1, "race_engineer": 1}),
    Category.SPORTS: (Goal.TRAINING, "captain", {"goalkeeper": 1, "defender": 1, "forward": 1}),
    Category.SIMULATION: (Goal.CHALLENGE_COMPLETION, "operator", {"engineer": 1, "dispatcher": 1}),
    Category.ADVENTURE: (Goal.EXPLORATION, "guide", {"explorer": 1, "collector": 1}),
    Category.SANDBOX: (Goal.CREATIVE_BUILDING, "architect", {"designer": 1, "builder": 2}),
    Category.PARTY: (Goal.CASUAL_PLAY, "coordinator", {"general_player": 2, "flex": 1}),
    Category.FIGHTING: (Goal.TRAINING, "competitor", {"practice_partner": 1}),
    "puzzle": (Goal.PUZZLE_SOLVING, "coordinator", {"puzzle_solver": 2}),
}

GENRES = {
    Category.RPG: ("rpg", "role-playing (rpg)", "role-playing", "mmorpg"),
    Category.TACTICAL: ("fps", "shooter", "tactical", "action", "stealth"),
    Category.MOBA: ("moba", "multiplayer online battle arena"),
    Category.STRATEGY: ("strategy", "rts", "real time strategy (rts)", "turn-based strategy (tbs)"),
    Category.SURVIVAL: ("survival", "crafting", "survival & crafting"),
    Category.RACING: ("racing", "driving"),
    Category.SPORTS: ("sports", "sport"),
    Category.SIMULATION: ("simulation", "simulator"),
    Category.ADVENTURE: ("adventure", "platformer", "platform"),
    Category.SANDBOX: ("sandbox", "creative"),
    Category.PARTY: ("party", "casual", "rhythm", "music", "co-op"),
    Category.FIGHTING: ("fighting",),
    "puzzle": ("puzzle",),
}
GENRE_TEMPLATES = {name: key for key, names in GENRES.items() for name in names}
STYLES = {
    Goal.RANKED_PRACTICE: Playstyle.COMPETITIVE, Goal.TRAINING: Playstyle.LEARNING,
    Goal.CAMPAIGN_PROGRESSION: Playstyle.COOPERATIVE, Goal.EXPLORATION: Playstyle.EXPLORATION,
    Goal.ACHIEVEMENT_HUNTING: Playstyle.COMPLETIONIST, Goal.RESOURCE_GATHERING: Playstyle.COOPERATIVE,
    Goal.CREATIVE_BUILDING: Playstyle.CREATIVE, Goal.PUZZLE_SOLVING: Playstyle.STRATEGIC,
    Goal.CHALLENGE_COMPLETION: Playstyle.STRATEGIC, Goal.CASUAL_PLAY: Playstyle.RELAXED,
}
MODES = {mode.label.casefold(): mode for mode in GameMode if mode != GameMode.CUSTOM}
MODES.update({"co-operative": GameMode.CO_OP, "cooperative": GameMode.CO_OP,
              "massively multiplayer online (mmo)": GameMode.MMO})

PRACTICE_GOALS = {
    Goal.RESOURCE_GATHERING: (Category.SURVIVAL, Category.STRATEGY),
    Goal.CREATIVE_BUILDING: (Category.SANDBOX,),
    Goal.PUZZLE_SOLVING: ("puzzle",),
    Goal.EXPLORATION: (Category.ADVENTURE, Category.SURVIVAL),
}
PRACTICE_STYLES = {
    Playstyle.COMPETITIVE: (Category.TACTICAL, Category.MOBA, Category.FIGHTING, Category.SPORTS, Category.RACING),
    Playstyle.STRATEGIC: (Category.STRATEGY, Category.TACTICAL, "puzzle"),
    Playstyle.CREATIVE: (Category.SANDBOX,),
    Playstyle.EXPLORATION: (Category.ADVENTURE, Category.SURVIVAL),
}
# A catalog category can suggest responsibilities. It cannot verify specific classes,
# lanes, crafting systems or crew positions for a title.
PRACTICE_ROLE_ALIASES = {
    "tank": "coordinator", "healer": "support", "dps": "flex",
    "mid_laner": "coordinator", "top_laner": "defender", "jungler": "scout", "carry": "attacker",
    "navigator": "practice_partner", "race_engineer": "coordinator",
    "goalkeeper": "defender", "forward": "attacker",
    "operator": "coordinator", "engineer": "flex", "dispatcher": "support",
    "crafter": "resource_manager",
}


def valid_ids(values):
    if not isinstance(values, list):
        return []
    return [value for value in values if type(value) is int and 0 < value < 2**63]


def builder_catalog(games, *, practice=False):
    """Resolve local genre and mode names in batches, including metadata-only genres."""
    fields = ("genres", "game_modes", "themes") if practice else ("genres", "game_modes")
    records = IgdbGameMetadata.objects.only(*fields).in_bulk(
        {game.igdb_id for game in games.values() if game.igdb_id}
    )
    genre_ids = {key for row in records.values() for key in valid_ids(row.genres)}
    mode_ids = {key for row in records.values() for key in valid_ids(row.game_modes)}
    theme_ids = {key for row in records.values() for key in valid_ids(row.themes)} if practice else ()
    kind = IgdbFeatureName.Kind
    features = IgdbFeatureName.objects.filter(
        Q(kind=kind.GENRE, igdb_id__in=genre_ids) | Q(kind=kind.GAME_MODE, igdb_id__in=mode_ids)
        | Q(kind=kind.THEME, igdb_id__in=theme_ids)
    )
    names = {(feature.kind, feature.igdb_id): feature.name.strip().casefold() for feature in features}
    profiles = {}
    for pk, game in games.items():
        row = records.get(game.igdb_id)
        genres = [tag.strip().casefold() for tag in game.genre.split(",")] if practice else [game.genre.strip().casefold()]
        modes = set()
        if row:
            genres.extend(names.get((kind.GENRE, key)) for key in valid_ids(row.genres))
            modes = {MODES.get(names.get((kind.GAME_MODE, key))) for key in valid_ids(row.game_modes)}
        template = next((GENRE_TEMPLATES[name] for name in genres if name in GENRE_TEMPLATES), Category.GENERAL)
        profiles[pk] = {"template": template, "modes": [mode for mode in GameMode if mode in modes]}
        if practice:
            categories = [GENRE_TEMPLATES[name] for name in genres if name in GENRE_TEMPLATES and name != "action"]
            if row:
                themes = {names.get((kind.THEME, key)) for key in valid_ids(row.themes)}
                categories.extend(category for category in (Category.SURVIVAL, Category.SANDBOX) if category in themes)
            # A puzzle category is more specific than adjacent platform or adventure tags.
            if "puzzle" in categories:
                categories.insert(0, "puzzle")
            profiles[pk]["templates"] = list(dict.fromkeys(categories)) or [Category.GENERAL]
    return profiles


def builder_templates(*, practice=False):
    templates = {}
    for key, (goal, owner, roles) in TEMPLATES.items():
        label = "Puzzle" if key == "puzzle" else key.label
        variants = {}
        for objective, style in STYLES.items():
            places = roles.copy()
            if objective == Goal.TRAINING and "practice_partner" not in places:
                places["practice_partner"] = 1
            elif objective == Goal.CASUAL_PLAY:
                places = {role: 1 for role in roles}
            elif objective == Goal.ACHIEVEMENT_HUNTING:
                places["coordinator"] = 1
            if practice:
                responsibilities = {}
                for role, count in places.items():
                    alias = "tactician" if key == Category.STRATEGY and role == "builder" else PRACTICE_ROLE_ALIASES.get(role, role)
                    responsibilities[alias] = responsibilities.get(alias, 0) + count
                places = responsibilities
            variants[objective] = {"roles": places, "playstyle": style}
        templates[key] = {"label": label, "goal": goal, "owner": PRACTICE_ROLE_ALIASES.get(owner, owner) if practice else owner,
                          "variants": variants}
    return templates
