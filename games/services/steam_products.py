import re
from dataclasses import dataclass
from datetime import datetime, timedelta

import requests
from django.conf import settings
from django.core.cache import caches
from django.db.models import Exists, Max, OuterRef, Q
from django.utils import timezone

from games.models import Game, SteamIgdbIdentity, SteamProduct

from .retry_after import retry_after_seconds
from .steam import get_steam_game_by_id
from .steam_igdb_mapping import _is_positive_id


Type = SteamProduct.Type
Source = SteamProduct.Source
NON_GAME_TYPES = {Type.DEMO, Type.SOFTWARE, Type.DLC, Type.OTHER}
FULL_GAME_SOURCES = (Source.CATALOG, Source.CLIENT)
SOURCE_PRIORITY = (Source.STORE, Source.CATALOG, Source.CLIENT)
TYPE_TTL = timedelta(days=30)
UNKNOWN_TTL = timedelta(days=7)
CATALOG_PAGE_SIZE = 20
CATALOG_URL = "https://api.steampowered.com/IStoreService/GetAppList/v1/"
OTHER_SOURCE_TYPES = {"beta", "config", "hardware", "mod", "music", "tool", "video"}


def load_steam_products(app_ids):
    return SteamProduct.objects.in_bulk({app_id for app_id in app_ids if _is_positive_id(app_id)})


def non_game_product_type(product):
    return product.product_type if product and product.product_type in NON_GAME_TYPES else None


def _known_product_evidence(app_id, *, fresh_at=None, **fields):
    if isinstance(app_id, str):
        app_id = OuterRef(app_id)
    products = SteamProduct.objects.filter(pk=app_id, **fields)
    if fresh_at is not None:
        products = products.filter(type_checked_at__gt=fresh_at - TYPE_TTL)
    return Exists(products)


def has_non_game_product(app_id, *, fresh_at=None):
    return _known_product_evidence(app_id, fresh_at=fresh_at, product_type__in=NON_GAME_TYPES)


def has_confirmed_full_game(app_id_field, now):
    return _known_product_evidence(
        app_id_field, fresh_at=now, product_type=Type.GAME, source__in=FULL_GAME_SOURCES, source_type__iexact=Type.GAME,
    )


def only_matched_non_game_products(igdb_id_field):
    conflicting_catalog_game = Game.objects.filter(
        steam_id=OuterRef("steam_app_id"), igdb_id__isnull=False,
    ).exclude(igdb_id=OuterRef("metadata_id"))
    matches = SteamIgdbIdentity.objects.filter(
        metadata_id=OuterRef(igdb_id_field), status=SteamIgdbIdentity.Status.MATCHED,
    ).filter(~Exists(conflicting_catalog_game))
    non_game = has_non_game_product("steam_app_id")
    # Mixed or unknown product evidence cannot rule out a full game.
    return Exists(matches.filter(non_game)) & ~Exists(matches.filter(~non_game))


def catalog_game_is_non_game():
    return has_non_game_product("steam_id") | (Q(steam_id__isnull=True) & only_matched_non_game_products("igdb_id"))


def steam_catalog_link_matches(game, app_id, *, exact_required=False):
    return game is not None and (game.steam_id == app_id or (game.steam_id is None and not exact_required))


def product_type_label(product):
    product_type = non_game_product_type(product)
    return Type(product_type).label if product_type else ""


def product_type_is_fresh(product, now):
    if not product or product.type_checked_at is None:
        return False
    ttl = UNKNOWN_TTL if product.product_type == Type.UNKNOWN else TYPE_TTL
    return product.type_checked_at > now - ttl


def normalize_product_type(raw_type, source):
    if source not in Source.values or not isinstance(raw_type, str):
        raise ValueError("Invalid Steam product type evidence.")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9 _-]{0,49}", raw_type):
        raise ValueError("Invalid Steam product type evidence.")
    normalized = raw_type.strip().casefold()
    if source == Source.CATALOG and normalized not in (Type.GAME, Type.SOFTWARE):
        raise ValueError("Unexpected Steam catalog category.")
    if normalized == "game":
        # Steam Store appdetails also reports game for some software.
        return Type.GAME if source in FULL_GAME_SOURCES else Type.UNKNOWN
    if normalized in ("application", "software"):
        return Type.SOFTWARE
    if normalized in (Type.DEMO, Type.DLC):
        return normalized
    if normalized in OTHER_SOURCE_TYPES:
        return Type.OTHER
    return Type.UNKNOWN


def save_steam_product(app_id, raw_type, source, checked_at):
    if not _is_positive_id(app_id) or not isinstance(checked_at, datetime) or timezone.is_naive(checked_at):
        raise ValueError("Invalid Steam product identity or check date.")
    product_type = normalize_product_type(raw_type, source)
    values = dict(product_type=product_type, source=source, source_type=raw_type, type_checked_at=checked_at)
    _, created = SteamProduct.objects.get_or_create(steam_app_id=app_id, defaults=values)
    if created:
        return True

    rank = SOURCE_PRIORITY.index(source)
    replaceable = Q(product_type=Type.UNKNOWN)
    if product_type != Type.UNKNOWN:
        replaceable |= Q(source__in=SOURCE_PRIORITY[:rank]) | Q(source=source, type_checked_at__lt=checked_at)
    accepted = SteamProduct.objects.filter(
        replaceable, Q(type_checked_at__isnull=True) | Q(type_checked_at__lte=checked_at), pk=app_id,
    ).exclude(**values).update(**values)
    if accepted or product_type == Type.UNKNOWN:
        return bool(accepted)
    # Weaker evidence can confirm the type without replacing its source.
    return bool(SteamProduct.objects.filter(
        pk=app_id, product_type=product_type, type_checked_at__lt=checked_at,
    ).update(type_checked_at=checked_at))


def remember_store_product(app_id, payload, checked_at):
    if (not isinstance(payload, dict) or type(payload.get("steam_appid")) is not int
            or payload["steam_appid"] != app_id):
        raise ValueError("Steam returned an unexpected AppID.")
    return save_steam_product(app_id, payload.get("type"), Source.STORE, checked_at)


def _catalog_page(category, after):
    filters = {f"include_{name}": "false" for name in ("games", "dlc", "software", "videos", "hardware")}
    filters["include_games" if category == Type.GAME else "include_software"] = "true"
    response = requests.get(
        CATALOG_URL,
        params=dict(filters, max_results=CATALOG_PAGE_SIZE, last_appid=after),
        headers={"x-webapi-key": settings.STEAM_API_KEY},
        timeout=15,
        allow_redirects=False,
    )
    response.raise_for_status()
    result = response.json()
    page = result.get("response") if isinstance(result, dict) else None
    apps = page.get("apps", []) if isinstance(page, dict) else None
    if not isinstance(apps, list) or len(apps) > CATALOG_PAGE_SIZE:
        raise ValueError("Steam returned an invalid catalog page.")
    ids = tuple(app.get("appid") if isinstance(app, dict) else None for app in apps)
    if any(not _is_positive_id(app_id) or app_id <= after for app_id in ids) or tuple(sorted(set(ids))) != ids:
        raise ValueError("Steam returned invalid catalog AppIDs.")
    more = page.get("have_more_results", len(ids) == CATALOG_PAGE_SIZE)
    if type(more) is not bool or (more and not ids):
        raise ValueError("Steam returned invalid catalog pagination.")
    return ids, ids[-1] if more else None


@dataclass
class ProductEnrichment:
    requests: int = 0
    updated: int = 0
    skipped: int = 0
    failed: int = 0
    deferred: int = 0
    retry_after: datetime | None = None


def enrich_steam_products(app_ids, *, request_limit=10, force=False):
    app_ids = set(app_ids)
    if any(not _is_positive_id(app_id) for app_id in app_ids):
        raise ValueError("Steam AppIDs must be positive integers.")
    if type(request_limit) is not int or not 1 <= request_limit <= 100:
        raise ValueError("Request limit must be between 1 and 100.")
    now = timezone.now()
    products = load_steam_products(app_ids)
    due = sorted(app_id for app_id in app_ids if force or not product_type_is_fresh(products.get(app_id), now))
    summary = ProductEnrichment(skipped=len(app_ids) - len(due))
    if not due:
        return summary
    summary.retry_after = SteamProduct.objects.filter(retry_after__gt=now).aggregate(Max("retry_after"))["retry_after__max"]
    pages = {}
    unavailable_categories = set()
    catalog_checks = caches["steam_catalog_checks"] if settings.STEAM_API_KEY else None

    def attempt(app_id, fetch, *args):
        summary.requests += 1
        try:
            return fetch(*args)
        except requests.HTTPError as error:
            response = error.response
            if response is not None and response.status_code == 429:
                checked_at = timezone.now()
                delay = retry_after_seconds(response.headers.get("Retry-After"), checked_at)
                try:
                    summary.retry_after = checked_at + timedelta(seconds=delay)
                except OverflowError:
                    summary.retry_after = datetime.max.replace(tzinfo=checked_at.tzinfo)
                product, _ = SteamProduct.objects.get_or_create(steam_app_id=app_id)
                SteamProduct.objects.filter(Q(retry_after__isnull=True) | Q(retry_after__lt=summary.retry_after),
                                            pk=product.pk).update(retry_after=summary.retry_after)
        except (requests.RequestException, ValueError):
            pass
        return None

    def catalog_type(app_id, checked):
        if catalog_checks is None:
            return None
        for category in (Type.SOFTWARE, Type.GAME):
            ids, end = pages.get(category, ((), 0))
            if app_id in ids:
                return category
            if category in checked:
                continue
            if category in unavailable_categories:
                checked.add(category)
                continue
            if end is not None and app_id > end:
                if summary.requests >= request_limit:
                    continue
                page = attempt(app_id, _catalog_page, category, app_id - 1)
                if summary.retry_after:
                    break
                if page is None:
                    unavailable_categories.add(category)
                    checked.add(category)
                    continue
                ids, end = pages[category] = page
            if app_id in ids:
                return category
            checked.add(category)
        return None

    for index, app_id in enumerate(due):
        if summary.retry_after:
            summary.deferred += len(due) - index
            break
        key = f"steam-catalog-check:v1:{app_id}"
        previous = set(catalog_checks.get(key, ())) if catalog_checks is not None else set()
        checked = previous.copy()
        category = catalog_type(app_id, checked)
        if category:
            summary.updated += save_steam_product(app_id, category, Source.CATALOG, now)
            if previous:
                catalog_checks.delete(key)
            continue
        tried_store = not summary.retry_after and summary.requests < request_limit
        if tried_store:
            payload = attempt(app_id, get_steam_game_by_id, app_id)
            if not summary.retry_after:
                try:
                    summary.updated += remember_store_product(app_id, payload, now)
                except ValueError:
                    summary.failed += 1
                else:
                    if previous:
                        catalog_checks.delete(key)
                    continue
        # Keep unfinished checks across CLI runs. Only positive listings confirm a type.
        if checked != previous:
            catalog_checks.set(key, tuple(checked))
        if summary.retry_after:
            summary.deferred += len(due) - index
            break
        if not tried_store:
            summary.deferred += 1
    return summary
