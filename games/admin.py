from django import forms
from django.contrib import admin
from django.db import OperationalError
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect

from .models import CompatibilityReport, Game, Review, LibraryEntry, FriendRequest
from .http_errors import database_busy_response
from .services.catalog_identity import CatalogConflict, validate_admin_catalog_ids, write_catalog
from .services.compatibility_access import (
    demo_viewer, invalidate_changed_friendship, invalidate_deleted_friendships, write_friendship,
)
from . import community_admin, teammate_admin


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

    @method_decorator(csrf_protect)
    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        changeform = super().changeform_view
        if request.method == "POST" and object_id:
            try:
                return write_friendship(lambda: changeform(request, object_id, form_url, extra_context))
            except OperationalError as error:
                return database_busy_response(error, message="Friendship settings are busy. Please try again.")
        return changeform(request, object_id, form_url, extra_context)

    def save_model(self, request, obj, form, change):
        if change and {"sender", "receiver", "status"}.intersection(form.changed_data):
            invalidate_changed_friendship(FriendRequest.objects.get(pk=obj.pk))
        super().save_model(request, obj, form, change)

    @method_decorator(csrf_protect)
    def delete_view(self, request, object_id, extra_context=None):
        delete = super().delete_view
        if request.method == "POST":
            try:
                return write_friendship(lambda: delete(request, object_id, extra_context))
            except OperationalError as error:
                return database_busy_response(error, message="Friendship settings are busy. Please try again.")
        return delete(request, object_id, extra_context)

    def delete_model(self, request, obj):
        invalidate_changed_friendship(obj)
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        delete_queryset = super().delete_queryset

        def delete():
            invalidate_deleted_friendships(queryset)
            delete_queryset(request, queryset)

        write_friendship(delete)


@admin.register(CompatibilityReport)
class CompatibilityReportAdmin(admin.ModelAdmin):
    list_display = ("category", "status", "created_at")
    list_filter = ("category", "status")
    readonly_fields = ("reporter", "reported", "category", "created_at")

    def has_view_permission(self, request, obj=None):
        return demo_viewer(request) and super().has_view_permission(request, obj)

    def has_change_permission(self, request, obj=None):
        return demo_viewer(request) and super().has_change_permission(request, obj)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
