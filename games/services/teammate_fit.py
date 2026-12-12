"""Compare explicit preferences with a team configuration, independently of occupancy."""

from games.teammate_options import ROLES, GameMode, Playstyle, TeamObjective


WEIGHTS = {"role": 35, "mode": 25, "playstyle": 20, "objective": 20}
OPTIONS = {"role": ROLES, "mode": GameMode.values, "playstyle": Playstyle.values, "objective": TeamObjective.values}
LABELS = {
    "Strong Fit": "Great fit", "Good Fit": "Good fit", "Partial Fit": "Some things in common",
    "No Fit": "Different preferences", "Not Enough Information": "Tell us a little more",
}
EXPLANATIONS = {
    "role": ("The team includes your preferred role.", "The team has no place for that role."),
    "mode": ("The session type matches.", "The team plays a different type of session."),
    "playstyle": ("You chose the same playstyle.", "This team has a different playstyle."),
    "objective": ("Your goals match.", "The team has a different goal."),
}


def fit_category(matched, evaluated, count):
    if count < 2 or evaluated < 50:
        return "Not Enough Information"
    if matched * 100 >= 85 * evaluated:
        return "Strong Fit"
    if matched * 100 >= 60 * evaluated:
        return "Good Fit"
    return "Partial Fit" if matched else "No Fit"


def criterion_state(key, preference, configured):
    if preference in ("", None):
        return "Not Selected"
    if preference not in OPTIONS[key] or not configured:
        return "Unknown"
    if key == "role":
        if preference in configured:
            return "Match"
        return "Mismatch" if all(role in ROLES for role in configured) else "Unknown"
    if configured not in OPTIONS[key]:
        return "Unknown"
    return "Match" if preference == configured else "Mismatch"


def playstyle_fit(card, preferences, game_ids=None):
    team = card["team"]
    states = {}
    reasons = []
    for key in WEIGHTS:
        configured = card["groups"] if key == "role" else getattr(team, key)
        state = criterion_state(key, preferences.get(key), configured)
        states[key] = state
        if state in ("Match", "Mismatch"):
            reasons.append(EXPLANATIONS[key][0 if state == "Match" else 1])
        elif state == "Unknown":
            reasons.append(f"The team has no clear {key} information.")

    comparable = [key for key, state in states.items() if state in ("Match", "Mismatch")]
    evaluated = sum(WEIGHTS[key] for key in comparable)
    matched = sum(WEIGHTS[key] for key in comparable if states[key] == "Match")
    category = fit_category(matched, evaluated, len(comparable))
    if game_ids is not None and team.game_id not in game_ids:
        category = "No Fit"
        reasons = ["This team plays a different game."]
    elif category == "Not Enough Information":
        reasons.insert(0, "Choose more preferences to see a result.")

    role = preferences.get("role")
    availability = ""
    if role in ROLES:
        group = card["groups"].get(role)
        if not card["accepting"]:
            availability = "This listing is not accepting requests."
        elif not group:
            availability = "Preferred role unavailable · This role is not in the team."
        elif not group["available"]:
            availability = "Preferred role unavailable · All places for this role are occupied."
        else:
            availability = "Preferred role available · " + group["name"]
    return {
        "category": category, "label": LABELS[category], "states": states, "reasons": reasons,
        "evaluated_weight": evaluated, "matched_weight": matched,
        "value": matched / evaluated if evaluated else None, "availability": availability, "preferred_role": role,
    }
