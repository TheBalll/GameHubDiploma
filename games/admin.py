from django import forms
from django.contrib import admin
from django.db import OperationalError
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect

from .models import Game, Review, LibraryEntry, FriendRequest
from .http_errors import database_busy_response
from .services.catalog_identity import CatalogConflict, validate_admin_catalog_ids, write_catalog


class GameAdminForm(forms.ModelForm):
    identity_fields = ("igdb_id", "steam_id")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk is not None:
            for name in self.identity_fields:
                if name in self.fields:
                    self.fields[name].show_hidden_initial = True

    def clean(self):
        cleaned = super().clean()
        if any(name not in cleaned for name in self.identity_fields):
            return cleaned

        current_ids = tuple(getattr(self.instance, name) for name in self.identity_fields)
        submitted_ids = tuple(cleaned[name] for name in self.identity_fields)
        for name, current, submitted in zip(self.identity_fields, current_ids, submitted_ids, strict=True):
            field = self[name]
            if field.field.show_hidden_initial and field.html_initial_name in self.data and current != submitted:
                initial = field.field.clean(self.data[field.html_initial_name])
                if initial != current:
                    self.add_error(name, "This identifier changed since the form was opened. Reload and try again.")
        if not self.errors and (self.instance.pk is None or submitted_ids != current_ids):
            try:
                validate_admin_catalog_ids(*submitted_ids, exclude_pk=self.instance.pk)
            except CatalogConflict as error:
                raise forms.ValidationError(str(error)) from error
        return cleaned


class CatalogWriteAdmin(admin.ModelAdmin):
    @method_decorator(csrf_protect)
    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        changeform = super().changeform_view
        if request.method == "POST":
            # Lock before Django reloads the record and validates the bound form.
            try:
                return write_catalog(lambda: changeform(request, object_id, form_url, extra_context))
            except OperationalError as error:
                return database_busy_response(error, message="The catalog is busy right now. Please try again.")
        return changeform(request, object_id, form_url, extra_context)


@admin.register(Game)
class GameAdmin(CatalogWriteAdmin):
    form = GameAdminForm


admin.site.register(Review, CatalogWriteAdmin)
admin.site.register(LibraryEntry)


@admin.register(FriendRequest)
class FriendRequestAdmin(admin.ModelAdmin):
    list_display = (
        "sender",
        "receiver",
        "status",
        "created_at",
    )

    list_filter = (
        "status",
        "created_at",
    )

    search_fields = (
        "sender__username",
        "receiver__username",
    )

    readonly_fields = (
        "created_at",
    )
