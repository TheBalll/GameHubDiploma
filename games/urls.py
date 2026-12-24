from django.urls import path
from . import views
from . import steam_views
from . import recommendation_views
from . import upcoming_views
from . import compatibility_views, game_group_views


urlpatterns = [
    path("settings/events/", game_group_views.event_preferences, name="event_preferences"),
    path("game-communities/<int:game_id>/art/", game_group_views.group_art, name="group_art"),
    path("game-communities/steam/<int:steam_id>/", game_group_views.external, name="steam_group"),
    path("game-communities/igdb/<int:igdb_id>/", game_group_views.external, name="external_group"),
    path("game-communities/suggestions/", game_group_views.suggestion_choice, name="suggestion_choice"),
    path("game-communities/", game_group_views.groups, name="game_groups"),
    path("game-communities/<int:game_id>/", game_group_views.group, name="game_group"),
    path('', views.home, name='home'),
    path('upcoming/', upcoming_views.upcoming, name='upcoming'),
    path('upcoming/data/', upcoming_views.upcoming_data, name='upcoming_data'),
    path(
        'upcoming/igdb/<int:igdb_id>/add/',
        upcoming_views.add_upcoming_igdb_game,
        name='add_upcoming_igdb_game',
    ),
    path('recommendations/data/', recommendation_views.recommendation_data, name='recommendation_data'),
    path('recommendations/igdb/<int:igdb_id>/', recommendation_views.recommended_igdb_details,
         name='recommended_igdb_details'),
    path(
        'recommendations/igdb/<int:igdb_id>/add/',
        recommendation_views.add_recommended_igdb_game,
        name='add_recommended_igdb_game',
    ),

    path('games/', views.games_list, name='games_list'),
    path('games/<int:game_id>/', views.game_detail, name='game_detail'),

    path('register/', views.register, name='register'),
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),

    path(
        'reviews/<int:review_id>/delete/',
        views.delete_review,
        name='delete_review'
    ),

    path('profile/', views.profile, name='profile'),
    path('profile/compatibility-sharing/', compatibility_views.compatibility_settings, name='compatibility_settings'),
    path('settings/', views.account_settings, name='account_settings'),
    path('settings/privacy/', views.privacy_settings, name='privacy_settings'),
    path('profile/edit/', views.edit_profile, name='edit_profile'),
    
    path('library/', views.library, name='library'),
    path('library/data/', views.library_data, name='library_data'),

    path(
        'games/<int:game_id>/add-to-library/',
        views.add_to_library,
        name='add_to_library'
    ),

    path(
        'games/<int:game_id>/remove-from-library/',
        views.remove_from_library,
        name='remove_from_library'
    ),

    path(
        'games/<int:game_id>/edit-library/',
        views.edit_library_entry,
        name='edit_library_entry'
    ),

    path(
        'search-games/',
        views.search_games,
        name='search_games'
    ),

    path(
        'search/',
        views.search_results,
        name='search_results'
    ),

    path('reviews/<int:review_id>/edit/', views.edit_review, name='edit_review'),

    path("users/<int:user_id>/compare-ratings/", views.rating_permission, name="rating_permission"),
    path('users/<int:user_id>/', views.public_profile, name='public_profile'),
    path('compatibility/<int:friend_id>/', compatibility_views.compatibility_details,
         name='compatibility_details'),
    path('compatibility/<int:friend_id>/data/', compatibility_views.compatibility_data,
         name='compatibility_data'),
    path('compatibility/<int:friend_id>/sharing/', compatibility_views.compatibility_change,
         name='compatibility_change'),
   
    path('reviews/<int:review_id>/delete-from-profile/',views.delete_review_from_profile,name='delete_review_from_profile'),
    
    path(
    "games/import-igdb/<int:igdb_id>/",
    views.import_igdb_game,
    name="import_igdb_game"
    ),
    
    path(
    "games/import-steam/<int:steam_id>/",
    views.import_steam_game,
    name="import_steam_game",
    ),
    
    path(
    "friends/send/<int:user_id>/",
    views.send_friend_request,
    name="send_friend_request"
    ),


  path(
    "friends/accept/<int:request_id>/",
    views.accept_friend_request,
    name="accept_friend_request"
  ),

  path(
    "friends/decline/<int:request_id>/",
    views.decline_friend_request,
    name="decline_friend_request"
  ),

  path(
    "friends/requests/",
    views.friend_requests_page,
    name="friend_requests_page"
  ),

   path(
    "friends/find/",
    views.find_friends,
    name="find_friends"
  ),

  path(
    "friends/cancel/<int:request_id>/",
    views.cancel_friend_request,
    name="cancel_friend_request"
  ),

  path(
    "friends/remove/<int:user_id>/",
    views.remove_friend,
    name="remove_friend"
  ),

  path(
    "friends/",
    views.my_friends,
    name="my_friends"
  ),

  # STEAM ACCOUNT CONNECTION

  path(
    "steam/",
    steam_views.steam_settings_page,
    name="steam_settings"
  ),

  path(
    "steam/connect/",
    steam_views.steam_connect,
    name="steam_connect"
  ),

  path(
    "steam/callback/",
    steam_views.steam_callback,
    name="steam_callback"
  ),

  # STEAM LIBRARY SYNCHRONIZATION

  path(
    "steam/sync/",
    steam_views.steam_sync_library,
    name="steam_sync_library"
  ),
  path("steam/sync/status/", steam_views.steam_sync_status, name="steam_sync_status"),
  path("steam/sync/enrich/", steam_views.steam_enrich_library, name="steam_enrich_library"),
  path("steam/sync/settings/", steam_views.steam_sync_settings, name="steam_sync_settings"),
  path("steam/disconnect/", steam_views.steam_disconnect, name="steam_disconnect"),

  # STEAM LIBRARY PAGE

  path(
    "steam/library/",
    steam_views.steam_library_page,
    name="steam_library"
  ),

  path(
    "steam/library/<int:steam_id>/add/",
    views.add_steam_game_to_library,
    name="add_steam_game_to_library"
  ),
]
