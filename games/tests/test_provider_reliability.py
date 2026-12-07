from time import time
from unittest.mock import patch

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from requests import HTTPError, Response

from games.models import Game
from games.services import igdb, steam


def reply(status, body, retry_after=None):
    response = Response()
    response.status_code = status
    response._content = body
    if retry_after is not None:
        response.headers["Retry-After"] = retry_after
    return response


class ProviderClientTests(SimpleTestCase):
    def setUp(self):
        cache.delete(igdb.RATE_LIMIT_KEY)
        self.addCleanup(cache.delete, igdb.RATE_LIMIT_KEY)
        patcher = patch.multiple(igdb, _access_token="old", _token_expires_at=2**40, _next_query_at=0)
        patcher.start()
        self.addCleanup(patcher.stop)

    @patch.object(igdb.requests, "post")
    def test_401_refreshes_token_and_repeats_read_once(self, post):
        post.side_effect = [
            reply(401, b"{}"),
            reply(200, b'{"access_token":"new","expires_in":3600}'),
            reply(401, b"{}"),
        ]
        with self.assertRaises(HTTPError):
            igdb.query_igdb("games", "fields id;")
        self.assertEqual(post.call_count, 3)
        self.assertEqual(post.call_args_list[-1].kwargs["headers"]["Authorization"], "Bearer new")
        self.assertIsNone(igdb._access_token)

    @patch.object(igdb.requests, "post")
    def test_bad_token_document_does_not_replace_cached_credentials(self, post):
        igdb._token_expires_at = 0
        post.return_value = reply(200, b'{"access_token":"new","expires_in":null}')
        with self.assertRaises(ValueError):
            igdb.query_igdb("games", "fields id;")
        self.assertEqual(igdb._access_token, "old")
        post.assert_called_once()

    @patch.object(igdb.requests, "post")
    def test_rate_limit_blocks_other_endpoints_and_403_does_not_retry(self, post):
        post.return_value = reply(429, b"{}", "not a valid deadline")
        for endpoint in ("games", "release_dates"):
            with self.assertRaises(HTTPError) as failure:
                igdb.query_igdb(endpoint, "fields id;")
            self.assertEqual(failure.exception.response.status_code, 429)
        post.assert_called_once()
        cache.delete(igdb.RATE_LIMIT_KEY)
        post.return_value = reply(403, b"{}")
        with self.assertRaises(HTTPError):
            igdb.query_igdb("games", "fields id;")
        self.assertEqual(post.call_count, 2)

    def test_invalid_lists_are_not_successful_empty_results(self):
        with patch.object(igdb.requests, "post", return_value=reply(200, b'{"error":"unavailable"}')):
            with self.assertRaises(ValueError):
                igdb.query_igdb("games", "fields id;")
        for body in (b"[]", b'{"items":[null]}', b'{"items":[{"id":true,"name":"Fixture"}]}'):
            with patch.object(steam.requests, "get", return_value=reply(200, body)):
                with self.assertRaises(ValueError):
                    steam.search_steam_games("Fixture")


class SearchProviderCacheTests(TestCase):
    def test_failed_provider_can_recover_without_refetching_a_good_provider(self):
        Game.objects.create(title="Reliability Fixture", release_year=2020)
        query = {"q": "Reliability Fixture", "format": "json"}
        cache.clear()
        self.addCleanup(cache.clear)
        with (
            patch("games.views.search_igdb_games", side_effect=[{"invalid": True}, []]) as igdb_search,
            patch("games.views.search_steam_games", return_value=[]) as steam_search,
        ):
            first = self.client.get(reverse("search_results"), query).json()
            self.assertTrue(first["external_unavailable"])
            self.assertEqual(len(first["games"]), 1)
            self.assertTrue(self.client.get(reverse("search_results"), query).json()["external_unavailable"])
            igdb_search.assert_called_once()
            # Advance the provider retry window while leaving the successful response cached.
            with patch("django.core.cache.backends.locmem.time.time", return_value=time() + 16):
                recovered = self.client.get(reverse("search_results"), query).json()
            self.assertFalse(recovered["external_unavailable"])
            self.assertEqual(igdb_search.call_count, 2)
            steam_search.assert_called_once()
