from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from games.services.metadata_enrichment import enrich_catalog_metadata, enrich_igdb_metadata, enrich_steam_metadata


class Command(BaseCommand):
    help = "Refresh shared IGDB metadata for synchronized Steam apps or GameHub catalog games."
    requires_migrations_checks = True

    def add_arguments(self, parser):
        scope = parser.add_mutually_exclusive_group()
        scope.add_argument("--catalog", action="store_true", help="Process GameHub catalog IGDB IDs instead of Steam AppIDs.")
        scope.add_argument("--igdb-id", action="append", type=int, help="Fill gaps for this IGDB ID. Repeat to select more IDs.")
        parser.add_argument("--dry-run", action="store_true", help="Query IGDB without saving the results.")
        parser.add_argument("--force", action="store_true", help="Recheck mappings and metadata before they expire.")
        parser.add_argument("--limit", type=int, help="Maximum distinct IDs to process after skipping fresh records.")

    def handle(self, *args, **options):
        limit = options["limit"]
        if limit is not None and limit <= 0:
            raise CommandError("Limit must be a positive integer.")

        dry_run = options["dry_run"]
        catalog = options["catalog"]
        targeted = options["igdb_id"]
        database = str(connection.settings_dict["NAME"])
        if connection.vendor == "sqlite" and database != ":memory:" and not database.startswith("file:"):
            database = str(Path(database).resolve())
        self.stdout.write(f"Database: {database}")
        self.stdout.flush()

        enrich = enrich_catalog_metadata if catalog else enrich_steam_metadata
        kwargs = {"limit": limit, "force": options["force"], "dry_run": dry_run}
        try:
            summary = enrich_igdb_metadata(targeted, **kwargs) if targeted else enrich(**kwargs)
        except ValueError as error:
            raise CommandError(str(error)) from None
        mode = "Dry run" if dry_run else "Enrichment"
        scope = "selected IGDB IDs" if targeted else "catalog IGDB IDs" if catalog else "Steam AppIDs"
        result_label = "Would enrich" if dry_run else "Enriched"
        checked_label = "Would check without content changes" if dry_run else "Checked without content changes"
        details = (
            f"Remaining gaps in returned IDs: {len(summary.incomplete)}. " if targeted
            else f"Without valid IGDB ID: {summary.without_igdb_id}. " if catalog
            else f"Ambiguous: {summary.ambiguous}. Conflicts: {summary.conflict}. "
        )
        self.stdout.write(
            f"{mode}: {summary.total} unique {scope}. "
            f"{result_label}: {summary.enriched}. "
            f"Skipped: {summary.skipped}. Missing: {summary.missing}. "
            f"{details}"
            f"Failed: {summary.failed}. Deferred: {summary.deferred}. "
            f"{checked_label}: {summary.checked}. Stale responses rejected: {summary.stale}. "
            f"Invalid responses (included in failed): {summary.invalid}."
        )
        if summary.retry_after_seconds is not None:
            self.stderr.write(f"IGDB rate limit reached. Retry after {summary.retry_after_seconds} seconds.")
        for igdb_id, gaps in summary.incomplete.items():
            self.stdout.write(f"IGDB ID {igdb_id}: still missing {', '.join(gaps)}.")
        for issue in summary.issues:
            if issue.warning:
                self.stderr.write(f"Warning: {issue.describe()} Metadata can be refreshed later.")
            else:
                retry = "yes" if issue.retryable else "after the underlying error is corrected"
                self.stderr.write(f"Failed: {issue.describe()} Retry: {retry}.")
        if summary.failed:
            raise CommandError("One or more IGDB lookups failed.")
