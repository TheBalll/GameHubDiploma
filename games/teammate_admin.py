"""Read-only queues with explicit, revision-checked moderation decisions."""

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, re_path, reverse
from django.views.decorators.http import require_http_methods, require_safe

from .community_models import CommunityReport, Moderation
from .services.community_actions import InvalidInput, StaleSubmission
from .services.teammate_access import teammates_demo
from .services.teammate_discovery import card_data, with_cards
from .services.teammate_moderation import can_review, review_item, review_queue
from .teammate_forms import ListingRevisionForm
from .teammate_models import ListingState, TeamListing, TeamReport
from .teammate_views import protected


class ReviewAdmin(admin.ModelAdmin):
    actions = None
    list_per_page = 20
    ordering = ("-created_at", "-pk")
    view_on_site = False

    class Media:
        js = ("games/js/teammates-session.js",)

    def has_module_permission(self, request):
        return self.has_view_permission(request)

    def has_view_permission(self, request, obj=None):
        return bool(teammates_demo(request) and can_review(request.user, self.model, change=False))

    def has_change_permission(self, request, obj=None):
        return bool(teammates_demo(request) and can_review(request.user, self.model, change=True))

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def lookup_allowed(self, lookup, value, request):
        return lookup in {f"{field}__exact" for field in self.list_filter}

    def get_queryset(self, request):
        if not self.has_view_permission(request):
            return self.model.objects.none()
        return review_queue(self.model, request.user, teammates_demo(request))

    def get_urls(self):
        name = f"games_{self.opts.model_name}"

        def guarded(view):
            return protected(self.admin_site.admin_view(view))

        @require_safe
        def queue(request, *, demo):
            if "_popup" in request.GET or "_to_field" in request.GET:
                raise PermissionDenied
            return self.changelist_view(request)

        @require_http_methods(["GET", "HEAD", "POST"])
        def review(request, object_id, *, demo):
            if not self.has_view_permission(request):
                raise PermissionDenied
            return self.review(request, object_id, reverse(f"admin:{name}_changelist"), demo)

        def unavailable(request, **kwargs):
            raise Http404

        return [
            path("", guarded(queue), name=f"{name}_changelist"),
            path("<int:object_id>/change/", guarded(review), name=f"{name}_change"),
            re_path(r"^.*$", guarded(unavailable)),
        ]

    def review(self, request, object_id, queue_url, demo):
        if request.method == "POST":
            if not self.has_change_permission(request):
                raise PermissionDenied
            form = ListingRevisionForm(request.POST)
            if not form.is_valid() or len(request.POST.getlist("decision")) != 1 or len(request.POST.getlist("revision")) != 1:
                return HttpResponse("Choose a decision on the latest review page.", status=400)
            try:
                review_item(request.user, self.model, object_id, request.POST["decision"], form.cleaned_data["revision"])
            except StaleSubmission as error:
                return HttpResponse(str(error), status=409, content_type="text/plain")
            except (InvalidInput, ValidationError):
                return HttpResponse("This decision is unavailable. Check the listing and its current status.", status=400)
            messages.success(request, "Your moderation decision was recorded.")
            return redirect(queue_url)

        report = get_object_or_404(self.get_queryset(request), pk=object_id) if self.model is TeamReport else None
        teams = review_queue(TeamListing, request.user, demo)
        team = get_object_or_404(with_cards(teams), pk=report.team_id if report else object_id)
        outdated = bool(report and report.listing_revision != team.updated_at)
        decisions = []
        if self.has_change_permission(request):
            if report:
                if report.status == CommunityReport.State.PENDING:
                    if not outdated and can_review(request.user, TeamListing, change=True):
                        decisions.append(("upheld", "Uphold report and hide listing"))
                    decisions.append(("dismissed", "Dismiss report"))
            elif team.lifecycle != ListingState.ARCHIVED:
                if team.moderation_status == Moderation.PENDING:
                    decisions.append(("approved", "Approve listing"))
                if team.moderation_status != Moderation.REJECTED:
                    decisions.append(("rejected", "Reject listing"))
        request.current_app = self.admin_site.name
        return render(request, "admin/games/team_review.html", {
            **self.admin_site.each_context(request), "opts": self.opts, "queue_url": queue_url,
            "title": "Review report" if report else "Review listing", "card": card_data(team),
            "report": report, "outdated": outdated, "decisions": decisions,
        })


@admin.register(TeamListing)
class TeamListingAdmin(ReviewAdmin):
    list_display = ("title", "game", "moderation_status", "lifecycle", "updated_at")
    list_filter = ("moderation_status", "lifecycle", "objective")
    search_fields = ("title", "description", "game__title")
    list_select_related = ("game",)


@admin.register(TeamReport)
class TeamReportAdmin(ReviewAdmin):
    list_display = ("category", "status", "version", "created_at")
    list_filter = ("status", "category")
    search_fields = ("team__title", "team__game__title")
    list_select_related = ("team",)

    @admin.display(description="Reported version")
    def version(self, obj):
        return "Current" if obj.listing_revision == obj.team.updated_at else "Earlier version"
