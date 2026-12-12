from django import forms
from django.forms import BaseFormSet, formset_factory

from .community_forms import validate_demo_text
from .community_models import Community, CommunityReport
from .services.community_catalog import canonical_games, eligible_games
from .services.teammate_actions import ListingDraft
from .teammate_options import MAX_TEAM_SIZE, ROLE_CHOICES, GameMode, Playstyle, TeamObjective


SORTED_ROLES = sorted(ROLE_CHOICES, key=lambda role: role[1])


def preference(label, choices):
    return forms.ChoiceField(label=label, required=False, choices=[("", "No preference"), *choices],
                             error_messages={"invalid_choice": "Choose an option from the list or skip this question."})


class FitPreferences(forms.Form):
    playstyle = preference("How do you like to play?", [
        (Playstyle.CASUAL, "Casual games for fun"), (Playstyle.COMPETITIVE, "Competitive matches"),
        (Playstyle.STRATEGIC, "Planning and strategy"), (Playstyle.CREATIVE, "Building and creating"),
        (Playstyle.EXPLORATION, "Exploration and discovery"), (Playstyle.COOPERATIVE, "Working together"),
        (Playstyle.COMPLETIONIST, "Finishing every task"), (Playstyle.RELAXED, "At a relaxed pace"),
        (Playstyle.EXPERIMENTAL, "Trying new approaches"), (Playstyle.LEARNING, "Learning as I play"),
    ])
    mode = preference("What type of game session do you prefer?", GameMode.choices)
    role = preference("What do you enjoy doing?", SORTED_ROLES)
    role.widget.attrs["data-role-select"] = ""
    objective = preference("What would you like to achieve?", TeamObjective.choices)

    def __init__(self, data):
        super().__init__(data, prefix="fit")

    def parameters(self):
        if not self.is_valid():
            return {}
        answers = {self.add_prefix(key): value for key, value in self.cleaned_data.items() if value}
        if not answers and self.data.get("compare") == "1":
            return {"compare": "1"}
        return answers


class TeamEditorForm(forms.Form):
    game_id = forms.TypedChoiceField(label="Game", coerce=int)
    objective = forms.ChoiceField(label="Team goal", choices=[("", "Choose a goal"), *TeamObjective.choices])
    title = forms.CharField(label="Listing title", max_length=100, validators=[validate_demo_text],
                            widget=forms.TextInput(attrs={"placeholder": "e.g. First Shift Crew"}))
    description = forms.CharField(max_length=1500, validators=[validate_demo_text], widget=forms.Textarea(attrs={"rows": 4}),
                                  help_text="Describe what the team will do in the game. Keep contact details and links out of the listing.")
    mode = forms.ChoiceField(label="Game mode", choices=GameMode.choices,
                             help_text="Choose the session format for this demo team.")
    playstyle = forms.ChoiceField(choices=Playstyle.choices)
    owner_role = forms.ChoiceField(label="Organizer role", choices=SORTED_ROLES,
                                   widget=forms.Select(attrs={"data-role-select": ""}))
    community_id = forms.TypedChoiceField(label="Community topic", coerce=int, empty_value=None, required=False,
                                          help_text="Optionally link this team to a demo community topic.")
    submission_id = forms.UUIDField(widget=forms.HiddenInput, required=False)
    revision = forms.DateTimeField(widget=forms.HiddenInput, required=False)

    def __init__(self, data=None, *, team=None, game_locked=False, initial=None):
        super().__init__(data, initial=initial)
        self.team = team
        catalog = canonical_games(eligible_games().order_by("title", "pk"))
        self.games = {game.pk: game for game, _ in catalog.values()}
        if team:
            self.games[team.game_id] = team.game
        self.fields["game_id"].choices = [("", "Choose a game"), *(
            (game.pk, game.title) for game in sorted(self.games.values(), key=lambda item: (item.title.casefold(), item.pk))
        )]
        self.fields["game_id"].disabled = game_locked
        communities = Community.objects.filter(is_active=True).order_by("name", "pk")
        self.fields["community_id"].choices = [("", "No community"), *communities.values_list("pk", "name")]
        self.fields["revision"].required = team is not None
        self.fields["submission_id"].required = team is None

    def draft(self):
        fields = ListingDraft.__dataclass_fields__
        return ListingDraft(**{field: self.cleaned_data[field] for field in fields})


class PositionForm(forms.Form):
    role = forms.ChoiceField(choices=[("", "Choose a role"), *SORTED_ROLES],
                              widget=forms.Select(attrs={"data-role-select": ""}))
    count = forms.IntegerField(label="Places", min_value=1, max_value=MAX_TEAM_SIZE - 1)


class BasePositionFormSet(BaseFormSet):
    default_error_messages = {
        "too_few_forms": "Add at least one teammate role.",
        "too_many_forms": "Use at most %(num)d role rows.",
        "missing_management_form": "The roles could not be read. Reload the form and add them again.",
    }

    def clean(self):
        super().clean()
        if any(self.errors):
            return
        roles = {}
        for form in self.forms:
            data = form.cleaned_data
            if not data or data.get("DELETE"):
                continue
            role = data["role"]
            if role in roles:
                form.add_error("role", "This role already has a row. Change the number of places there.")
                continue
            roles[role] = data["count"]
        if sum(roles.values()) >= MAX_TEAM_SIZE:
            raise forms.ValidationError(f"Use at most {MAX_TEAM_SIZE - 1} teammate places. The organizer has a separate place.")
        self.role_counts = roles


PositionForms = formset_factory(PositionForm, formset=BasePositionFormSet, extra=0, min_num=1, validate_min=True,
                                max_num=MAX_TEAM_SIZE - 1, validate_max=True, absolute_max=MAX_TEAM_SIZE - 1,
                                can_delete=True)


class ListingRevisionForm(forms.Form):
    revision = forms.DateTimeField(widget=forms.HiddenInput)


class TeamReportForm(ListingRevisionForm):
    category = forms.ChoiceField(label="Reason", choices=[("", "Choose a reason"), *CommunityReport.Category.choices])


class ParticipationRequestForm(ListingRevisionForm):
    role = forms.ChoiceField(label="Available role", choices=SORTED_ROLES)
    submission_id = forms.UUIDField(widget=forms.HiddenInput)
