from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from games.services.catalog_identity import CatalogConflict
from games.services.catalog_merge import CatalogMerge, merge_catalog_games


class Command(BaseCommand):
    help = "Check explicit Game duplicates. Changes require --apply and are applied together."
    requires_migrations_checks = True

    def add_arguments(self, parser):
        parser.add_argument("--pair", nargs=4, type=int, action="append", required=True,
                            metavar=("SOURCE_GAME", "TARGET_GAME", "IGDB_ID", "STEAM_APP_ID"))
        parser.add_argument("--apply", action="store_true", help="Apply the checked merges.")

    def handle(self, *args, **options):
        name = str(connection.settings_dict["NAME"])
        if connection.vendor == "sqlite" and name != ":memory:" and not name.startswith("file:"):
            name = str(Path(name).resolve(strict=True))
        mode = "Apply" if options["apply"] else "Read-only"
        self.stdout.write(f"{mode} on database {name}")
        pairs = [CatalogMerge(*values) for values in options["pair"]]
        try:
            plans = merge_catalog_games(pairs, apply=options["apply"])
        except CatalogConflict as error:
            raise CommandError(str(error)) from error
        for plan in plans:
            pair = plan.pair
            result = "Already merged" if plan.already_merged else ("Merged" if options["apply"] else "Ready")
            discussions = f" Related discussions: {plan.discussions}." if plan.discussions is not None else ""
            teams = f" Demo teams: {plan.teams}." if plan.teams is not None else ""
            self.stdout.write(
                f"{result}: Game {pair.source_id} -> {pair.target_id}, IGDB {pair.igdb_id}, Steam {pair.app_id}. "
                f"Library entries: {plan.library_entries}; reviews: {plan.reviews}; Steam entries: {plan.steam_entries}."
                f"{discussions}{teams}"
            )
