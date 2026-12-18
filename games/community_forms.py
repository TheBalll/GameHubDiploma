import re
import unicodedata

from django import forms
from django.core.exceptions import ValidationError

from .community_models import Community, CommunityComment, CommunityEvent, CommunityPost, CommunityReport


CONTACT = re.compile(
    r"(?i)(?:https?\s*[:/]|www\s*\.|@[^\s]+|\b(?:discord\.gg|t\.me|bit\.ly)\b"
    r"|\b[\w-]+\.(?:com|net|org|io|bg|gg|me|gov|edu|info|dev|app)\b"
    r"|\b\d(?:[\s().+-]*\d){6,}\b"
    r"|\b\d+\s+(?:[\w-]+\s+){0,4}(?:street|st|avenue|ave|road|rd|boulevard|blvd)\b"
    r"|\b(?:meet\s+me|dm\s+me|message\s+me|call\s+me|my\s+address|send\s+me\s+your)\b"
    r"|\b(?:ул|бул)\.\s*\S+)",
)


def validate_demo_text(value):
    normalized = unicodedata.normalize("NFKC", value)
    if any(unicodedata.category(char).startswith("C") and char not in "\n\t\r" for char in normalized):
        raise ValidationError("Use ordinary text characters.")
    if "<" in normalized or ">" in normalized or CONTACT.search(normalized):
        raise ValidationError("Use gaming discussion text without links, contact details or private meeting instructions.")


class DemoTextForm(forms.ModelForm):
    text_fields = ()

    def clean(self):
        cleaned = super().clean()
        for field in self.text_fields:
            if value := cleaned.get(field):
                try:
                    validate_demo_text(value)
                except ValidationError as error:
                    self.add_error(field, error)
        return cleaned


class CommunityForm(DemoTextForm):
    text_fields = ("name", "city_theme", "description")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for key in ("city_theme", "country_code"):
            if self.instance.game_id:
                self.fields.pop(key, None)
            elif key in self.fields:
                self.fields[key].required = True

    class Meta:
        model = Community
        fields = ["name", "slug", "city_theme", "country_code", "description", "cover_asset", "is_active"]


class PostForm(DemoTextForm):
    game_id = forms.IntegerField(
        required=False, min_value=1, max_value=2**63 - 1, label="Linked catalog game",
        widget=forms.Select(attrs={"data-starter-game": ""}),
    )
    text_fields = ("title", "content")

    def __init__(self, *args, games=(), **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields.pop("game_id")
        else:
            self.fields["game_id"].widget.choices = [
                ("", "No linked game"), *((game.pk, game.title) for game in games),
            ]

    class Meta:
        model = CommunityPost
        fields = ["title", "category", "content"]
        widgets = {
            "title": forms.TextInput(attrs={"data-starter-title": ""}),
            "category": forms.Select(attrs={"data-starter-category": ""}),
            "content": forms.Textarea(attrs={"rows": 4, "data-starter-content": ""}),
        }


class CommentForm(DemoTextForm):
    text_fields = ("content",)

    class Meta:
        model = CommunityComment
        fields = ["content"]
        widgets = {"content": forms.Textarea(attrs={"rows": 3})}


class EventForm(DemoTextForm):
    game_id = forms.IntegerField(
        required=False, min_value=1, max_value=2**63 - 1, label="Catalog game ID (optional)",
        widget=forms.NumberInput(attrs={"list": "community-event-games"}),
        help_text="Choose a suggested catalog game or enter a catalog ID.",
    )
    text_fields = ("title", "description")

    class Meta:
        model = CommunityEvent
        fields = ["title", "category", "scheduled_at", "age_category", "supervision", "description"]
        widgets = {
            "scheduled_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
            "description": forms.Textarea(attrs={"rows": 4}),
        }


class ReportForm(forms.Form):
    category = forms.ChoiceField(choices=CommunityReport.Category.choices, label="Reason")


