from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.db.models import Exists, OuterRef
from django.utils import timezone

from games.models import Game, SteamAccount, SteamIntegrationGate, SteamOwnedGame
from games.steam_service import retry_deadline

from .catalog_identity import write_catalog
from .igdb import IgdbRequestBudgetExhausted, query_igdb
from .metadata_enrichment import enrich_steam_metadata
from .steam_products import enrich_steam_products, has_confirmed_full_game, has_non_game_product
from .steam_sync import extend_integration_retry_after, integration_retry_after


ENRICHMENT = SteamIntegrationGate.Key.ENRICHMENT


class EnrichmentSuperseded(RuntimeError):
    """The account or the lease changed while enrichment was in flight."""


def enrich_synced_library(user_id, account_id):
    token = uuid4()
    accounts = SteamAccount.objects.filter(pk=account_id, user_id=user_id, last_synced_at__isnull=False)
    gates = SteamIntegrationGate.objects.filter(pk=ENRICHMENT)

    def claim():
        account = accounts.first()
        if account is None:
            return None, "disconnected"
        gate, _ = gates.select_for_update().get_or_create(key=ENRICHMENT)
        now = timezone.now()
        if gate.retry_after and gate.retry_after > now:
            return None, "cooldown"
        if gate.lease_token and gate.lease_expires_at and gate.lease_expires_at > now:
            return None, "enriching"
        gates.update(lease_token=token, lease_expires_at=now + timedelta(seconds=settings.STEAM_ENRICHMENT_LEASE_SECONDS))
        return account, None

    account, skipped = write_catalog(claim)
    if skipped:
        return skipped, False

    lease = gates.filter(lease_token=token)
    snapshot = accounts.filter(last_synced_at=account.last_synced_at)

    def require_active():
        if not snapshot.exists() or not lease.filter(lease_expires_at__gt=timezone.now()).exists():
            raise EnrichmentSuperseded

    def write_if_active(operation):
        def guarded():
            require_active()
            return operation()
        return write_catalog(guarded)

    remaining = settings.STEAM_ENRICHMENT_IGDB_REQUEST_LIMIT

    def query(endpoint, statement):
        nonlocal remaining
        if remaining <= 0 or integration_retry_after(ENRICHMENT, timezone.now()) is not None:
            raise IgdbRequestBudgetExhausted
        require_active()
        remaining -= 1
        return query_igdb(endpoint, statement)

    changed = False
    try:
        owned = SteamOwnedGame.objects.filter(steam_account=account, steam_app_id__gt=0)
        account_age = (account.last_synced_at - account.connected_at).total_seconds()
        products = enrich_steam_products(
            owned.values_list("steam_app_id", flat=True),
            request_limit=settings.STEAM_ENRICHMENT_PRODUCT_REQUEST_LIMIT,
            check_active=require_active,
            write=write_if_active,
            app_limit=settings.STEAM_ENRICHMENT_APP_LIMIT,
            start_index=max(0, int(account_age // settings.STEAM_AUTO_SYNC_SECONDS)),
        )
        changed = bool(products.updated)
        now = timezone.now()
        exact_catalog_pair = Exists(Game.objects.filter(steam_id=OuterRef("steam_app_id"), igdb_id__gt=0))
        # A Store listing alone cannot distinguish every game from demo or software.
        eligible = owned.filter(
            ~has_non_game_product("steam_app_id"),
            has_confirmed_full_game("steam_app_id", now) | exact_catalog_pair,
        )
        metadata = enrich_steam_metadata(
            steam_games=eligible,
            limit=settings.STEAM_ENRICHMENT_APP_LIMIT,
            query_api=query,
            write=write_if_active,
        )
        changed = changed or bool(metadata.enriched)
        if metadata.retry_after_seconds is not None:
            deadline = retry_deadline(metadata.retry_after_seconds, timezone.now())
            write_catalog(lambda: extend_integration_retry_after(ENRICHMENT, deadline))
        require_active()
        return ("partial" if metadata.failed or metadata.deferred or products.failed or products.deferred
                else "complete"), changed
    except EnrichmentSuperseded:
        return "superseded", False
    finally:
        write_catalog(lambda: lease.update(lease_token=None, lease_expires_at=None))
