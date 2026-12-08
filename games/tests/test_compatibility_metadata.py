from datetime import timedelta
from unittest.mock import patch

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from games.models import Game, IgdbFeatureName, IgdbGameMetadata
from games.services.metadata_enrichment import enrich_catalog_metadata, save_imported_metadata


class FeatureNameTests(TestCase):
    def test_import_reuses_valid_identifiers_and_names_and_honors_freshness(self):
        now = timezone.now()
        save_imported_metadata([{
            "id": 120, "genres": [{"id": 7, "name": " Adventure "}], "themes": [{"id": 7, "name": "Fantasy"}],
            "game_modes": [{"id": 8, "name": "Co-op"}],
        }], now)
        self.assertEqual(set(IgdbFeatureName.objects.values_list("kind", "igdb_id", "name")), {
            ("genres", 7, "Adventure"), ("themes", 7, "Fantasy"), ("game_modes", 8, "Co-op"),
        })
        self.assertEqual(IgdbGameMetadata.objects.get(pk=120).genres, [7])
        save_imported_metadata([{
            "id": 121, "genres": [{"id": 7, "name": " "}, {"id": 9, "name": "Wrong\nName"}],
            "themes": [{"id": 7, "name": None}],
        }], now + timedelta(seconds=1))
        save_imported_metadata([{"id": 122, "genres": [{"id": 7, "name": "Older label"}]}],
                               now - timedelta(seconds=1))
        self.assertEqual(IgdbFeatureName.objects.get(kind="genres", igdb_id=7).name, "Adventure")
        self.assertFalse(IgdbFeatureName.objects.filter(igdb_id=9).exists())

    def test_enrichment_reuses_existing_batch_and_bulk_persists_names(self):
        ids = range(500, 530)
        Game.objects.bulk_create([Game(title=f"Fixture {pk}", igdb_id=pk, release_year=2025) for pk in ids])
        with patch("games.services.metadata_enrichment.query_igdb", return_value=[
            {"id": pk, "genres": [{"id": pk, "name": f"Genre {pk}"}], "game_modes": [1]} for pk in ids
        ]) as query, CaptureQueriesContext(connection) as captured:
            summary = enrich_catalog_metadata()
        self.assertEqual(summary.enriched, len(ids))
        query.assert_called_once()
        self.assertIn("genres.name", query.call_args.args[1])
        self.assertEqual(IgdbFeatureName.objects.count(), len(ids))
        self.assertLessEqual(len([q for q in captured if "games_igdbfeaturename" in q["sql"]]), 2)
