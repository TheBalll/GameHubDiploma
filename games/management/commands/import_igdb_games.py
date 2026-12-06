
import requests
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from games.services.game_import import igdb_game_defaults, import_igdb_batch
from games.services.igdb import get_games
from games.services.metadata_enrichment import save_imported_metadata
from games.services.steam_igdb_mapping import _is_positive_id


class Command(BaseCommand):
    help = "Import popular games from IGDB into SQLite"

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=10,
            help="Number of IGDB results to process (1-200)",
        )

    def handle(self, *args, **options):
        limit = options["limit"]

        if not 1 <= limit <= 200:
            raise CommandError("Limit must be between 1 and 200.")

        created_count = 0
        linked_count = 0
        skipped_count = 0
        processed = 0
        batch_size = 50

        while processed < limit:
            current_limit = min(batch_size, limit - processed)
            started_at = timezone.now()

            try:
                games = get_games(
                    limit=current_limit,
                    offset=processed,
                )
            except (requests.RequestException, KeyError, TypeError, ValueError):
                raise CommandError(
                    f"IGDB request failed at offset {processed}."
                ) from None

            if not games:
                self.stdout.write(
                    self.style.WARNING("No more IGDB results.")
                )
                break

            defaults = {}
            rows_by_id = {}
            duplicates = set()
            for data in games:
                if not isinstance(data, dict) or not _is_positive_id(data.get("id")):
                    continue
                igdb_id = data["id"]
                if igdb_id in rows_by_id:
                    duplicates.add(igdb_id)
                    continue
                rows_by_id[igdb_id] = data
                try:
                    fields = igdb_game_defaults(data, batch=True)
                except ValueError:
                    continue
                if fields["release_year"]:
                    defaults[igdb_id] = fields

            for igdb_id in sorted(duplicates):
                defaults.pop(igdb_id, None)
                self.stderr.write(f"Needs manual review for IGDB ID {igdb_id}. Duplicate rows in IGDB response.")
            created, linked, accepted, conflicts = import_igdb_batch(defaults)
            for igdb_id, reason in conflicts.items():
                self.stderr.write(f"Needs manual review for IGDB ID {igdb_id}. {reason}")
            created_count += created
            linked_count += linked
            skipped_count += len(games) - created - linked
            save_imported_metadata([row for igdb_id, row in rows_by_id.items() if igdb_id in accepted], started_at)
            processed += len(games)

            self.stdout.write(
                f"Processed {processed}/{limit} IGDB results"
            )

            if len(games) < current_limit:
                break

        self.stdout.write(
            self.style.SUCCESS(
                f"Finished. Imported: {created_count}, "
                f"Linked: {linked_count}, "
                f"Skipped: {skipped_count}"
            )
        )
