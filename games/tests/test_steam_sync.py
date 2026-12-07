import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from email.utils import format_datetime
from io import BytesIO
from threading import Event
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import User
from django.db import IntegrityError, close_old_connections, connection
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from games.models import Game, LibraryEntry, Review, SteamAccount, SteamIntegrationGate, SteamOwnedGame, SteamProduct
from games.services.steam_sync import sync_steam_library
from games.steam_views import OPENID_NAMESPACE


AJAX = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
Result = SteamAccount.SyncResult


def response(*games):
    return BytesIO(json.dumps({"response": {"game_count": len(games), "games": games}}).encode())


@override_settings(STEAM_API_KEY="mock-steam-key")
class SteamSyncTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="sync-owner", password="steam-test-password")
        cls.other = User.objects.create_user(username="sync-other")
        cls.account = SteamAccount.objects.create(user=cls.user, steam_id="76561198000001001")
        cls.game = Game.objects.create(title="Catalog Game", steam_id=70, release_year=2020)

    def setUp(self):
        self.client.force_login(self.user)
        patcher = patch("games.steam_service.urlopen")
        self.fetch = patcher.start()
        self.addCleanup(patcher.stop)

    def sync(self, mode="manual"):
        return self.client.post(reverse("steam_sync_library"), {"mode": mode}, **AJAX).json()

    def test_auto_disabled_then_due_and_fresh_skip_across_tabs(self):
        self.assertEqual(self.sync("auto")["outcome"], "disabled")
        self.fetch.assert_not_called()
        SteamAccount.objects.filter(pk=self.account.pk).update(auto_sync_enabled=True)
        self.fetch.return_value = response({"appid": 70, "playtime_forever": 10})
        self.assertEqual(self.sync("auto")["outcome"], Result.SUCCESS)
        self.assertEqual(self.account.owned_games.get().game_id, self.game.pk)
        other_tab = Client()
        other_tab.force_login(self.user)
        self.assertEqual(other_tab.post(reverse("steam_sync_library"), {"mode": "auto"}, **AJAX).json()["outcome"],
                         "cooldown")
        SteamAccount.objects.filter(pk=self.account.pk).update(next_sync_allowed_at=timezone.now())
        self.assertEqual(self.sync("auto")["outcome"], "fresh")
        self.fetch.assert_called_once()

    def test_login_marks_only_an_async_check(self):
        self.client.logout()
        login = self.client.post(reverse("login"), {"username": self.user.username, "password": "steam-test-password"})
        self.assertRedirects(login, reverse("home"), fetch_redirect_response=False)
        self.assertTrue(self.client.session["steam_login_sync_pending"])
        self.fetch.assert_not_called()
        self.assertEqual(self.sync("auto")["outcome"], "disabled")
        self.assertNotIn("steam_login_sync_pending", self.client.session)

    def test_first_connection_syncs_with_both_auto_sync_choices(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                SteamAccount.objects.filter(user=self.user).delete()
                self.fetch.return_value = response({"appid": 70, "playtime_forever": 35})
                options = {"auto_sync_enabled": "true"} if enabled else {}
                connect = self.client.post(reverse("steam_connect"), options)
                return_to = parse_qs(urlsplit(connect.url).query)["openid.return_to"][0]
                state = parse_qs(urlsplit(return_to).query)["state"][0]
                identity = "https://steamcommunity.com/openid/id/76561198000001001"
                with patch("games.steam_views.verify_steam_response", return_value=True):
                    linked = self.client.get(reverse("steam_callback"), {
                        "state": state, "openid.mode": "id_res", "openid.ns": OPENID_NAMESPACE,
                        "openid.op_endpoint": "https://steamcommunity.com/openid/login",
                        "openid.claimed_id": identity, "openid.identity": identity,
                        "openid.return_to": return_to, "openid.response_nonce": "fixture",
                        "openid.signed": "op_endpoint,claimed_id,identity,return_to,response_nonce",
                        "openid.sig": "fixture",
                    })
                self.assertRedirects(linked, reverse("steam_settings"), fetch_redirect_response=False)
                account = SteamAccount.objects.get(user=self.user)
                self.assertEqual(account.auto_sync_enabled, enabled)
                self.assertEqual(account.last_sync_result, Result.SUCCESS)
                self.assertEqual(account.owned_games.get().playtime_minutes, 35)
        self.assertEqual(self.fetch.call_count, 2)

    def test_manual_sync_preserves_previous_data_and_personal_records(self):
        entry = LibraryEntry.objects.create(user=self.user, game=self.game, status="completed")
        review = Review.objects.create(user=self.user, game=self.game, rating=9, comment="Fixture")
        last_played = timezone.now().replace(microsecond=0) - timedelta(days=1)
        saved = self.account.owned_games.create(steam_app_id=70, name="Original title", playtime_minutes=500,
                                                game=self.game, last_played_at=last_played)
        hidden = self.account.owned_games.create(steam_app_id=90, name="Hidden or unavailable")
        self.fetch.return_value = response(
            {"appid": 70, "name": "\ud800", "playtime_forever": -5, "rtime_last_played": 2**64},
            {"appid": 71, "name": "New fixture", "playtime_forever": 0, "rtime_last_played": int(last_played.timestamp())},
        )
        self.assertEqual(self.sync()["outcome"], Result.SUCCESS)
        self.assertEqual(self.sync()["outcome"], "cooldown")
        saved.refresh_from_db()
        self.assertEqual((saved.name, saved.playtime_minutes, saved.last_played_at, saved.game_id),
                         ("Original title", 500, last_played, self.game.pk))
        self.assertTrue(SteamOwnedGame.objects.filter(pk=hidden.pk).exists())
        self.assertEqual(tuple(self.account.owned_games.filter(steam_app_id=71).values_list(
            "playtime_minutes", "last_played_at",
        ).get()), (0, last_played))
        self.assertEqual(LibraryEntry.objects.values_list("status", "added_at").get(pk=entry.pk),
                         ("completed", entry.added_at))
        self.assertEqual(Review.objects.get(pk=review.pk).rating, 9)

    def test_synced_count_matches_all_returned_app_ids_and_retained_records(self):
        personal = LibraryEntry.objects.create(user=self.user, game=self.game)
        self.account.owned_games.create(steam_app_id=99, name="Previously synced")
        for app_id, product_type in ((71, "demo"), (72, "software"), (73, "dlc"), (74, "other")):
            SteamProduct.objects.create(steam_app_id=app_id, product_type=product_type)
        returned = set(range(70, 95))
        self.fetch.return_value = response(
            *({"appid": app_id} for app_id in sorted(returned - {94})),
            {"appid": 94, "playtime_forever": 0},
        )
        result = self.sync()
        expected = returned | {99}
        self.assertEqual(result["steam"]["games_count"], len(expected))
        request = self.fetch.call_args.args[0]
        parameters = parse_qs(urlsplit(request.full_url).query)
        self.assertEqual(parameters["include_appinfo"], ["1"])
        self.assertEqual(parameters["include_played_free_games"], ["1"])
        self.assertEqual(parameters["include_free_sub"], ["1"])
        self.assertEqual(parameters["include_all_free_games"], ["1"])
        self.assertNotIn("appids_filter", parameters)
        self.assertNotIn("include_family_licenses", parameters)
        self.assertNotIn("skip_unvetted_apps", parameters)
        self.assertNotIn("key", parameters)
        self.assertEqual(self.account.owned_games.get(steam_app_id=94).playtime_minutes, 0)

        for name in ("steam_settings", "library", "steam_library"):
            page = self.client.get(reverse(name))
            self.assertContains(page, "Synced Steam Games")
            self.assertContains(page, "Only titles shared through the Steam API can be synced.")
            self.assertEqual(page.context["steam_sync"]["games_count"], len(expected))
        library = self.client.get(reverse("library_data")).json()["games"]
        self.assertCountEqual([row["steam_app_id"] for row in library if row["is_on_steam"]], expected)
        self.assertTrue(any(row["id"] == personal.game_id for row in library))
        self.assertEqual(LibraryEntry.objects.filter(user=self.user).count(), 1)

        steam_url = reverse("steam_library")
        first = self.client.get(steam_url).context
        second = self.client.get(steam_url, {"page": 2}).context
        cards = first["page_games"] + second["page_games"]
        self.assertCountEqual([card["entry"].steam_app_id for card in cards], expected)
        self.assertCountEqual([card["product_type_label"] for card in cards if card["product_type_label"]],
                              ["Demo", "Software", "DLC", "Other"])
        filtered = self.client.get(steam_url, {"q": "Previously synced"}).context
        self.assertEqual(filtered["results_count"], 1)
        self.assertEqual(filtered["total_games"], len(expected))

    def test_sync_status_supplies_server_time_and_the_later_retry_deadline(self):
        now = timezone.now().replace(microsecond=0)
        provider_retry = now + timedelta(hours=1, seconds=17)
        lease = now + timedelta(seconds=90)
        SteamAccount.objects.filter(pk=self.account.pk).update(
            next_sync_allowed_at=now + timedelta(seconds=60), sync_lease_expires_at=lease,
        )
        SteamIntegrationGate.objects.create(key=SteamIntegrationGate.Key.OWNED_GAMES, retry_after=provider_retry)
        with patch("games.services.steam_sync.timezone.now", return_value=now):
            payload = self.client.get(reverse("steam_sync_status")).json()
        self.assertEqual(payload["server_time_ms"], int(now.timestamp() * 1000))
        self.assertEqual(parse_datetime(payload["next_allowed_at"]), provider_retry)
        self.assertEqual(parse_datetime(payload["lease_expires_at"]), lease)
        self.assertEqual(payload["status"], "syncing")
        self.fetch.assert_not_called()

    def test_private_empty_partial_and_malformed_replies_leave_previous_snapshot(self):
        previous = timezone.now() - timedelta(days=1)
        old = self.account.owned_games.create(steam_app_id=70, name="Saved fixture", playtime_minutes=900)
        for payload, outcome in (
            ({"response": {}}, Result.UNAVAILABLE),
            ({"response": {"game_count": 0, "games": []}}, Result.UNAVAILABLE),
            ({"response": {"game_count": 2}}, Result.INVALID),
            ({"response": {"game_count": True, "games": [{"appid": 70}]}}, Result.INVALID),
            ({"response": {"game_count": 2, "games": [{"appid": 70}]}}, Result.INVALID),
            ({"response": {"game_count": 2, "games": [{"appid": 70}, {"appid": 70}]}}, Result.INVALID),
            ({"response": {"game_count": 2, "games": [{"appid": 70}, {"appid": False}]}}, Result.INVALID),
            ([], Result.INVALID),
            (None, Result.INVALID),
        ):
            with self.subTest(payload=payload):
                SteamAccount.objects.filter(pk=self.account.pk).update(
                    last_synced_at=previous, next_sync_allowed_at=None,
                )
                self.fetch.return_value = BytesIO(json.dumps(payload).encode() if payload is not None else b"{")
                state = self.sync()
                self.assertEqual(state["outcome"], outcome)
                self.account.refresh_from_db()
                self.assertEqual(self.account.last_synced_at, previous)
                self.assertIsNotNone(self.account.last_sync_attempt_at)
                self.assertIsNone(self.account.sync_lease_token)
                self.assertGreater(self.account.next_sync_allowed_at, self.account.last_sync_attempt_at)
                self.assertEqual(self.account.owned_games.get().playtime_minutes, old.playtime_minutes)

    def test_rate_limit_applies_to_other_accounts_and_uses_retry_after(self):
        SteamAccount.objects.create(user=self.other, steam_id="76561198000001002")
        self.fetch.side_effect = HTTPError("https://example.invalid", 429, "private provider message",
                                           {"Retry-After": format_datetime(timezone.now() + timedelta(minutes=5))}, None)
        denied = self.sync()
        self.assertEqual(denied["outcome"], Result.RATE_LIMITED)
        self.assertNotIn("private provider", denied["message"])
        gate = SteamIntegrationGate.objects.get(pk=SteamIntegrationGate.Key.OWNED_GAMES)
        self.assertGreater(gate.retry_after, timezone.now() + timedelta(minutes=4))
        self.client.force_login(self.other)
        self.assertEqual(self.sync()["outcome"], "cooldown")
        self.fetch.assert_called_once()

    def test_timeout_and_5xx_leave_success_unchanged_and_back_off_auto(self):
        for failure in (TimeoutError("secret detail"), HTTPError("https://example.invalid", 502, "Fixture", {}, None)):
            with self.subTest(failure=type(failure).__name__):
                SteamAccount.objects.filter(pk=self.account.pk).update(
                    auto_sync_enabled=True, last_sync_attempt_at=None, next_sync_allowed_at=None,
                )
                self.fetch.side_effect = failure
                self.assertEqual(self.sync("auto")["outcome"], Result.TEMPORARY_ERROR)
                SteamAccount.objects.filter(pk=self.account.pk).update(next_sync_allowed_at=timezone.now())
                self.assertEqual(self.sync("auto")["outcome"], "cooldown")
                self.assertIsNone(SteamAccount.objects.get(pk=self.account.pk).last_synced_at)
        self.assertEqual(self.fetch.call_count, 2)

    def test_partial_database_write_rolls_back_before_recording_failure(self):
        previous = timezone.now() - timedelta(days=1)
        SteamAccount.objects.filter(pk=self.account.pk).update(last_synced_at=previous)
        self.account.owned_games.create(steam_app_id=70, name="Saved fixture", playtime_minutes=90)
        self.fetch.return_value = response({"appid": 70, "playtime_forever": 300}, {"appid": 71})

        def partial_write(account_id, games, now):
            SteamOwnedGame.objects.filter(steam_account_id=account_id, steam_app_id=70).update(playtime_minutes=300)
            SteamOwnedGame.objects.create(steam_account_id=account_id, steam_app_id=71, name="New fixture")
            raise IntegrityError("private database detail")

        with patch("games.services.steam_sync._save_owned_games", side_effect=partial_write):
            result = self.sync()
        self.assertEqual(result["outcome"], Result.TEMPORARY_ERROR)
        self.assertNotIn("private database detail", result["message"])
        self.assertEqual(self.account.owned_games.get().playtime_minutes, 90)
        self.account.refresh_from_db()
        self.assertEqual(self.account.last_synced_at, previous)
        self.assertEqual(self.account.last_sync_result, Result.TEMPORARY_ERROR)
        self.assertIsNone(self.account.sync_lease_token)

    def test_get_and_guest_and_missing_csrf_cannot_change_connection(self):
        client = Client(enforce_csrf_checks=True)
        sync_url, settings_url, disconnect_url = map(reverse, ("steam_sync_library", "steam_sync_settings", "steam_disconnect"))
        for url in (sync_url, settings_url, disconnect_url):
            self.assertEqual(Client().post(url).status_code, 302)
            self.assertEqual(self.client.get(url).status_code, 405)
            client.force_login(self.user)
            self.assertEqual(client.post(url).status_code, 403)
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(settings_url, {"connection_id": self.account.pk, "enabled": "true"},
                                          **AJAX).status_code, 409)
        self.client.post(disconnect_url, {"connection_id": self.account.pk})
        self.assertTrue(SteamAccount.objects.filter(pk=self.account.pk, auto_sync_enabled=False).exists())
        self.fetch.assert_not_called()

    def test_disconnect_only_removes_owner_and_ownership(self):
        self.account.owned_games.create(steam_app_id=70, name="Saved fixture", game=self.game)
        entry = LibraryEntry.objects.create(user=self.user, game=self.game)
        review = Review.objects.create(user=self.user, game=self.game, rating=5, comment="Fixture")
        url = reverse("steam_disconnect")
        self.client.post(url, {"connection_id": self.account.pk})
        recreated = SteamAccount.objects.create(user=self.user, steam_id=self.account.steam_id)
        self.client.post(url, {"connection_id": self.account.pk})
        self.assertTrue(SteamAccount.objects.filter(pk=recreated.pk).exists())
        self.assertFalse(SteamOwnedGame.objects.exists())
        self.assertTrue(LibraryEntry.objects.filter(pk=entry.pk).exists())
        self.assertTrue(Review.objects.filter(pk=review.pk).exists())
        self.fetch.assert_not_called()


class ConcurrentSteamSyncTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="steam-concurrent")
        self.account = SteamAccount.objects.create(user=self.user, steam_id="76561198000001003", auto_sync_enabled=True)

    def worker(self):
        close_old_connections()
        try:
            return sync_steam_library(self.user.pk)
        finally:
            connection.close()

    def run_during_fetch(self, change, expected):
        entered, release = Event(), Event()

        def delayed(*args):
            self.assertFalse(connection.in_atomic_block)
            entered.set()
            self.assertTrue(release.wait(10))
            return [{"appid": 100, "name": "Old response"}]

        with patch("games.services.steam_sync.get_owned_games", side_effect=delayed), ThreadPoolExecutor() as pool:
            future = pool.submit(self.worker)
            try:
                self.assertTrue(entered.wait(10))
                change()
            finally:
                release.set()
            self.assertEqual(future.result(timeout=10), expected)

    def test_concurrent_request_uses_separate_db_connection_and_skips_http(self):
        def second_request():
            self.assertEqual(sync_steam_library(self.user.pk), "syncing")
        self.run_during_fetch(second_request, Result.SUCCESS)
        self.assertEqual(self.account.owned_games.count(), 1)

    def test_expired_result_cannot_write_even_without_a_replacement(self):
        def expire():
            SteamAccount.objects.filter(pk=self.account.pk).update(sync_lease_expires_at=timezone.now())
        self.run_during_fetch(expire, "superseded")
        self.assertFalse(self.account.owned_games.exists())

    def test_renewed_lease_and_delayed_response(self):
        def replace_lease():
            SteamAccount.objects.filter(pk=self.account.pk).update(
                sync_lease_expires_at=timezone.now(), next_sync_allowed_at=timezone.now(),
            )
            with patch("games.services.steam_sync.get_owned_games", return_value=[{"appid": 100, "name": "New response"}]):
                self.assertEqual(sync_steam_library(self.user.pk), Result.SUCCESS)
        self.run_during_fetch(replace_lease, "superseded")
        self.assertEqual(self.account.owned_games.get().name, "New response")

    def test_disconnect_and_reconnect_during_fetch(self):
        def reconnect():
            client = Client()
            client.force_login(self.user)
            client.post(reverse("steam_disconnect"), {"connection_id": self.account.pk})
            SteamAccount.objects.create(user=self.user, steam_id=self.account.steam_id)
        self.run_during_fetch(reconnect, "superseded")
        self.assertFalse(SteamOwnedGame.objects.exists())
