from django.urls import path

from . import teammate_views as views


app_name = "teammates"
urlpatterns = [
    path("", views.discover, name="discover"),
    path("my-games/", views.discover, {"mine": True}, name="my_games"),
    path("my-listings/", views.my_listings, name="my_listings"),
    path("create/", views.editor, name="create"),
    path("<int:team_id>/", views.detail, name="detail"),
    path("<int:team_id>/edit/", views.editor, name="edit"),
    path("<int:team_id>/manage/<slug:action>/", views.manage_listing, name="manage"),
]
