from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import batched
from logging import getLogger

from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection
from django.db.models import Exists, F, Max, OuterRef, Subquery
from django.utils import timezone
from requests import ConnectionError, RequestException, Timeout

from games.models import (
    Game, IgdbFeatureName, IgdbGameMetadata, SteamIgdbIdentity, SteamOwnedGame, SteamProduct, validate_igdb_id_list,
)

from .catalog_identity import canonical_catalog_duplicates, write_catalog
from .igdb import (
    ID_LIST_FIELDS, NAMED_FEATURES, NAMED_METADATA_FIELDS, RATING_FIELDS, IgdbRequestBudgetExhausted, igdb_cover_url,
    query_igdb,
)
from .retry_after import retry_after_seconds as _retry_after_seconds
from .steam_products import NON_GAME_TYPES, catalog_game_is_non_game, has_non_game_product
from .steam_igdb_mapping import (
    APP_IDS_PER_QUERY, CONFIRMED_MAPPING_TTL, SteamIgdbMapper, SteamIgdbMatch, _is_positive_id, mapping_is_fresh,
)


GAME_METADATA_TTL = timedelta(days=7)
METADATA_BATCH_SIZE = 100

API_ERRORS = (RequestException, KeyError, TypeError, ValueError)
logger = getLogger(__name__)


class MetadataFieldError(ValueError):
    def __init__(self, field_name, reason):
        super().__init__(reason)
        self.field_name = field_name


@dataclass(frozen=True)
class EnrichmentIssue:
    reason: str
    igdb_id: int | None = None
    steam_app_id: int | None = None
    field_name: str | None = None
    retryable: bool = False
    warning: bool = False

    def describe(self):
        identity = f"IGDB ID {self.igdb_id}" if self.igdb_id is not None else "IGDB ID unavailable"
        if self.steam_app_id is not None:
            identity += f" (Steam AppID {self.steam_app_id})"
        if self.field_name:
            identity += f" [{self.field_name}]"
        return f"{identity}: {self.reason}"


@dataclass
class EnrichmentSummary:
    total: int = 0
    enriched: int = 0
    checked: int = 0
    stale: int = 0
    invalid: int = 0
    skipped: int = 0
    missing: int = 0
    ambiguous: int = 0
    conflict: int = 0
    failed: int = 0
    deferred: int = 0
    without_igdb_id: int = 0
    retry_after_seconds: int | None = None
    issues: list[EnrichmentIssue] = field(default_factory=list)
    incomplete: dict[int, tuple[str, ...]] = field(default_factory=dict)


def _fresh_metadata(metadata, now):
    return metadata and metadata.fetched_at and metadata.fetched_at > now - GAME_METADATA_TTL


def _report_api_error(summary, error, *, counts_by_id=None, steam_app_ids=(), known_ids=None):
    response = getattr(error, "response", None)
    status = response.status_code if response is not None else None
    if status == 429:
        summary.retry_after_seconds = _retry_after_seconds(response.headers.get("Retry-After"), timezone.now())
    if type(status) is int:
        reason = f"IGDB returned HTTP {status}."
        retryable = status in (408, 429) or 500 <= status <= 599
    elif isinstance(error, Timeout):
        reason, retryable = "IGDB request timed out.", True
    elif isinstance(error, ConnectionError):
        reason, retryable = "Could not connect to IGDB.", True
    else:
        reason, retryable = "IGDB returned an invalid response.", True

    if counts_by_id is not None:
        summary.failed += sum(counts_by_id.values())
        summary.issues.extend(
            EnrichmentIssue(reason, igdb_id=igdb_id, retryable=retryable) for igdb_id in counts_by_id
        )
    else:
        known_ids = known_ids or {}
        summary.failed += len(steam_app_ids)
        summary.issues.extend(
            EnrichmentIssue(reason, igdb_id=known_ids.get(app_id), steam_app_id=app_id, retryable=retryable)
            for app_id in steam_app_ids
        )


def _metadata_values(row, *, ignored_ratings=None):
    values = {}
    for field in ID_LIST_FIELDS:
        ids = row.get(field)
        if ids is not None:
            try:
                validate_igdb_id_list(ids)
            except ValidationError:
                raise MetadataFieldError(field, "Expected a list of positive IGDB IDs.") from None
            values[field] = sorted(set(ids))

    for field in RATING_FIELDS:
        count_field = f"{field}_count"
        count = row.get(count_field)
        rating = row.get(field)
        if count is not None and (type(count) is not int or not 0 <= count <= 2**31 - 1):
            raise MetadataFieldError(count_field, "Expected a non-negative integer rating count.")
        if rating is not None and (type(rating) not in (int, float) or not 0 <= rating <= 100):
            raise MetadataFieldError(field, "Expected a numeric rating between 0 and 100.")
        if count == 0:
            if rating not in (None, 0):
                # A rating without a vote sample must not replace a previously usable pair.
                if ignored_ratings is not None:
                    ignored_ratings.append(field)
                continue
            values[field] = None
            values[count_field] = count
        elif rating is not None and count is not None:
            values[field] = rating
            values[count_field] = count

    cover = row.get("cover")
    if cover is not None:
        if not isinstance(cover, dict):
            raise MetadataFieldError("cover", "Expected an IGDB cover object.")
        image_id = cover.get("image_id")
        if image_id is not None:
            if not igdb_cover_url(image_id) or len(image_id) > 100:
                raise MetadataFieldError("cover.image_id", "Expected a valid IGDB cover ID.")
            values["cover_image_id"] = image_id

    updated_at = row.get("updated_at")
    if updated_at is not None:
        if type(updated_at) is not int or updated_at <= 0:
            raise MetadataFieldError("updated_at", "Expected a positive Unix timestamp.")
        try:
            values["igdb_updated_at"] = datetime.fromtimestamp(updated_at, tz=UTC)
        except (ValueError, OverflowError, OSError):
            raise MetadataFieldError("updated_at", "Unix timestamp is outside the supported range.") from None
    return values


def _named_feature_ids(row):
    normalized, names = dict(row), []
    for kind in NAMED_FEATURES:
        values = row.get(kind)
        if not isinstance(values, list) or not any(isinstance(value, dict) for value in values):
            continue
        ids = [value.get("id") if isinstance(value, dict) else value for value in values]
        if not all(_is_positive_id(value) for value in ids):
            normalized.pop(kind, None)
            continue
        normalized[kind] = ids
        for value in values:
            name = value.get("name") if isinstance(value, dict) else None
            if isinstance(name, str) and 0 < len(name.strip()) <= 150 and name.strip().isprintable():
                names.append((kind, value["id"], name.strip()))
    return normalized, names


def _metadata_records(rows, requested, *, imported=False):
    by_id = {}
    duplicates = set()
    unexpected = False
    for row in rows:
        igdb_id = row.get("id") if isinstance(row, dict) else None
        if not _is_positive_id(igdb_id) or igdb_id not in requested:
            unexpected = True
            continue
        if igdb_id in by_id:
            duplicates.add(igdb_id)
        else:
            by_id[igdb_id] = row

    records, missing, issues, feature_names = {}, set(), [], {}
    for igdb_id in sorted(requested):
        if igdb_id in duplicates:
            issues.append(EnrichmentIssue("IGDB returned duplicate rows.", igdb_id, field_name="id"))
            continue
        row = by_id.get(igdb_id)
        if row is None:
            if unexpected:
                issues.append(EnrichmentIssue("IGDB response contained unexpected rows and omitted this ID.", igdb_id,
                                              field_name="id", retryable=True))
            else:
                missing.add(igdb_id)
            continue

        ignored_ratings = []
        try:
            row, names = _named_feature_ids(row)
            if imported and isinstance(row.get("genres"), list) and not all(_is_positive_id(g) for g in row["genres"]):
                row = dict(row)
                row.pop("genres")
            values = _metadata_values(row, ignored_ratings=ignored_ratings)
        except MetadataFieldError as error:
            issues.append(EnrichmentIssue(str(error), igdb_id, field_name=error.field_name))
            continue
        for rating in ignored_ratings:
            issues.append(EnrichmentIssue(
                "Ignored a positive rating with zero reported votes.", igdb_id,
                field_name=f"{rating}, {rating}_count", warning=True,
            ))
        if values:
            records[igdb_id] = values
            if names:
                feature_names[igdb_id] = names
        else:
            issues.append(EnrichmentIssue("IGDB returned no usable metadata fields.", igdb_id))
    return records, missing, issues, feature_names


def _fetch_metadata(igdb_ids, *, query_api=None):
    id_list = ",".join(str(igdb_id) for igdb_id in igdb_ids)
    fields = ",".join(("id", *NAMED_METADATA_FIELDS))
    rows = (query_api or query_igdb)("games", f"fields {fields}; where id = ({id_list}); limit {len(igdb_ids)};")
    if not isinstance(rows, list):
        raise ValueError("IGDB returned an invalid metadata response.")
    return _metadata_records(rows, set(igdb_ids))


def _direct_igdb_ids(app_ids):
    return dict(Game.objects.filter(steam_id__in=app_ids, igdb_id__gt=0).values_list("steam_id", "igdb_id"))


def _save_identities(matches, started_at, *, checked_at=None, dry_run=False, write=None):
    checked_at = checked_at or timezone.now()

    def save():
        known_ids = _direct_igdb_ids(matches)
        separate_apps = set(SteamProduct.objects.filter(
            steam_app_id__in=matches, product_type__in=NON_GAME_TYPES,
        ).values_list("steam_app_id", flat=True))
        checked = {
            app_id: SteamIgdbMatch("conflict", (match.igdb_id,))
            if match.igdb_id is not None and (
                known_ids.get(app_id, match.igdb_id) != match.igdb_id
                or (app_id in separate_apps and app_id not in known_ids)
            ) else match
            for app_id, match in matches.items()
        }
        stored = SteamIgdbIdentity.objects.in_bulk(checked)
        saved = {app_id: match for app_id, match in checked.items()
                 if app_id not in stored or stored[app_id].last_checked <= started_at}
        for app_id in separate_apps & saved.keys() & stored.keys():
            old = stored[app_id]
            if old.metadata_id is not None and old.metadata_id == known_ids.get(app_id) and saved[app_id].igdb_id is None:
                # Keep the existing corroborated exact pair when a reply cannot confirm it.
                del saved[app_id]
        if dry_run:
            return saved
        metadata_ids = {match.igdb_id for match in saved.values()} - {None}
        existing_ids = set(IgdbGameMetadata.objects.filter(pk__in=metadata_ids).values_list("pk", flat=True))
        IgdbGameMetadata.objects.bulk_create(
            [IgdbGameMetadata(igdb_id=igdb_id) for igdb_id in sorted(metadata_ids - existing_ids)]
        )
        new, updated = [], []
        for app_id, match in saved.items():
            row = SteamIgdbIdentity(
                steam_app_id=app_id, metadata_id=match.igdb_id, status=match.status, last_checked=checked_at,
                candidate_igdb_ids=list(match.candidate_igdb_ids) if match.status in ("ambiguous", "conflict") else [],
            )
            (updated if app_id in stored else new).append(row)
        SteamIgdbIdentity.objects.bulk_create(new)
        SteamIgdbIdentity.objects.bulk_update(updated, ["metadata", "status", "last_checked", "candidate_igdb_ids"])
        return saved

    return save() if dry_run else (write or write_catalog)(save)


def _has_ids(value):
    return isinstance(value, list) and bool(value) and all(_is_positive_id(item) for item in value)


def _has_rating(row, name):
    rating, count = getattr(row, name), getattr(row, f"{name}_count")
    return rating is not None and 0 <= rating <= 100 and type(count) is int and count > 0


def metadata_gaps(row):
    gaps = [name for name in ID_LIST_FIELDS if not _has_ids(getattr(row, name))]
    if not igdb_cover_url(row.cover_image_id):
        gaps.append("cover.image_id")
    if row.igdb_updated_at is None:
        gaps.append("updated_at")
    if not any(_has_rating(row, name) for name in RATING_FIELDS):
        gaps.append("rating with votes")
    return tuple(gaps)


def _metadata_updates(row, fields, *, fill_missing):
    updates = dict(fields)
    for name in ID_LIST_FIELDS:
        # An empty collection is an observation, not proof that earlier IDs were removed.
        if _has_ids(getattr(row, name)) and (fill_missing or updates.get(name) == []):
            updates.pop(name, None)
    for name in RATING_FIELDS:
        count = f"{name}_count"
        if _has_rating(row, name) and (fill_missing or updates.get(count) == 0):
            updates.pop(name, None)
            updates.pop(count, None)
    if fill_missing:
        if igdb_cover_url(row.cover_image_id):
            updates.pop("cover_image_id", None)
        if row.igdb_updated_at is not None:
            updates.pop("igdb_updated_at", None)
    return updates


def _apply_metadata_fields(row, fields, started_at, fetched_at, *, fill_missing):
    if row.fetched_at is not None and row.fetched_at > started_at:
        return None
    provider_updated = fields.get("igdb_updated_at")
    if provider_updated and row.igdb_updated_at and provider_updated < row.igdb_updated_at:
        return None
    updates = _metadata_updates(row, fields, fill_missing=fill_missing)
    changed = tuple(name for name, value in updates.items() if getattr(row, name) != value)
    for name in changed:
        setattr(row, name, updates[name])
    row.fetched_at = max(started_at, fetched_at)
    return changed


def _save_feature_names(feature_names, outcomes, started_at):
    candidates = defaultdict(set)
    for game_id, observed in feature_names.items():
        if outcomes.get(game_id) in {"enriched", "checked"}:
            for kind, igdb_id, name in observed:
                candidates[kind, igdb_id].add(name)
    candidates = {key: next(iter(names)) for key, names in candidates.items() if len(names) == 1}
    if not candidates or IgdbFeatureName._meta.db_table not in connection.introspection.table_names():
        return

    new, updated = [], []
    for batch in batched(sorted({igdb_id for _, igdb_id in candidates}), 500):
        stored = {
            (row.kind, row.igdb_id): row for row in IgdbFeatureName.objects.filter(igdb_id__in=batch)
        }
        for igdb_id in batch:
            for kind in NAMED_FEATURES:
                key = kind, igdb_id
                if key not in candidates:
                    continue
                row = stored.get(key)
                if row is None:
                    new.append(IgdbFeatureName(kind=kind, igdb_id=igdb_id, name=candidates[key], observed_at=started_at))
                elif row.observed_at < started_at:
                    row.name = candidates[key]
                    row.observed_at = started_at
                    updated.append(row)
    IgdbFeatureName.objects.bulk_create(new)
    IgdbFeatureName.objects.bulk_update(updated, ["name", "observed_at"])


def _save_metadata(records, started_at, *, feature_names=None, fill_missing=False, dry_run=False, write=None):
    fetched_at = timezone.now()

    def save():
        queryset = IgdbGameMetadata.objects.all() if dry_run else IgdbGameMetadata.objects.select_for_update()
        stored = queryset.in_bulk(records)
        new, updated, updated_fields = [], [], {"fetched_at"}
        outcomes = {}
        incomplete = {}
        for igdb_id, fields in records.items():
            row = stored.get(igdb_id) or IgdbGameMetadata(igdb_id=igdb_id)
            changed = _apply_metadata_fields(row, fields, started_at, fetched_at, fill_missing=fill_missing)
            if changed is None:
                outcomes[igdb_id] = "stale"
            elif igdb_id in stored:
                outcomes[igdb_id] = "enriched" if changed else "checked"
                updated.append(row)
                updated_fields.update(changed)
            else:
                outcomes[igdb_id] = "enriched"
                new.append(row)
            if fill_missing and (gaps := metadata_gaps(row)):
                incomplete[igdb_id] = gaps
        if not dry_run and new:
            IgdbGameMetadata.objects.bulk_create(new)
        if not dry_run and updated:
            IgdbGameMetadata.objects.bulk_update(updated, sorted(updated_fields))
        if not dry_run and feature_names:
            _save_feature_names(feature_names, outcomes, started_at)
        return outcomes, incomplete

    return save() if dry_run else (write or write_catalog)(save)


def save_imported_metadata(rows, started_at):
    """Reuse metadata included in an IGDB catalog response. Import can succeed without it."""
    requested = {row["id"] for row in rows}
    records, _, issues, feature_names = _metadata_records(rows, requested, imported=True)
    for issue in issues:
        if issue.field_name:
            logger.warning("%s", issue.describe())
    if records:
        try:
            _save_metadata(records, started_at, feature_names=feature_names)
        except DatabaseError:
            logger.warning("Could not save recommendation metadata from an IGDB import.")


def _enrich_metadata_batches(counts_by_id, summary, started_at, *, dry_run, separate_missing=False,
                             fill_missing=False, query_api=None, write=None):
    for batch in batched(counts_by_id, METADATA_BATCH_SIZE):
        affected = sum(counts_by_id[igdb_id] for igdb_id in batch)
        if summary.retry_after_seconds is not None:
            summary.deferred += affected
            continue
        try:
            records, missing_ids, issues, feature_names = _fetch_metadata(batch, query_api=query_api)
        except IgdbRequestBudgetExhausted:
            summary.deferred += affected
            continue
        except API_ERRORS as error:
            if isinstance(error, (KeyError, TypeError, ValueError)):
                summary.invalid += affected
            _report_api_error(summary, error, counts_by_id={igdb_id: counts_by_id[igdb_id] for igdb_id in batch})
            continue
        summary.issues.extend(issues)
        summary.invalid += sum(counts_by_id[igdb_id] for igdb_id in set(batch) - records.keys() - missing_ids)
        if not separate_missing:
            summary.issues.extend(
                EnrichmentIssue("IGDB did not return metadata for this ID.", igdb_id, retryable=True)
                for igdb_id in sorted(missing_ids)
            )
        outcomes = {}
        if records:
            try:
                outcomes, incomplete = _save_metadata(
                    records, started_at, feature_names=feature_names, fill_missing=fill_missing, dry_run=dry_run,
                    write=write,
                )
                summary.incomplete.update(incomplete)
            except DatabaseError:
                summary.issues.extend(
                    EnrichmentIssue("Could not save metadata to the database.", igdb_id, retryable=True)
                    for igdb_id in records
                )
        counts = Counter(outcomes.values())
        missing = sum(counts_by_id[igdb_id] for igdb_id in missing_ids) if separate_missing else 0
        summary.enriched += counts["enriched"]
        summary.checked += counts["checked"]
        summary.stale += counts["stale"]
        summary.missing += missing
        summary.failed += affected - sum(counts_by_id[igdb_id] for igdb_id in outcomes) - missing


def enrich_catalog_metadata(*, limit=None, force=False, dry_run=False):
    """Enrich distinct, valid IGDB IDs already present in the GameHub catalog."""
    _validate_limit(limit)
    started_at = timezone.now()
    catalog_ids = Game.objects.order_by("igdb_id").values_list("igdb_id", flat=True)
    igdb_ids = list(dict.fromkeys(igdb_id for igdb_id in catalog_ids if _is_positive_id(igdb_id)))
    summary = EnrichmentSummary(
        total=len(igdb_ids),
        without_igdb_id=sum(not _is_positive_id(igdb_id) for igdb_id in catalog_ids),
    )
    existing = IgdbGameMetadata.objects.only("fetched_at").in_bulk(igdb_ids) if not force else {}
    due = [igdb_id for igdb_id in igdb_ids if not _fresh_metadata(existing.get(igdb_id), started_at)]
    summary.skipped += len(igdb_ids) - len(due)
    selected = due[:limit]
    summary.deferred = len(due) - len(selected)
    _enrich_metadata_batches(dict.fromkeys(selected, 1), summary, started_at, dry_run=dry_run, separate_missing=True)
    return summary


def enrich_igdb_metadata(igdb_ids, *, limit=None, force=False, dry_run=False):
    """Fill missing fields for explicit catalog or confirmed IGDB IDs."""
    _validate_limit(limit)
    igdb_ids = set(igdb_ids)
    if not igdb_ids or any(not _is_positive_id(igdb_id) for igdb_id in igdb_ids):
        raise ValueError("Supply positive IGDB IDs.")

    started_at = timezone.now()
    direct_ids = set(Game.objects.filter(igdb_id__in=igdb_ids).filter(
        ~catalog_game_is_non_game(started_at),
    ).values_list("igdb_id", flat=True))
    contradictory_game = Game.objects.filter(
        steam_id=OuterRef("steam_app_id"), igdb_id__gt=0,
    ).exclude(igdb_id=OuterRef("metadata_id"))
    mapped_ids = set(SteamIgdbIdentity.objects.filter(
        metadata_id__in=igdb_ids, status=SteamIgdbIdentity.Status.MATCHED,
    ).filter(~has_non_game_product("steam_app_id"), ~Exists(contradictory_game)).values_list("metadata_id", flat=True))
    if igdb_ids - direct_ids - mapped_ids:
        raise ValueError("Each IGDB ID must identify a catalog game or an eligible confirmed Steam mapping.")

    existing = IgdbGameMetadata.objects.in_bulk(igdb_ids)
    due = [
        igdb_id for igdb_id in sorted(igdb_ids)
        if (igdb_id not in existing or metadata_gaps(existing[igdb_id]))
        and (force or not _fresh_metadata(existing.get(igdb_id), started_at))
    ]
    selected = due[:limit]
    summary = EnrichmentSummary(total=len(igdb_ids), skipped=len(igdb_ids) - len(due),
                                deferred=len(due) - len(selected))
    _enrich_metadata_batches(dict.fromkeys(selected, 1), summary, started_at, dry_run=dry_run,
                             separate_missing=True, fill_missing=True)
    return summary


def _validate_limit(limit):
    if limit is not None and (type(limit) is not int or limit <= 0):
        raise ValueError("Limit must be a positive integer.")


def enrich_steam_metadata(*, steam_games=None, limit=None, force=False, dry_run=False, query_api=None, write=None):
    """Enrich the synchronized apps, optionally scoped to a SteamOwnedGame queryset."""
    _validate_limit(limit)
    if steam_games is None:
        steam_games = SteamOwnedGame.objects.all()

    started_at = timezone.now()
    app_ids = list(
        steam_games.filter(steam_app_id__gt=0)
        .values("steam_app_id")
        .annotate(max_playtime=Max("playtime_minutes"))
        .order_by(F("max_playtime").desc(nulls_last=True), "steam_app_id")
        .values_list("steam_app_id", flat=True)
    )
    summary = EnrichmentSummary(total=len(app_ids))
    direct_ids = Game.objects.filter(steam_id=OuterRef("steam_app_id")).values("igdb_id")
    identities = (
        SteamIgdbIdentity.objects.select_related("metadata")
        .only("status", "last_checked", "metadata__fetched_at")
        .annotate(separate=has_non_game_product("steam_app_id"),
                  separate_fresh=has_non_game_product("steam_app_id", fresh_at=started_at),
                  direct_igdb_id=Subquery(direct_ids))
        .in_bulk(app_ids)
    )
    to_map = []
    matched_apps = {}
    for app_id in app_ids:
        identity = identities.get(app_id)
        mapping_ttl = None
        if identity and identity.status == SteamIgdbIdentity.Status.MISSING and identity.separate_fresh:
            mapping_ttl = CONFIRMED_MAPPING_TTL
        mapping_due = force or not mapping_is_fresh(identity, started_at, ttl=mapping_ttl)
        if (not mapping_due and identity.metadata_id is not None and identity.separate
                and identity.metadata_id != identity.direct_igdb_id):
            summary.conflict += 1
        elif not mapping_due and (identity.metadata_id is None or _fresh_metadata(identity.metadata, started_at)):
            summary.skipped += 1
        elif limit is not None and len(to_map) + len(matched_apps) >= limit:
            summary.deferred += 1
        elif mapping_due:
            to_map.append(app_id)
        else:
            matched_apps[app_id] = identity.metadata_id

    mapper = SteamIgdbMapper(query_api=query_api)
    newly_matched_igdb_ids = set()
    for batch in batched(to_map, APP_IDS_PER_QUERY):
        if summary.retry_after_seconds is not None:
            summary.deferred += len(batch)
            continue
        known_in_batch = _direct_igdb_ids(batch)
        try:
            matches = mapper.resolve(batch, known_igdb_ids=known_in_batch)
        except IgdbRequestBudgetExhausted:
            summary.deferred += len(batch)
            continue
        except API_ERRORS as error:
            _report_api_error(summary, error, steam_app_ids=batch, known_ids=known_in_batch)
            continue
        saved = _save_identities(matches, started_at, dry_run=dry_run, write=write)
        summary.skipped += len(matches) - len(saved)
        matches = saved
        if not dry_run:
            newly_matched_igdb_ids.update(
                match.igdb_id for app_id, match in matches.items()
                if match.igdb_id is not None and
                (app_id not in identities or identities[app_id].metadata_id != match.igdb_id)
            )

        statuses = Counter(match.status for match in matches.values())
        summary.missing += statuses["missing"]
        summary.ambiguous += statuses["ambiguous"]
        summary.conflict += statuses["conflict"]
        matched_apps.update(
            (app_id, match.igdb_id) for app_id, match in matches.items() if match.igdb_id is not None
        )

    for igdb_id, game_ids in canonical_catalog_duplicates(newly_matched_igdb_ids).items():
        summary.issues.append(EnrichmentIssue(
            f"Multiple catalog records need manual review (Game IDs: {', '.join(map(str, game_ids))}).",
            igdb_id=igdb_id, warning=True,
        ))

    apps_by_igdb = defaultdict(list)
    for app_id in app_ids:
        if app_id in matched_apps:
            apps_by_igdb[matched_apps[app_id]].append(app_id)
    existing_metadata = IgdbGameMetadata.objects.only("fetched_at").in_bulk(apps_by_igdb)
    to_enrich = {}
    for igdb_id, apps in apps_by_igdb.items():
        if not force and _fresh_metadata(existing_metadata.get(igdb_id), started_at):
            summary.skipped += len(apps)
        else:
            to_enrich[igdb_id] = len(apps)

    _enrich_metadata_batches(to_enrich, summary, started_at, dry_run=dry_run, query_api=query_api, write=write)
    return summary
