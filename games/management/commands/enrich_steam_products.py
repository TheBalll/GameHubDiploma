from django.core.management.base import BaseCommand, CommandError

from games.services.steam_products import enrich_steam_products


class Command(BaseCommand):
    help = "Refresh product types for selected Steam AppIDs within an HTTP request budget."
    requires_migrations_checks = True

    def add_arguments(self, parser):
        parser.add_argument("app_ids", type=int, nargs="+")
        parser.add_argument("--limit", type=int, default=10, help="Maximum number of HTTP requests (1-100).")
        parser.add_argument("--force", action="store_true", help="Refresh types before their cache expires.")

    def handle(self, *args, **options):
        try:
            result = enrich_steam_products(options["app_ids"], request_limit=options["limit"], force=options["force"])
        except ValueError as error:
            raise CommandError(str(error)) from None
        self.stdout.write(
            f"HTTP requests: {result.requests}. Updated: {result.updated}. "
            f"Fresh: {result.skipped}. Failed: {result.failed}. Deferred: {result.deferred}."
        )
        if result.retry_after:
            self.stderr.write(f"Steam rate limit reached. Retry after {result.retry_after.isoformat()}.")
