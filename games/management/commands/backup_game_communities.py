"""Verify a pre-migration SQLite backup without migrating the source database."""

import hashlib
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor


def digest(db):
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
        raise CommandError("SQLite integrity check failed.")
    result = hashlib.sha256()
    for line in db.iterdump():
        result.update(line.encode("utf-8") + b"\n")
    return result.digest()


class Command(BaseCommand):
    help = "Create and verify a recovery copy before applying the next community migration."

    def handle(self, *args, **options):
        source = Path(connection.settings_dict["NAME"]).resolve()
        if connection.vendor != "sqlite" or not source.is_file() or getattr(settings, "COMMUNITY_DEMO", None):
            raise CommandError("Expected a local SQLite database.")
        executor = MigrationExecutor(connection)
        plan = executor.migration_plan(executor.loader.graph.leaf_nodes())
        if len(plan) != 1 or plan[0][1] or plan[0][0].app_label != "games" or plan[0][0].name not in {
            "0025_game_communities", "0026_community_leadership", "0027_activity_participation", "0028_rating_permission",
            "0029_rating_permission_cleanup", "0030_activity_venue", "0031_community_pulse",
        }:
            raise CommandError("Expected only one pending community migration (0025 through 0031).")
        root = Path(settings.BASE_DIR).parent / "GameHub Backups" / "R4"
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        backup = root / f"before-{plan[0][0].name[:4]}-{datetime.now():%Y%m%d-%H%M%S-%f}.sqlite3"
        with backup.open("xb"):
            pass
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
            with closing(sqlite3.connect(backup)) as copy:
                original.backup(copy)
                expected = digest(original)
                if digest(copy) != expected:
                    raise CommandError("Backup contents differ. Do not migrate.")
                with TemporaryDirectory(dir=root) as temp:
                    with closing(sqlite3.connect(Path(temp) / "restored.sqlite3")) as restored:
                        copy.backup(restored)
                        if digest(restored) != expected or digest(original) != expected:
                            raise CommandError("Restore verification failed. Do not migrate.")
        self.stdout.write(f"Source: {source}")
        self.stdout.write(f"Verified backup: {backup}")
        self.stdout.write("Backup and restore OK. No migration applied.")
