from unittest.mock import patch

from django.test import SimpleTestCase

from games.services.upcoming_popscore import POPSCORE_LIMIT, fetch_steam_popularity, load_steam_popularity_type


def popularity_type(pk, name="Most Wishlisted Upcoming", source="Steam"):
    return {"id": pk, "name": name, "external_popularity_source": {"name": source}}


def primitive(pk, value, source="Steam"):
    return {"game_id": pk, "value": value, "external_popularity_source": {"name": source}}


@patch("games.services.upcoming_popscore.query_igdb")
class UpcomingPopScoreTests(SimpleTestCase):
    def test_resolves_popularity_type_by_current_name_and_steam_source(self, query):
        query.return_value = [
            popularity_type(10, source="IGDB"),
            popularity_type(14, name="Steam Global Top Sellers"),
            popularity_type(89),
        ]
        self.assertEqual(load_steam_popularity_type(), 89)
        query.assert_called_once_with("popularity_types", "fields id,name,external_popularity_source.name; limit 50;")

    def test_missing_and_ambiguous_types_fail_without_using_another_signal(self, query):
        for rows in ({"invalid": True}, [], [popularity_type(10, source="IGDB")],
                     [popularity_type(1), popularity_type(2)]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                query.return_value = rows
                load_steam_popularity_type()

    def test_ranks_positive_values_and_deduplicates_before_discovery(self, query):
        query.return_value = [primitive(10, 0), primitive(4, .25), primitive(7, .75),
                              primitive(6, .75), primitive(4, .50)]
        self.assertEqual(list(fetch_steam_popularity(89).items()), [(6, .75), (7, .75), (4, .50)])
        query.assert_called_once_with(
            "popularity_primitives",
            "fields game_id,value,external_popularity_source.name; "
            f"where popularity_type = 89; sort value desc; limit {POPSCORE_LIMIT};",
        )

    def test_invalid_new_scores_can_be_rejected_to_preserve_cached_values(self, query):
        for row in (None, primitive(1, True), primitive(1, "0.5"), primitive(1, float("inf")),
                    primitive(1, float("nan")), primitive(1, -0.5), primitive(0, .2), primitive(1, .2, "IGDB")):
            with self.subTest(row=row), self.assertRaises(ValueError):
                query.return_value = [row]
                fetch_steam_popularity(89)
