from django.urls import path
from django.views.decorators.http import require_GET, require_POST

from . import community_views as views


def read(view):
    return views.protected(require_GET(view))


def write(view):
    return views.protected(require_POST(view))


app_name = "community"
urlpatterns = [
    path("", read(views.catalog), name="catalog"),
    path("game/<int:igdb_id>/", read(views.by_game), name="by_game"),
    path("contributions/", read(views.contributions), name="contributions"),
    path("contributions/<str:kind>/<int:object_id>/remove/", write(views.remove_own), name="remove_own"),
    path("events/", read(views.events), name="all_events"),
    path("c/<slug:slug>/", read(views.detail), name="detail"),
    path("c/<slug:slug>/interests/", read(views.interests), name="interests"),
    path("c/<slug:slug>/games/<int:game_id>/<str:action>/", write(views.game_action), name="game_action"),
    path("c/<slug:slug>/discussions/", read(views.discussions), name="discussions"),
    path("c/<slug:slug>/discussions/<int:post_id>/", read(views.discussion), name="discussion"),
    path("c/<slug:slug>/discussions/<int:post_id>/edit/", read(views.edit_content), name="edit_post"),
    path("c/<slug:slug>/discussions/<int:post_id>/actions/<str:action>/", write(views.post_action), name="post_action"),
    path("c/<slug:slug>/discussions/<int:post_id>/comments/<int:comment_id>/edit/", read(views.edit_content), name="edit_comment"),
    path("c/<slug:slug>/discussions/<int:post_id>/comments/<int:comment_id>/actions/<str:action>/", write(views.comment_action), name="comment_action"),
    path("c/<slug:slug>/events/", read(views.events), name="events"),
    path("c/<slug:slug>/events/<int:event_id>/", read(views.event_detail), name="event_detail"),
    path("c/<slug:slug>/events/<int:event_id>/report/", write(views.report_event), name="report_event"),
    path("c/<slug:slug>/actions/<str:action>/", write(views.community_action), name="community_action"),
]
