from django.urls import path

from . import teammate_views as views


app_name = "teammates"
urlpatterns = [
    path("", views.discover, name="discover"),
    path("my-games/", views.discover, {"mine": True}, name="my_games"),
    path("<int:team_id>/", views.detail, name="detail"),
]
