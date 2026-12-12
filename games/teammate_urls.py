from django.urls import path

from . import teammate_views as views


app_name = "teammates"
urlpatterns = [
    path("", views.discover, name="discover"),
    path("my-games/", views.discover, {"mine": True}, name="my_games"),
    path("my-teams/", views.my_teams, name="my_teams"),
    path("my-listings/", views.my_listings, name="my_listings"),
    path("create/", views.editor, name="create"),
    path("related/game/<int:object_id>/", views.related_cards, {"scope": "game"}, name="related_game"),
    path("related/community/<int:object_id>/", views.related_cards, {"scope": "community"}, name="related_community"),
    path("<int:team_id>/", views.detail, name="detail"),
    path("<int:team_id>/edit/", views.editor, name="edit"),
    path("<int:team_id>/manage/<slug:action>/", views.manage_listing, name="manage"),
    path("<int:team_id>/requests/", views.request_role, name="request_role"),
    path("<int:team_id>/requests/<int:participation_id>/<slug:action>/", views.participation_action,
         name="participation_action"),
]
