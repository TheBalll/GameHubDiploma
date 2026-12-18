from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError
from django.http import HttpResponse
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect

from .community_forms import CommunityForm
from .community_models import (
    Community, CommunityComment, CommunityEvent, CommunityGameInterest, CommunityMembership, CommunityPost,
    CommunityPostLike, CommunityReport,
)
from .http_errors import database_busy_response
from .services.community_access import demo_alias, demo_viewer
from .services.community_actions import InvalidInput, StaleSubmission, moderate_content, publish_statistics, remove_content, write_community


class CommunityAdminAccess(admin.ModelAdmin):
    allow_add = False

    def has_module_permission(self, request):
        return demo_viewer(request) and super().has_module_permission(request)

    def has_view_permission(self, request, obj=None):
        return demo_viewer(request) and super().has_view_permission(request, obj)

    def has_change_permission(self, request, obj=None):
        return demo_viewer(request) and super().has_change_permission(request, obj)

    def has_add_permission(self, request):
        return self.allow_add and demo_viewer(request) and super().has_add_permission(request)

    def has_delete_permission(self, request, obj=None):
        return False

    @method_decorator(csrf_protect)
    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        def change():
            return super(CommunityAdminAccess, self).changeform_view(request, object_id, form_url, extra_context)

        if request.method != "POST":
            return change()
        if not demo_viewer(request) or not (
            self.has_change_permission(request) if object_id is not None else self.has_add_permission(request)
        ):
            raise PermissionDenied
        try:
            return write_community(change)
        except StaleSubmission as error:
            return HttpResponse(str(error), status=409, content_type="text/plain")
        except (InvalidInput, ValidationError) as error:
            text = "; ".join(error.messages) if isinstance(error, ValidationError) else str(error)
            return HttpResponse(text, status=400, content_type="text/plain")
        except OperationalError as error:
            return database_busy_response(error, message="Community moderation is busy. Please try again.")


@admin.register(Community)
class CommunityAdmin(CommunityAdminAccess):
    allow_add = True
    form = CommunityForm
    fields = (*CommunityForm.Meta.fields, "created_at", "statistics_published_at")
    list_display = ("name", "city_theme", "country_code", "is_active", "statistics_published_at")
    list_filter = ("is_active", "country_code", "city_theme")
    search_fields = ("name", "city_theme", "slug")
    readonly_fields = ("created_at", "statistics_published_at")
    actions = ("publish_snapshot",)

    def get_fields(self, request, obj=None):
        if obj and obj.game_id:
            return ("game", *(key for key in self.fields if key not in {"city_theme", "country_code"}))
        return self.fields

    def get_readonly_fields(self, request, obj=None):
        return (*self.readonly_fields, "game") if obj and obj.game_id else self.readonly_fields

    def has_publish_permission(self, request):
        return self.has_change_permission(request) and request.user.has_perm("games.publish_community_statistics")

    def lookup_allowed(self, lookup, value, request):
        return lookup.split("__")[0] in {"is_active", "country_code", "city_theme"}

    @admin.action(permissions=["publish"], description="Publish a community statistics snapshot")
    def publish_snapshot(self, request, queryset):
        ids = list(queryset.values_list("pk", flat=True)[:2])
        if len(ids) != 1:
            self.message_user(request, "Select one community to publish.", level=messages.ERROR)
            return
        try:
            write_community(lambda: publish_statistics(Community.objects.get(pk=ids[0])))
        except (InvalidInput, StaleSubmission) as error:
            self.message_user(request, str(error), level=messages.ERROR)
        except OperationalError as error:
            return database_busy_response(error, message="Community statistics are busy. Please try again.")
        else:
            self.message_user(request, "The community statistics snapshot was published.", level=messages.SUCCESS)


class ModerationAdminForm(forms.ModelForm):
    revision = forms.DateTimeField(widget=forms.HiddenInput, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial["revision"] = self.instance.updated_at.isoformat()


class ContentAdmin(CommunityAdminAccess):
    form = ModerationAdminForm
    list_filter = ("moderation_status",)
    ordering = ("-created_at", "-pk")
    actions = None

    def lookup_allowed(self, lookup, value, request):
        return lookup in {"moderation_status__exact", "event_status__exact", "category__exact",
                          "community__id__exact", "community__isnull"}

    @admin.display(description="Submitted by")
    def author_alias(self, obj):
        return demo_alias(obj.organizer_id if isinstance(obj, CommunityEvent) else obj.author_id)

    def save_model(self, request, obj, form, change):
        if not change:
            raise PermissionDenied
        moderate_content(
            obj, request.user, form.cleaned_data["moderation_status"], form.cleaned_data["revision"],
            event_state=form.cleaned_data.get("event_status"),
        )


@admin.register(CommunityPost)
class PostAdmin(ContentAdmin):
    fields = ("community", "author_alias", "game", "title", "category", "content", "created_at", "updated_at", "removed_at",
              "moderation_status", "revision")
    readonly_fields = fields[:-2]
    list_display = ("title", "community", "category", "moderation_status", "created_at", "removed_at")
    list_filter = (*ContentAdmin.list_filter, "category", "community")
    search_fields = ("title", "content", "community__name")
    list_select_related = ("community",)


@admin.register(CommunityComment)
class CommentAdmin(ContentAdmin):
    fields = ("post", "author_alias", "content", "created_at", "updated_at", "removed_at", "moderation_status", "revision")
    readonly_fields = fields[:-2]
    list_display = ("parent_title", "moderation_status", "created_at", "removed_at")
    search_fields = ("content", "post__title", "post__community__name")
    list_select_related = ("post",)

    @admin.display(description="Post")
    def parent_title(self, obj):
        return obj.post.title


@admin.register(CommunityEvent)
class EventAdmin(ContentAdmin):
    fields = ("community", "author_alias", "game", "title", "description", "category", "scheduled_at", "age_category",
              "supervision", "created_at", "updated_at", "removed_at", "moderation_status", "event_status", "revision")
    readonly_fields = fields[:-3]
    list_display = ("title", "community", "category", "scheduled_at", "event_status", "moderation_status", "removed_at")
    list_filter = (*ContentAdmin.list_filter, "event_status", "category", "community")
    search_fields = ("title", "description", "community__name", "game__title")
    list_select_related = ("community", "game")


@admin.register(CommunityReport)
class ReportAdmin(CommunityAdminAccess):
    fields = ("target_label", "category", "created_at", "status")
    readonly_fields = fields[:-1]
    list_display = ("target_label", "category", "status", "created_at")
    list_filter = ("category", "status")
    search_fields = ("post__title", "comment__post__title", "event__title")
    list_select_related = ("post", "comment__post", "event")
    actions = None

    def get_queryset(self, request):
        return super().get_queryset(request).exclude(post__author=request.user.pk).exclude(
            comment__author=request.user.pk,
        ).exclude(event__organizer=request.user.pk)

    def lookup_allowed(self, lookup, value, request):
        return lookup.split("__")[0] in {"category", "status"}

    @admin.display(description="Reported content")
    def target_label(self, obj):
        if obj.post_id:
            return obj.post.title
        if obj.comment_id:
            return f"Comment on {obj.comment.post.title}"
        return obj.event.title

    def save_model(self, request, obj, form, change):
        if not change:
            raise PermissionDenied
        if obj.status == CommunityReport.State.UPHELD:
            remove_content(obj.post or obj.comment or obj.event)
        obj.save(update_fields=["status"])


@admin.register(CommunityMembership, CommunityGameInterest, CommunityPostLike)
class PrivateParticipationAdmin(CommunityAdminAccess):
    """Keep row-level participation out of the admin UI and related exports."""

    def has_module_permission(self, request):
        return False

    def has_view_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False
