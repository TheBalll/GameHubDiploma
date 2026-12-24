"""Build user-specific library cards without importing games or contacting Steam."""
from django.urls import reverse

from games.models import LibraryEntry, SteamAccount, SteamOwnedGame
from .community_access import demo_runtime, demo_viewer, visible_game_cover
from .game_communities import steam_community_url
from .community_preview import group_targets
from .library_matching import library_matches
from .steam_products import load_steam_products, product_type_label


def steam_card_links(request, entry, product):
    return {
        "community_url": steam_community_url(request, entry, product),
        "product_type_label": product_type_label(product),
    }


def library_payload(request):
    library_entries = list(
        LibraryEntry.objects
        .filter(user=request.user)
        .select_related("game")
        .order_by("game__title", "pk")
    )

    steam_entries = list(
        SteamOwnedGame.objects
        .filter(steam_account__user=request.user)
        .select_related("game")
        .order_by("steam_app_id")
    )
    products = load_steam_products(
        {entry.steam_app_id for entry in steam_entries} | {entry.game.steam_id for entry in library_entries}
    )

    steam_account = (
        SteamAccount.objects
        .filter(user=request.user)
        .only("last_synced_at")
        .first()
    )

    if not steam_account:
        missing_steam_playtime = "Not connected"
    elif not steam_account.last_synced_at:
        missing_steam_playtime = "Not synced"
    else:
        missing_steam_playtime = "Not in Steam Library"

    games = []

    gamehub_games_by_id = {}
    demo_access = demo_viewer(request)

    targets = group_targets(request, [entry.game_id for entry in library_entries])
    # Build the GameHub library
    for entry in library_entries:

        if entry.game_id in gamehub_games_by_id:
            continue

        game_data = {
            "id": entry.game_id,
            "title": entry.game.title,
            "genre": entry.game.genre or "Unknown",
            "image": visible_game_cover(entry.game.background_image, demo_access) or "",

            "status": entry.status,
            "status_display": entry.get_status_display(),
            "added_at": entry.added_at,

            "playtime_minutes": None,
            "playtime_hours": None,
            "playtime_display": missing_steam_playtime,

            "is_on_steam": False,
            "product_type_label": product_type_label(products.get(entry.game.steam_id)),

            "community_url": (reverse("game_group", args=[targets[entry.game_id].pk])
                              if entry.game_id in targets else None),
            "details_url": reverse(
                "game_detail",
                kwargs={"game_id": entry.game_id}
            ),

            "edit_url": reverse(
                "edit_library_entry",
                kwargs={"game_id": entry.game_id}
            ),

            "remove_url": reverse(
                "remove_from_library",
                kwargs={"game_id": entry.game_id}
            ),

            "steam_url": None,
        }

        gamehub_games_by_id[entry.game_id] = game_data

        games.append(game_data)

    steam_catalog_games, steam_matches = library_matches(library_entries, steam_entries, products)
    offline = bool(demo_access and demo_runtime(request).complete)

    # Merge Steam games with existing GameHub entries
    for steam_entry in steam_entries:

        product = products.get(steam_entry.steam_app_id)
        # Generate the Steam store URL
        steam_url = None if offline else (
            f"https://store.steampowered.com/"
            f"app/{steam_entry.steam_app_id}/"
        )

        # Generate the Steam cover URL
        steam_image = "" if offline else (
            "https://shared.fastly.steamstatic.com/"
            f"store_item_assets/steam/apps/{steam_entry.steam_app_id}/"
            "library_600x900.jpg"
        )

        steam_data = {
            "steam_name": steam_entry.name,
            **steam_card_links(request, steam_entry, product),
            "is_on_steam": True,
            "steam_app_id": steam_entry.steam_app_id,
            "playtime_minutes": steam_entry.playtime_minutes,
            "playtime_hours": steam_entry.playtime_hours,
            "playtime_display": steam_entry.playtime_display,
            "steam_url": steam_url,
        }

        game_data = gamehub_games_by_id.get(steam_matches.get(steam_entry.steam_app_id))

        # Update an existing card instead of creating a duplicate
        if game_data:
            game_data.update(steam_data, image=game_data["image"] or steam_image)
            continue

        # Create a separate card only when no GameHub entry matches
        catalog_game = steam_catalog_games[steam_entry.steam_app_id]

        if catalog_game:
            title = catalog_game.title
            genre = catalog_game.genre or "Unknown"
            image = visible_game_cover(catalog_game.background_image, demo_access) or steam_image

            details_url = reverse(
                "game_detail",
                kwargs={"game_id": catalog_game.id}
            )
        else:
            title = steam_entry.name
            genre = "Steam Game"
            image = steam_image
            details_url = None

        games.append({
            "id": f"steam-{steam_entry.steam_app_id}",

            "title": title,
            "genre": genre,
            "image": image,

            "status": None,
            "status_display": "Not Added",
            "added_at": None,

            "add_to_library_url": reverse(
                "add_steam_game_to_library",
                kwargs={"steam_id": steam_entry.steam_app_id}
            ),

            "details_url": details_url,
            "edit_url": None,
            "remove_url": None,

            **steam_data,
        })

    # Sort all games alphabetically
    games.sort(
        key=lambda game: game["title"].casefold()
    )

    return {
        "games": games,
        "status_choices": [
            {"value": value, "label": label} for value, label in LibraryEntry.STATUS_CHOICES
        ],
    }
