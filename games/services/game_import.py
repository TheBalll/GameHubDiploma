
import re

from django.utils import timezone

from games.models import Game
from games.services.catalog_identity import (
    CatalogConflict, catalog_alias_evidence, find_igdb_catalog_game, find_steam_catalog_game, igdb_catalog_candidates,
    persist_igdb_catalog_game, resolve_igdb_catalog_game, unidentified_catalog_titles, write_catalog,
)
from games.services.igdb import get_game_by_id, igdb_cover_url, igdb_release_year
from games.services.metadata_enrichment import save_imported_metadata
from games.services.steam import get_steam_game_by_id
from games.services.steam_igdb_mapping import _is_positive_id
from games.services.steam_products import NON_GAME_TYPES, Source, normalize_product_type, remember_store_product


def fetch_igdb_game_defaults(igdb_id):
    """Fetch catalog values and retain recommendation metadata from the same response."""
    started_at = timezone.now()
    data = get_game_by_id(igdb_id)
    if data is None:
        return None
    if not isinstance(data, dict) or type(data.get("id")) is not int or data["id"] != igdb_id:
        raise ValueError("IGDB returned an unexpected game identity.")
    defaults = igdb_game_defaults(data)
    save_imported_metadata([data], started_at)
    return defaults


def igdb_game_defaults(data, *, batch=False):
    title = data.get("name")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("IGDB returned a game without a name.")

    raw_genres = data.get("genres")
    raw_genres = raw_genres if isinstance(raw_genres, list) else []
    genres = [
        genre["name"].strip() for genre in raw_genres
        if isinstance(genre, dict) and isinstance(genre.get("name"), str) and genre["name"].strip()
    ]
    genre_text = ", ".join(genres) or ("" if batch else "Unknown")

    developers = []
    companies = data.get("involved_companies")
    if isinstance(companies, list):
        for involvement in companies:
            if isinstance(involvement, dict) and involvement.get("developer"):
                company = involvement.get("company")
                name = company.get("name") if isinstance(company, dict) else None
                if isinstance(name, str) and name.strip():
                    developers.append(name.strip())

    cover = data.get("cover")
    image_id = cover.get("image_id") if isinstance(cover, dict) else None
    description = data.get("summary")
    developer = ", ".join(developers) if batch else (developers[0] if developers else "Unknown")
    return {
        "title": title.strip()[:200],
        "description": description if isinstance(description, str) and description.strip()
        else ("" if batch else "No description available."),
        "genre": genre_text[:100],
        "release_year": igdb_release_year(data.get("first_release_date")) or 0,
        "developer": developer[:150],
        "background_image": igdb_cover_url(image_id) or "",
    }


def import_game_from_igdb(igdb_id):
    if not _is_positive_id(igdb_id):
        raise ValueError("Invalid IGDB game ID.")
    game = find_igdb_catalog_game(igdb_id)
    if game and game.igdb_id is not None:
        return game, False
    if game:
        result = write_catalog(lambda: persist_igdb_catalog_game(igdb_id, None))
        if result[0] is not None:
            return result
    defaults = fetch_igdb_game_defaults(igdb_id)
    return write_catalog(lambda: persist_igdb_catalog_game(igdb_id, defaults))


def import_igdb_batch(defaults_by_id):
    """Resolve and write a page of already fetched IGDB games."""
    def save():
        now = timezone.now()
        candidates = igdb_catalog_candidates(defaults_by_id, now=now)
        evidence = catalog_alias_evidence(candidates, now=now)
        unidentified_titles = None
        created, linked, accepted, conflicts = [], [], set(), {}
        for igdb_id, fields in defaults_by_id.items():
            try:
                game = resolve_igdb_catalog_game(igdb_id, candidates, now=now, evidence=evidence)
            except CatalogConflict as error:
                conflicts[igdb_id] = str(error)
                continue
            if game is None:
                if unidentified_titles is None:
                    unidentified_titles = unidentified_catalog_titles(fields["title"] for fields in defaults_by_id.values())
                if fields["title"].casefold() in unidentified_titles:
                    conflicts[igdb_id] = "An unidentified record has this title."
                    continue
                created.append(Game(igdb_id=igdb_id, **fields))
            elif game.igdb_id is None:
                game.igdb_id = igdb_id
                linked.append(game)
            accepted.add(igdb_id)
        if created:
            Game.objects.bulk_create(created)
        if linked:
            Game.objects.bulk_update(linked, ["igdb_id"])
        return len(created), len(linked), accepted, conflicts

    return write_catalog(save) if defaults_by_id else (0, 0, set(), {})


def import_game_from_steam(steam_id):
    if not _is_positive_id(steam_id):
        raise ValueError("Invalid Steam game ID.")
    game, _ = find_steam_catalog_game(steam_id)
    if game and game.steam_id == steam_id:
        return game, False

    def save(defaults=None, *, store_data=None, started_at=None):
        store_type = None
        if store_data is not None:
            try:
                store_type = normalize_product_type(store_data.get("type"), Source.STORE)
                remember_store_product(steam_id, store_data, started_at)
            except ValueError:
                # A missing type does not prevent importing a valid Steam product.
                pass
        game, igdb_id = find_steam_catalog_game(steam_id)
        if igdb_id is not None and store_type in NON_GAME_TYPES:
            raise CatalogConflict(f"Steam Store reports a separate product for Steam AppID {steam_id}.")
        if game is None:
            if defaults is None:
                return None, False
            return Game.objects.get_or_create(steam_id=steam_id, defaults=dict(defaults, igdb_id=igdb_id))
        if game.steam_id is None:
            game.steam_id = steam_id
            game.save(update_fields=["steam_id"])
        return game, False

    if game is not None:
        result = write_catalog(save)
        if result[0] is not None:
            return result

    started_at = timezone.now()
    data = get_steam_game_by_id(steam_id)
    if data is None:
        return write_catalog(save)
    if not isinstance(data, dict) or type(data.get("steam_appid")) is not int or data["steam_appid"] != steam_id:
        raise ValueError("Steam returned an unexpected AppID.")

    defaults = _steam_game_defaults(data)
    return write_catalog(lambda: save(defaults, store_data=data, started_at=started_at))


def _steam_game_defaults(data):
    title = data.get("name")
    title = title.strip()[:200] if isinstance(title, str) and title.strip() else "Unknown"

    raw_genres = data.get("genres")
    raw_genres = raw_genres if isinstance(raw_genres, list) else []
    genres = [
        genre["description"].strip() for genre in raw_genres
        if isinstance(genre, dict) and isinstance(genre.get("description"), str) and genre["description"].strip()
    ]
    genre_text = ", ".join(genres)[:100] or "Unknown"

    developers = data.get("developers")
    developers = developers if isinstance(developers, list) else []
    developer = next((name.strip()[:150] for name in developers if isinstance(name, str) and name.strip()), "Unknown")

    release_year = 0
    release_data = data.get("release_date")
    if isinstance(release_data, dict) and not release_data.get("coming_soon"):
        release_text = release_data.get("date")
        if isinstance(release_text, str) and (match := re.search(r"\b(?:19|20)\d{2}\b", release_text)):
            release_year = int(match.group())

    description = data.get("short_description")
    if not isinstance(description, str) or not description.strip():
        description = "No description available."
    image = data.get("header_image")
    image = image[:500] if isinstance(image, str) else ""

    return {
        "title": title, "description": description, "genre": genre_text,
        "release_year": release_year, "developer": developer, "background_image": image,
    }
