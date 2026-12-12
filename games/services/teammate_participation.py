from collections import Counter

from games.teammate_models import ParticipationState, TeamParticipation
from games.teammate_options import ROLES


PARTICIPATION_LABELS = {
    ParticipationState.PENDING: ("Waiting for a reply", "The organizer will review your request. A place is assigned when they accept it."),
    ParticipationState.ACCEPTED: ("On the team", "Your place is confirmed."),
    ParticipationState.REJECTED: ("Request declined", "The organizer declined this request."),
    ParticipationState.CANCELLED: ("Request cancelled", "This request was withdrawn or the listing changed."),
    ParticipationState.LEFT: ("Left team", "Your place was released."),
    ParticipationState.ENDED: ("Team archived", "The organizer archived the listing and the team ended."),
}


def participation_row(entry):
    label, explanation = PARTICIPATION_LABELS[entry.status]
    return {"entry": entry, "label": label, "explanation": explanation}


def waiting_requests(accounts):
    return TeamParticipation.objects.filter(status=ParticipationState.PENDING, user_id__in=accounts)


def available_roles(team):
    """Use prefetched active positions. The organizer's place is stored separately."""
    counts = Counter(position.role for position in team.team_positions if not position.occupied)
    return [(role, ROLES[role][0], count) for role, count in counts.items()]
