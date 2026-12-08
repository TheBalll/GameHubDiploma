from collections import defaultdict
from time import sleep

from django.db import OperationalError, connection, transaction
from django.db.models import F, OuterRef, Q, Subquery
from django.utils import timezone

from games.models import Game, SteamIgdbIdentity

from .database import is_sqlite_busy
from .steam_igdb_mapping import _is_positive_id, mapping_is_fresh
from .steam_products import has_confirmed_full_game, has_non_game_product


class CatalogConflict(ValueError):
    """Local or provider identities disagree and need manual review."""


UNRESOLVED_STATUSES = (SteamIgdbIdentity.Status.AMBIGUOUS, SteamIgdbIdentity.Status.CONFLICT)
MATCHED = SteamIgdbIdentity.Status.MATCHED


def write_catalog(operation):
    for attempt in range(4):
        try:
            with transaction.atomic():
                if connection.vendor == "sqlite":
                    # Acquire the SQLite write lock before reading any identity.
                    Game.objects.filter(pk__isnull=True).update(steam_id=F("steam_id"))
                return operation()
        except OperationalError as error:
            if not is_sqlite_busy(error) or attempt == 3:
                raise
            sleep(0.025 * (attempt + 1))


def _catalog_link_evidence(igdb_ids, *, now):
    """Group plausible reverse mappings, including unresolved and expired evidence."""
    igdb_ids = set(igdb_ids)
    evidence = defaultdict(dict)
    if not igdb_ids:
        return evidence
    identities = SteamIgdbIdentity.objects.filter(
        Q(status=MATCHED, metadata_id__in=igdb_ids) | Q(status__in=UNRESOLVED_STATUSES),
    ).filter(~has_non_game_product("steam_app_id", fresh_at=now)).annotate(
        full_game=has_confirmed_full_game("steam_app_id", now),
    )
    for identity in identities:
        candidate_ids = (identity.metadata_id,) if identity.status == MATCHED else identity.candidate_igdb_ids
        if isinstance(candidate_ids, (list, tuple)):
            for igdb_id in igdb_ids.intersection(value for value in candidate_ids if _is_positive_id(value)):
                evidence[igdb_id][identity.pk] = identity
    return evidence


def catalog_alias_evidence(candidates, *, now):
    return _catalog_link_evidence(
        (igdb_id for igdb_id, games in candidates.items() if len(games) == 1 and games[0].igdb_id is None),
        now=now,
    )


def require_catalog_link(igdb_id, app_id, *, now=None, evidence=None):
    now = timezone.now() if now is None else now
    if evidence is None:
        evidence = _catalog_link_evidence((igdb_id,), now=now)
    mappings = evidence.get(igdb_id, {})
    match = mappings.get(app_id)
    if not match or match.status != MATCHED or not mapping_is_fresh(match, now):
        raise CatalogConflict(f"Steam AppID {app_id} has no current confirmed mapping to IGDB ID {igdb_id}.")
    if not match.full_game:
        raise CatalogConflict(f"Steam AppID {app_id} has no current confirmation that it is a full game.")
    if len(mappings) > 1:
        raise CatalogConflict(f"Multiple possible Steam AppIDs for IGDB ID {igdb_id}.")


def confirmed_steam_igdb_links(app_ids):
    """Resolve a set of Steam products using the same evidence required for catalog imports."""
    if not app_ids:
        return {}
    now = timezone.now()
    matches = SteamIgdbIdentity.objects.filter(steam_app_id__in=app_ids, status=MATCHED)
    candidates = dict(matches.values_list("steam_app_id", "metadata_id"))
    evidence = _catalog_link_evidence(candidates.values(), now=now)
    links = {}
    for app_id, igdb_id in candidates.items():
        try:
            require_catalog_link(igdb_id, app_id, now=now, evidence=evidence)
        except CatalogConflict:
            continue
        links[app_id] = igdb_id
    return links


def igdb_catalog_candidates(igdb_ids, *, steam_app_ids=(), exclude_pk=None, now=None):
    igdb_ids = set(igdb_ids)
    if not igdb_ids:
        return {}
    now = timezone.now() if now is None else now
    hints = {app for app in steam_app_ids if _is_positive_id(app)} if len(igdb_ids) == 1 else set()
    matched = SteamIgdbIdentity.objects.filter(status=MATCHED)
    identity = SteamIgdbIdentity.objects.filter(steam_app_id=OuterRef("steam_id"))
    non_game = has_non_game_product("steam_id", fresh_at=now)
    aliases = Q(steam_id__in=matched.filter(metadata_id__in=igdb_ids).values("steam_app_id"))
    unresolved = SteamIgdbIdentity.objects.filter(status__in=UNRESOLVED_STATUSES).values("steam_app_id")
    aliases |= Q(igdb_id__isnull=True, steam_id__in=unresolved)
    if hints:
        aliases |= Q(steam_id__in=hints)
    games = Game.objects.filter(Q(igdb_id__in=igdb_ids) | (aliases & ~non_game))
    if exclude_pk is not None:
        games = games.exclude(pk=exclude_pk)
    games = games.annotate(
        matched_igdb_id=Subquery(identity.filter(status=MATCHED).values("metadata_id")),
        unconfirmed_igdb_ids=Subquery(identity.filter(status__in=UNRESOLVED_STATUSES).values("candidate_igdb_ids")),
        non_game=non_game,
    ).order_by("pk")
    candidates = defaultdict(list)
    for game in games:
        ids = {game.igdb_id}
        if not game.non_game:
            ids.add(game.matched_igdb_id)
            if game.igdb_id is None and isinstance(game.unconfirmed_igdb_ids, list):
                ids.update(value for value in game.unconfirmed_igdb_ids if _is_positive_id(value))
            if game.steam_id in hints:
                ids.update(igdb_ids)
        for igdb_id in ids & igdb_ids:
            candidates[igdb_id].append(game)
    return candidates


def resolve_igdb_catalog_game(igdb_id, candidates, *, for_display=False, now=None, evidence=None):
    games = candidates.get(igdb_id, ())
    if for_display:
        direct = next((game for game in games if game.igdb_id == igdb_id), None)
        if direct:
            return direct
    elif len(games) > 1:
        raise CatalogConflict(f"Multiple catalog records for IGDB ID {igdb_id}.")
    if len(games) != 1:
        return None
    game = games[0]
    if game.igdb_id == igdb_id:
        return game
    try:
        if game.igdb_id is not None:
            raise CatalogConflict(f"Conflicting catalog identity for IGDB ID {igdb_id}.")
        require_catalog_link(igdb_id, game.steam_id, now=now, evidence=evidence)
    except CatalogConflict:
        if for_display:
            return None
        raise
    return game


def find_igdb_catalog_game(igdb_id, *, steam_app_ids=(), exclude_pk=None):
    now = timezone.now()
    return resolve_igdb_catalog_game(
        igdb_id, igdb_catalog_candidates((igdb_id,), steam_app_ids=steam_app_ids, exclude_pk=exclude_pk, now=now),
        now=now,
    )


def canonical_catalog_duplicates(igdb_ids):
    duplicates = {}
    for igdb_id, games in igdb_catalog_candidates(igdb_ids).items():
        ids = tuple(game.pk for game in games if game.igdb_id == igdb_id
                    or (game.igdb_id is None and game.matched_igdb_id == igdb_id))
        if len(ids) > 1:
            duplicates[igdb_id] = ids
    return duplicates


def unidentified_catalog_titles(titles):
    """Find titles that need review before creating an IGDB-only record."""
    titles = {title.casefold() for title in titles}
    now = timezone.now()
    mapped_ids = SteamIgdbIdentity.objects.filter(steam_app_id=OuterRef("steam_id"), status=MATCHED)
    existing = Game.objects.filter(igdb_id__isnull=True).filter(
        ~has_non_game_product("steam_id", fresh_at=now),
    ).annotate(mapped_id=Subquery(mapped_ids.values("metadata_id"))).values_list("pk", "title", "mapped_id")
    contenders = [(pk, title.casefold(), mapped_id) for pk, title, mapped_id in existing.iterator()
                  if title.casefold() in titles]
    candidates = igdb_catalog_candidates({mapped_id for _, _, mapped_id in contenders if mapped_id}, now=now)
    evidence = catalog_alias_evidence(candidates, now=now)
    identified = set()
    for igdb_id in candidates:
        game = resolve_igdb_catalog_game(igdb_id, candidates, for_display=True, now=now, evidence=evidence)
        if game and game.igdb_id is None:
            identified.add(game.pk)
    return {title for pk, title, _ in contenders if pk not in identified}


def persist_igdb_catalog_game(igdb_id, defaults, *, steam_app_ids=()):
    """Resolve and persist inside the caller's catalog write transaction."""
    game = find_igdb_catalog_game(igdb_id, steam_app_ids=steam_app_ids)
    if game is not None:
        if game.igdb_id is None:
            game.igdb_id = igdb_id
            game.save(update_fields=["igdb_id"])
        return game, False
    if defaults is None:
        return None, False
    if unidentified_catalog_titles((defaults["title"],)):
        raise CatalogConflict("An unidentified record has this title.")
    return Game.objects.get_or_create(igdb_id=igdb_id, defaults=defaults)


def find_steam_catalog_game(app_id, *, exclude_pk=None):
    exact_games = Game.objects.filter(steam_id=app_id)
    if exclude_pk is not None:
        exact_games = exact_games.exclude(pk=exclude_pk)
    game = exact_games.first()
    if game is not None:
        return game, None

    now = timezone.now()
    identity = SteamIgdbIdentity.objects.filter(pk=app_id).annotate(
        non_game=has_non_game_product(app_id),
        full_game=has_confirmed_full_game("steam_app_id", now),
    ).first()
    if identity is None or identity.non_game:
        return None, None
    if identity.status in UNRESOLVED_STATUSES:
        raise CatalogConflict(f"Unresolved catalog identity for Steam AppID {app_id}.")
    if identity.status != MATCHED or not identity.full_game or not mapping_is_fresh(identity, now):
        return None, None

    igdb_id = identity.metadata_id
    require_catalog_link(igdb_id, app_id, now=now)
    game = find_igdb_catalog_game(igdb_id, exclude_pk=exclude_pk)
    if game and game.steam_id not in (None, app_id):
        raise CatalogConflict(f"The catalog record already has a different Steam AppID for {app_id}.")
    return game, igdb_id


def validate_admin_catalog_ids(igdb_id, app_id, *, exclude_pk=None):
    if igdb_id is not None and not _is_positive_id(igdb_id):
        raise CatalogConflict("IGDB ID must be positive.")
    if app_id is not None and not _is_positive_id(app_id):
        raise CatalogConflict("Steam AppID must be positive.")
    if igdb_id is not None and find_igdb_catalog_game(igdb_id, exclude_pk=exclude_pk):
        raise CatalogConflict(f"Another catalog record already represents IGDB ID {igdb_id}.")
    if app_id is not None:
        other, matched_igdb_id = find_steam_catalog_game(app_id, exclude_pk=exclude_pk)
        if other is not None:
            raise CatalogConflict(f"Another catalog record already represents Steam AppID {app_id}.")
        if igdb_id is not None and matched_igdb_id != igdb_id:
            raise CatalogConflict(f"Steam AppID {app_id} has no eligible confirmed mapping to IGDB ID {igdb_id}.")
