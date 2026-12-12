from games.teammate_models import ACTIVE_PARTICIPATION, ParticipationState, TeamParticipation
from games.teammate_options import ROLES

from .teammate_actions import takes_requests


PARTICIPATION_LABELS = {
    ParticipationState.PENDING: ("Waiting for a reply", "The organizer will review your request. A place is assigned when they accept it."),
    ParticipationState.ACCEPTED: ("On the team", "Your place is confirmed."),
    ParticipationState.REJECTED: ("Request declined", "The organizer declined this request."),
    ParticipationState.CANCELLED: ("Request cancelled", "This request was withdrawn or the listing changed."),
    ParticipationState.LEFT: ("Left team", "Your place was released."),
    ParticipationState.ENDED: ("Team archived", "The organizer archived the listing and the team ended."),
}


def participation_row(entry, card=None):
    label, explanation = PARTICIPATION_LABELS[entry.status]
    if card and entry.status == ParticipationState.PENDING:
        group = card["groups"].get(entry.requested_role)
        if not group or not group["available"]:
            explanation = "This role is full right now. You can wait for a place to open or withdraw your request."
    return {"entry": entry, "label": label, "explanation": explanation, "card": card,
            "active": entry.status in ACTIVE_PARTICIPATION}


def waiting_requests(accounts):
    return TeamParticipation.objects.filter(status=ParticipationState.PENDING, user_id__in=accounts)


def team_composition(team):
    """Group prefetched active seats, including the organizer exactly once."""
    seats = {team.owner_role: ["organizer"]}
    for position in team.team_positions:
        seats.setdefault(position.role, []).append("occupied" if position.occupied else "empty")

    accepting = takes_requests(team)
    groups = {}
    for role, places in seats.items():
        name, description, _ = ROLES[role]
        empty = places.count("empty")
        groups[role] = {
            "role": role, "name": name, "description": description, "places": places,
            "occupied": len(places) - empty, "capacity": len(places), "available": empty,
        }
    capacity = 1 + len(team.team_positions)
    available = sum(group["available"] for group in groups.values())
    return {
        "capacity": capacity, "available": available, "occupied": capacity - available,
        "groups": groups, "accepting": accepting,
        "open_roles": [group for group in groups.values() if accepting and group["available"]],
    }
