from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import Permission, User
from django.db import IntegrityError, OperationalError, close_old_connections, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models import ProtectedError
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from games.community_models import (
    Community, CommunityComment, CommunityEvent, CommunityGameInterest, CommunityMembership, CommunityPost,
    CommunityPostLike, CommunityReport, Moderation,
)
from games.models import Game, IgdbFeatureName, IgdbGameMetadata, LibraryEntry, Review, SteamAccount, SteamOwnedGame
from games.services.catalog_identity import CatalogConflict
from games.services.catalog_merge import CatalogMerge, merge_catalog_games
from games.services.community_access import CommunityDemo, DemoAccount, database_identity, verified_demo_database
from games.services.community_actions import StaleSubmission, change_membership, moderate_content, plan_to_play, save_post, write_community
from games.services.community_references import MIGRATION, RELATED_DISCUSSIONS_MIGRATION
from games.services.game_communities import seed_game_communities
from games.services.community_discussions import related_discussions
from games.services.community_recommendations import ranked_community_games

from .test_catalog_identity import confirmed


HTML = {"HTTP_HOST": "localhost"}
JSON = {**HTML, "HTTP_ACCEPT": "application/json"}


def url(name, *args):
    return reverse(f"community:{name}", args=args)


def game(title, igdb_id=None):
    return Game.objects.create(title=title, description="A fictional game.", genre="Unknown", release_year=2025,
                               developer="Demo Studio", igdb_id=igdb_id)


@override_settings(DEBUG=True)
class CommunityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.alpha, cls.beta, cls.other = [User.objects.create_user(username=name) for name in ("alpha", "beta", "other")]
        cls.organizer = User.objects.create_user(username="organizer")
        cls.organizer.user_permissions.add(Permission.objects.get(codename="add_communityevent"))
        cls.staff = User.objects.create_superuser(username="moderator")
        cls.outside = User.objects.create_superuser(username="outside")
        cls.publisher = User.objects.create_user(username="publisher", is_staff=True)
        cls.publisher.user_permissions.add(Permission.objects.get(codename="change_community"))
        accounts = (cls.alpha, cls.beta, cls.other, cls.organizer, cls.staff, cls.publisher)
        cls.roster = {u.pk: DemoAccount(u.username, f"Sample {u.username}") for u in accounts}
        cls.community = Community.objects.create(name="Sofia Gaming", city_theme="Sofia", slug="sofia",
                                                 country_code="BG", description="Gaming topics.")
        cls.empty = Community.objects.create(name="Varna Gaming", city_theme="Varna", slug="varna",
                                             country_code="BG", description="Gaming topics.")
        cls.inactive = Community.objects.create(name="Inactive", city_theme="Test", slug="inactive",
                                                country_code="BG", description="Gaming topics.", is_active=False)
        cls.first = game("Moon Circuit", 1)
        cls.second = game("Star Foundry", 2)
        cls.member = CommunityMembership.objects.create(community=cls.community, user=cls.alpha)
        cls.post = CommunityPost.objects.create(
            community=cls.community, author=cls.alpha, title="Published topic", content="Discuss strategy.",
            category=CommunityPost.Category.TIPS, moderation_status=Moderation.APPROVED,
        )

    def setUp(self):
        manifest = CommunityDemo(Path("unused"), (1, 2), self.roster.copy(), Path("unused"))
        self.enterContext(self.settings(COMMUNITY_DEMO=manifest))
        self.verified = self.enterContext(patch("games.services.community_access.verified_demo_database", return_value=True))
        self.client.force_login(self.alpha)

    def visit(self, name, *args, **query):
        return self.client.get(url(name, *args), query, **HTML)

    def action(self, name, *args, **data):
        return self.client.post(url(name, *args), data, **JSON)

    def test_guard_covers_html_fragments_json_posts_and_admin(self):
        self.assertContains(self.visit("catalog"), "Sofia Gaming")
        self.assertNotContains(self.visit("catalog"), "Inactive")
        self.assertEqual(self.visit("detail", "inactive").status_code, 404)
        self.assertEqual(self.visit("community_action", "sofia", "join").status_code, 405)
        with self.settings(DEBUG=False):
            self.assertEqual(self.visit("catalog").status_code, 404)
        for headers in [
            {"HTTP_FORWARDED": "for=192.0.2.1"}, {"HTTP_X_FORWARDED_PROTO": "https"},
            {"REMOTE_ADDR": "192.0.2.1"}, {"HTTP_HOST": "testserver"},
        ]:
            response = self.client.get(url("catalog"), **{**HTML, **headers, "HTTP_X_COMMUNITY_FRAGMENT": "1"})
            self.assertEqual(response.status_code, 404)
        self.verified.return_value = False
        self.assertEqual(self.action("community_action", "sofia", "leave").status_code, 404)
        self.verified.return_value = True
        self.client.force_login(self.outside)
        self.assertEqual(self.visit("catalog").status_code, 404)
        self.assertEqual(self.client.get(reverse("admin:games_community_changelist"), **HTML).status_code, 403)

    def test_game_communities_are_canonical_private_and_idempotent(self):
        alias = game("Steam version")
        Game.objects.filter(pk=alias.pk).update(steam_id=440)
        confirmed(440, self.first.igdb_id)
        other = game(self.first.title, 99)
        city = Community.objects.create(name="Older", slug="game-igdb-1", city_theme="Test", country_code="BG")
        with self.assertRaises(ValueError):
            seed_game_communities(None)
        seed_game_communities(settings.COMMUNITY_DEMO)
        seed_game_communities(settings.COMMUNITY_DEMO)
        self.assertEqual(Community.objects.exclude(game=None).count(), 3)
        self.assertFalse(Community.objects.filter(game=alias).exists())
        row = Community.objects.get(game=self.first)
        self.assertNotEqual(row.slug, city.slug)
        self.assertNotEqual(row.pk, Community.objects.get(game=other).pk)
        for selected in (self.first, alias):
            html = self.client.get(reverse("game_detail", args=[selected.pk]), **HTML)
            self.assertContains(html, url("detail", row.slug))
        self.assertContains(self.visit("catalog", scope="games", q="Moon"), self.first.title)
        self.assertNotContains(self.visit("catalog", scope="games"), self.community.name)
        self.assertContains(self.visit("by_game", 1), "Join Community")
        with self.assertRaises(ProtectedError):
            self.first.delete()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Community.objects.create(name="Duplicate", slug="duplicate", game=self.first)
        row.is_active = False
        row.save(update_fields=["is_active"])
        seed_game_communities(settings.COMMUNITY_DEMO)
        self.assertContains(self.visit("by_game", 1), "Community unavailable")
        self.assertEqual(self.visit("detail", row.slug).status_code, 404)
        self.assertEqual(self.action("community_action", row.slug, "join").status_code, 404)
        self.assertNotContains(self.client.get(reverse("game_detail", args=[alias.pk]), **HTML), "Game Community")

    def test_game_community_post_scoping_and_moderation(self):
        seed_game_communities(settings.COMMUNITY_DEMO)
        row = Community.objects.get(game=self.first)
        fields = {"title": "Strategy tips", "content": "What is a good starting strategy?", "category": "tips"}
        self.assertEqual(self.action("community_action", row.slug, "post", **fields).status_code, 403)
        self.assertEqual(self.action("community_action", row.slug, "join").status_code, 200)
        self.assertNotContains(self.visit("discussions", row.slug), "Find a catalog game")
        self.assertEqual(self.action("community_action", row.slug, "post", game_id=self.second.pk, **fields).status_code, 400)
        self.assertEqual(self.action("community_action", row.slug, "post", **fields).status_code, 200)
        post = CommunityPost.objects.get(community=row)
        self.assertEqual((post.game_id, post.moderation_status), (self.first.pk, Moderation.PENDING))
        self.assertNotContains(self.visit("detail", row.slug), post.title)
        CommunityPost.objects.filter(pk=post.pk).update(moderation_status=Moderation.APPROVED)
        self.assertContains(self.visit("detail", row.slug), post.title)
        self.assertNotContains(self.visit("by_game", 2), post.title)
        self.assertContains(self.visit("catalog", scope="mine"), self.first.title)
        self.assertEqual(self.action("community_action", row.slug, "leave").status_code, 200)
        self.assertNotContains(self.visit("catalog", scope="mine"), self.first.title)

    def test_game_community_retains_city_sources_and_limits_event_game(self):
        seed_game_communities(settings.COMMUNITY_DEMO)
        row = Community.objects.get(game=self.first)
        self.client.force_login(self.staff)
        admin = self.client.get(reverse("admin:games_community_change", args=[row.pk]), **HTML)
        self.assertContains(admin, self.first.title)
        self.assertNotContains(admin, 'name="city_theme"')
        CommunityPost.objects.filter(pk=self.post.pk).update(game=self.first)
        self.client.force_login(self.organizer)
        payload = {
            "title": "Sample race", "description": "A demo tournament.", "category": "racing",
            "scheduled_at": (timezone.now() + timedelta(days=2)).isoformat(),
            "age_category": "all_ages", "supervision": "facilitated_demo",
        }
        self.assertEqual(self.action("community_action", row.slug, "event", game_id=self.second.pk, **payload).status_code, 400)
        self.assertEqual(self.action("community_action", row.slug, "event", **payload).status_code, 200)
        event = CommunityEvent.objects.get(community=row)
        self.assertEqual((event.game, event.moderation_status), (self.first, Moderation.PENDING))
        self.assertNotContains(self.visit("detail", row.slug), event.title)
        self.assertEqual(self.action("community_action", "sofia", "event", game_id=self.first.pk, **payload).status_code, 200)
        city_event = CommunityEvent.objects.get(community=self.community)
        moderate_content(city_event, self.staff, Moderation.APPROVED, city_event.updated_at,
                         event_state=CommunityEvent.State.SCHEDULED)
        response = self.visit("detail", row.slug)
        self.assertContains(response, url("event_detail", "sofia", city_event.pk))
        self.assertContains(response, url("discussion", "sofia", self.post.pk))
        Community.objects.filter(pk=self.community.pk).update(is_active=False)
        response = self.visit("detail", row.slug)
        self.assertNotContains(response, self.post.title)
        self.assertNotContains(response, city_event.title)

    def test_no_automatic_merge_of_existing_communities(self):
        source = Game.objects.create(title="Separate catalog entry", steam_id=300, release_year=2023)
        seed_game_communities(settings.COMMUNITY_DEMO)
        confirmed(300, self.first.igdb_id)
        pair = CatalogMerge(source.pk, self.first.pk, self.first.igdb_id, 300)
        with self.assertRaises(CatalogConflict):
            merge_catalog_games([pair], apply=True)
        self.assertEqual(Community.objects.filter(game_id__in=[source.pk, self.first.pk]).count(), 2)

    def test_catalog_search_city_and_private_memberships(self):
        self.assertContains(self.visit("catalog", q="sofia", city="Sofia"), "Sofia Gaming")
        self.assertNotContains(self.visit("catalog", q="sofia"), "Varna Gaming")
        self.assertContains(self.visit("catalog", scope="mine"), "Sofia Gaming")
        self.client.force_login(self.beta)
        self.assertContains(self.visit("catalog", scope="mine"), "You have not joined any communities yet.")

    def test_allowed_id_without_its_provisioned_username_is_denied(self):
        User.objects.filter(pk=self.alpha.pk).update(username="different-account")
        self.assertEqual(self.visit("catalog").status_code, 404)

    def test_membership_is_idempotent_csrf_protected_and_removes_private_choices(self):
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.alpha)
        self.assertEqual(csrf.post(url("community_action", "sofia", "leave"), **JSON).status_code, 403)
        for _ in range(2):
            self.assertEqual(self.action("community_action", "sofia", "join").status_code, 200)
        self.assertEqual(CommunityMembership.objects.filter(community=self.community, user=self.alpha).count(), 1)
        self.action("game_action", "sofia", self.first.pk, "add")
        self.action("post_action", "sofia", self.post.pk, "like")
        for _ in range(2):
            self.assertEqual(self.action("community_action", "sofia", "leave").status_code, 200)
        self.assertFalse(CommunityGameInterest.objects.exists())
        self.assertFalse(CommunityPostLike.objects.exists())
        self.assertEqual(self.visit("interests", "sofia").status_code, 403)
        self.assertEqual(self.action("game_action", "sofia", self.first.pk, "add").status_code, 403)
        self.assertEqual(self.action("community_action", "inactive", "join").status_code, 404)

    def test_interest_local_picker_deduplicates_and_is_private(self):
        self.assertContains(self.visit("interests", "sofia", q="moon"), self.first.title)
        for _ in range(2):
            self.assertEqual(self.action("game_action", "sofia", self.first.pk, "add").status_code, 200)
        self.assertEqual(CommunityGameInterest.objects.count(), 1)
        self.assertContains(self.visit("interests", "sofia"), self.first.title)
        self.assertContains(self.visit("detail", "sofia"), "Not enough community data yet.")
        self.assertNotContains(self.visit("detail", "sofia"), self.first.title)
        self.assertEqual(self.action("game_action", "sofia", self.first.pk, "remove").status_code, 200)
        self.assertFalse(CommunityGameInterest.objects.exists())

    def seed_snapshot_cohort(self):
        now = timezone.now()
        third = game("Minority Game", 3)
        for catalog_game, genre_id in ((self.first, 1), (self.second, 2), (third, 1)):
            IgdbGameMetadata.objects.create(igdb_id=catalog_game.igdb_id, genres=[genre_id])
        for pk, name in [(1, "Racing"), (2, "Strategy")]:
            IgdbFeatureName.objects.create(kind="genres", igdb_id=pk, name=name, observed_at=now)
        for index in range(10):
            user = User.objects.create_user(username=f"sample-{index}")
            settings.COMMUNITY_DEMO.accounts[user.pk] = DemoAccount(user.username, user.username)
            member = CommunityMembership.objects.create(community=self.community, user=user)
            CommunityGameInterest.objects.create(membership=member, game=self.first if index < 5 else self.second)
            if index < 4:
                CommunityGameInterest.objects.create(membership=member, game=third)
        return third

    def publish(self, user):
        self.client.force_login(user)
        return self.client.post(reverse("admin:games_community_changelist"), {
            "action": "publish_snapshot", "index": "0", "_selected_action": self.community.pk,
        }, **HTML)

    def test_snapshot_permission_complement_deduplication_and_fixed_publication(self):
        third = self.seed_snapshot_cohort()
        self.publish(self.publisher)
        self.community.refresh_from_db()
        self.assertIsNone(self.community.statistics_snapshot)
        self.assertEqual(self.publish(self.staff).status_code, 302)
        self.community.refresh_from_db()
        snapshot = self.community.statistics_snapshot
        self.assertEqual(snapshot, {"game_ids": [self.first.pk, self.second.pk], "genre_ids": [1, 2]})
        public = self.visit("detail", "sofia")
        self.assertContains(public, "Published snapshot")
        self.assertContains(public, self.first.title)
        self.assertNotIn(third.pk, [card["game"].pk for card in public.context["popular_games"]])
        recommendations = [(item["game"].pk, item["genre_names"]) for item in public.context["recommended_games"]]
        self.assertNotContains(public, "sample-0")
        self.assertContains(self.visit("catalog", game=self.first.pk, genre=1), self.community.name)
        self.assertNotContains(self.visit("catalog", game=third.pk), self.community.name)
        CommunityGameInterest.objects.all().delete()
        self.publish(self.staff)
        self.community.refresh_from_db()
        self.assertEqual(self.community.statistics_snapshot, snapshot)
        after = self.visit("detail", "sofia")
        self.assertEqual([(item["game"].pk, item["genre_names"]) for item in after.context["recommended_games"]], recommendations)

    def test_snapshot_leave_before_publication_excludes_departed_participant(self):
        self.seed_snapshot_cohort()
        CommunityMembership.objects.exclude(user=self.alpha).first().delete()
        self.publish(self.staff)
        self.community.refresh_from_db()
        self.assertIsNone(self.community.statistics_snapshot)

    def set_public_game(self):
        Community.objects.filter(pk=self.community.pk).update(
            statistics_snapshot={"game_ids": [self.first.pk], "genre_ids": []}, statistics_published_at=timezone.now(),
        )

    def test_recommendations_use_named_snapshot_genres_and_confirmed_catalog_identity(self):
        IgdbFeatureName.objects.create(kind="genres", igdb_id=1, name="Racing", observed_at=timezone.now())
        IgdbFeatureName.objects.create(kind="genres", igdb_id=2, name="Action", observed_at=timezone.now())
        IgdbGameMetadata.objects.create(igdb_id=self.first.igdb_id, genres=[1], similar_games=[5])
        IgdbGameMetadata.objects.create(igdb_id=self.second.igdb_id, genres=[1])
        priority = game("Zebra Grid", 5)
        IgdbGameMetadata.objects.create(igdb_id=5, genres=[1])
        multi = game("Twin Genres", 6)
        IgdbGameMetadata.objects.create(igdb_id=6, genres=[1, 2, 88, 2])
        missing = game("Missing metadata", 7)
        IgdbGameMetadata.objects.create(igdb_id=7, genres=[88])
        alias = game("Alias for a popular game")
        Game.objects.filter(pk=alias.pk).update(steam_id=440)
        confirmed(440, self.first.igdb_id)
        Community.objects.filter(pk=self.community.pk).update(
            statistics_snapshot={"game_ids": [alias.pk], "genre_ids": [1, 2, 88]}, statistics_published_at=timezone.now(),
        )
        self.community.refresh_from_db()
        results = ranked_community_games(self.community)
        self.assertEqual([item.pk for item, _, _ in results], [multi.pk, priority.pk, self.second.pk])
        self.assertEqual(results[0][1], ["Action", "Racing"])
        self.assertEqual(results[1][2], self.first.title)
        self.assertEqual(self.action("game_action", "sofia", missing.pk, "save-recommended").status_code, 404)
        self.assertEqual(self.action("game_action", "sofia", priority.pk, "save-recommended").status_code, 200)
        self.assertEqual(self.action("game_action", "sofia", priority.pk, "save-recommended").status_code, 200)
        self.assertEqual(LibraryEntry.objects.get().game_id, priority.pk)
        self.assertFalse(CommunityGameInterest.objects.exists())

    def test_recommendations_distinguish_insufficient_data_and_empty_catalog_match(self):
        self.assertIsNone(ranked_community_games(self.community))
        IgdbFeatureName.objects.create(kind="genres", igdb_id=1, name="Racing", observed_at=timezone.now())
        Community.objects.filter(pk=self.community.pk).update(
            statistics_snapshot={"game_ids": [], "genre_ids": [1]}, statistics_published_at=timezone.now(),
        )
        self.community.refresh_from_db()
        self.assertEqual(ranked_community_games(self.community), [])
        self.assertContains(self.visit("detail", "sofia"), "No other catalog games match")

    def test_recommendation_query_count_does_not_scale_with_matches(self):
        IgdbFeatureName.objects.create(kind="genres", igdb_id=1, name="Racing", observed_at=timezone.now())
        Community.objects.filter(pk=self.community.pk).update(
            statistics_snapshot={"game_ids": [], "genre_ids": [1]}, statistics_published_at=timezone.now(),
        )
        self.community.refresh_from_db()
        IgdbGameMetadata.objects.create(igdb_id=self.first.igdb_id, genres=[1])
        with CaptureQueriesContext(connection) as initial:
            self.assertEqual(len(ranked_community_games(self.community)), 1)
        for index in range(10, 20):
            game(f"Matching game {index}", index)
            IgdbGameMetadata.objects.create(igdb_id=index, genres=[1])
        with CaptureQueriesContext(connection) as expanded:
            self.assertEqual(len(ranked_community_games(self.community)), 6)
        self.assertEqual(len(initial), len(expanded))

    def test_linked_discussion_excludes_hidden_and_inactive_records_and_canonicalizes_alias(self):
        alias = game("Moon Steam Alias")
        Game.objects.filter(pk=alias.pk).update(steam_id=440)
        confirmed(440, self.first.igdb_id)
        payload = {"title": "Linked topic", "content": "Which strategy works?", "category": "tips", "game_id": alias.pk}
        self.assertEqual(self.action("community_action", "sofia", "post", **payload).status_code, 200)
        post = CommunityPost.objects.get(title=payload["title"])
        self.assertEqual(post.game_id, self.first.pk)
        path = reverse("game_detail", args=[alias.pk])
        self.assertNotContains(self.client.get(path, **HTML), post.title)
        CommunityPost.objects.filter(pk=post.pk).update(moderation_status=Moderation.APPROVED)
        hidden = CommunityPost.objects.create(community=self.inactive, game=self.first, author=self.alpha,
                                               title="Inactive linked topic", content="Text.", category="tips",
                                               moderation_status=Moderation.APPROVED)
        response = self.client.get(path, **HTML)
        self.assertContains(response, post.title)
        self.assertNotContains(response, hidden.title)
        self.assertContains(self.visit("discussions", "sofia", game=alias.pk), post.title)
        self.assertContains(self.visit("discussion", "sofia", post.pk), self.first.title)
        self.assertNotContains(Client().get(path, **HTML), "Related Discussions")
        self.client.force_login(self.outside)
        self.assertNotContains(self.client.get(path, **HTML), post.title)

    def test_post_can_be_left_unlinked_and_removed_games_keep_discussion(self):
        payload = {"title": "Unlinked topic", "content": "A game discussion.", "category": "general"}
        self.assertEqual(self.action("community_action", "sofia", "post", **payload).status_code, 200)
        self.assertIsNone(CommunityPost.objects.get(title=payload["title"]).game_id)
        CommunityPost.objects.filter(pk=self.post.pk).update(game=self.first)
        selected = Game.objects.get(pk=self.first.pk)
        selected.delete()
        self.post.refresh_from_db()
        self.assertIsNone(self.post.game_id)
        self.assertEqual(self.post.moderation_status, Moderation.APPROVED)

    def test_offline_demo_has_stable_preview_and_guest_cover_fallback(self):
        Game.objects.filter(pk=self.first.pk).update(background_image="http://127.0.0.1:8765/games-demo-assets/game-1.png")
        outsider = Client()
        for path in ("/", reverse("game_detail", args=[self.first.pk]), "/games/"):
            self.assertNotContains(outsider.get(path, **HTML), "/games-demo-assets/")
        self.assertContains(self.client.get(reverse("game_detail", args=[self.first.pk]), **HTML), "/games-demo-assets/game-1.png")
        self.assertEqual(outsider.get("/games-demo-assets/game-1.png", **HTML).status_code, 404)
        with patch("games.upcoming_views.get_cached_catalog") as provider:
            response = outsider.get(reverse("upcoming_data"), {"mode": "preview"}, **HTML)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "offline_demo"})
        provider.assert_not_called()

    def test_related_discussion_queries_are_bounded_and_do_not_scale_per_post(self):
        def add_post(index):
            CommunityPost.objects.create(community=self.community, game=self.first, author=self.alpha,
                                         title=f"Linked topic {index}", content="A game discussion.", category="tips",
                                         moderation_status=Moderation.APPROVED)
        add_post(0)
        with CaptureQueriesContext(connection) as initial:
            self.assertEqual(len(related_discussions(self.first)), 1)
        for index in range(1, 10):
            add_post(index)
        with CaptureQueriesContext(connection) as expanded:
            records = related_discussions(self.first)
            self.assertEqual(len(records), 6)
            self.assertTrue(all(post.community.slug == "sofia" for post in records))
        self.assertEqual(len(initial), len(expanded))

    def test_plan_to_play_is_private_idempotent_and_independent(self):
        self.assertEqual(self.action("game_action", "sofia", self.first.pk, "save").status_code, 404)
        self.set_public_game()
        self.assertEqual(self.action("game_action", "sofia", self.first.pk, "save").status_code, 200)
        entry = LibraryEntry.objects.get()
        added_at = entry.added_at
        self.assertEqual(entry.status, "plan_to_play")
        entry.status = "completed"
        entry.save(update_fields=["status"])
        self.assertEqual(self.action("game_action", "sofia", self.first.pk, "save").status_code, 200)
        entry.refresh_from_db()
        self.assertEqual(entry.status, "completed")
        self.assertEqual(entry.added_at, added_at)
        self.assertFalse(CommunityGameInterest.objects.exists())
        self.assertContains(self.visit("detail", "sofia"), "My Library · Completed")
        self.client.force_login(self.beta)
        self.assertNotContains(self.visit("detail", "sofia"), "My Library · Completed")

    def test_confirmed_steam_alias_reuses_canonical_interest_and_existing_library_entry(self):
        alias = game("Moon Steam Alias")
        Game.objects.filter(pk=alias.pk).update(steam_id=440)
        confirmed(440, self.first.igdb_id)
        self.set_public_game()
        prior = LibraryEntry.objects.create(user=self.alpha, game=alias, status="playing")
        LibraryEntry.objects.filter(pk=prior.pk).update(added_at=None)
        self.assertEqual(self.action("game_action", "sofia", self.first.pk, "save").status_code, 200)
        self.assertEqual(list(LibraryEntry.objects.values_list("game_id", "status", "added_at")), [(alias.pk, "playing", None)])
        self.assertContains(self.visit("detail", "sofia"), "My Library · Playing")
        self.assertEqual(self.action("game_action", "sofia", alias.pk, "add").status_code, 200)
        self.assertEqual(CommunityGameInterest.objects.get().game_id, self.first.pk)

    def test_posts_allow_own_removal_after_leave_but_reject_unowned_or_hidden_changes(self):
        payload = {"title": "New topic", "content": "Which strategy works?", "category": "tips"}
        self.assertEqual(self.action("community_action", "sofia", "post", **payload).status_code, 200)
        post = CommunityPost.objects.get(title=payload["title"])
        self.assertEqual(post.moderation_status, Moderation.PENDING)
        self.assertEqual(self.visit("discussion", "sofia", post.pk).status_code, 404)
        self.assertContains(self.visit("contributions"), payload["title"])
        self.assertEqual(self.action("community_action", "sofia", "post", **{**payload, "content": "DM me at gamer@example.com"}).status_code, 400)
        self.client.force_login(self.beta)
        self.assertEqual(self.action("post_action", "sofia", post.pk, "edit", **payload).status_code, 404)
        self.assertEqual(self.action("remove_own", "post", post.pk).status_code, 404)
        self.client.force_login(self.alpha)
        self.action("community_action", "sofia", "leave")
        self.assertEqual(self.action("community_action", "sofia", "post", **payload).status_code, 403)
        self.assertEqual(self.action("remove_own", "post", post.pk).status_code, 200)
        post.refresh_from_db()
        self.assertIsNotNone(post.removed_at)

    def test_stale_moderation_after_edit_and_admin_reject_and_approve(self):
        moderator = Client()
        moderator.force_login(self.staff)
        admin_url = reverse("admin:games_communitypost_change", args=[self.post.pk])
        self.assertContains(moderator.get(admin_url, **HTML), 'name="revision"')
        old = self.post.updated_at
        self.assertEqual(self.action("post_action", "sofia", self.post.pk, "edit", title="Changed", category="general",
                                     content="Revised text.").status_code, 200)
        self.assertEqual(moderator.post(admin_url, {"revision": old.isoformat(), "moderation_status": "approved",
                                                    "_save": "Save"}, **HTML).status_code, 409)
        self.post.refresh_from_db()
        self.assertEqual(self.post.moderation_status, Moderation.PENDING)
        for status in (Moderation.REJECTED, Moderation.APPROVED):
            response = moderator.post(admin_url, {"revision": self.post.updated_at.isoformat(),
                                                  "moderation_status": status, "_save": "Save"}, **HTML)
            self.assertEqual(response.status_code, 302)
            self.post.refresh_from_db()
            self.assertEqual(self.post.moderation_status, status)
            self.assertEqual(self.visit("discussion", "sofia", self.post.pk).status_code, 200 if status == Moderation.APPROVED else 404)

    def test_comments_idor_xss_likes_and_reports_by_nonmembers(self):
        other_post = CommunityPost.objects.create(
            community=self.empty, author=self.beta, title="Other scope", content="A discussion.", category="general",
            moderation_status=Moderation.APPROVED,
        )
        self.assertEqual(self.action("post_action", "sofia", self.post.pk, "comment", content="A co-op suggestion.").status_code, 200)
        comment = CommunityComment.objects.get()
        self.assertNotContains(self.visit("discussion", "sofia", self.post.pk), comment.content)
        CommunityComment.objects.filter(pk=comment.pk).update(moderation_status=Moderation.APPROVED, content="<script>test()</script>")
        self.assertContains(self.visit("discussion", "sofia", self.post.pk), "&lt;script&gt;test()&lt;/script&gt;")
        self.assertEqual(self.action("post_action", "sofia", other_post.pk, "like").status_code, 404)
        for _ in range(2):
            self.action("post_action", "sofia", self.post.pk, "like")
        self.assertEqual(CommunityPostLike.objects.count(), 1)
        self.action("post_action", "sofia", self.post.pk, "unlike")
        self.assertFalse(CommunityPostLike.objects.exists())
        self.client.force_login(self.beta)
        self.assertEqual(self.action("comment_action", "varna", other_post.pk, comment.pk, "report", category="spam").status_code, 404)
        self.assertEqual(self.action("post_action", "sofia", self.post.pk, "report", category="bad").status_code, 400)
        for category in ("spam", "other"):
            self.assertEqual(self.action("post_action", "sofia", self.post.pk, "report", category=category).status_code, 200)
        record = CommunityReport.objects.get()
        self.assertEqual((record.reporter_id, record.category), (self.beta.pk, "spam"))
        staff = Client()
        staff.force_login(self.staff)
        admin_url = reverse("admin:games_communityreport_change", args=[record.pk])
        self.assertNotContains(staff.get(admin_url, **HTML), 'name="reporter"')
        unsafe_lookup = reverse("admin:games_communityreport_changelist") + "?reporter__id__exact=" + str(self.beta.pk)
        self.assertEqual(staff.get(unsafe_lookup, **HTML).status_code, 400)
        self.assertEqual(staff.post(admin_url, {"status": "upheld", "_save": "Save"}, **HTML).status_code, 302)
        self.assertEqual(self.visit("discussion", "sofia", self.post.pk).status_code, 404)

    def test_event_organizer_permission_states_filters_and_no_event_community(self):
        payload = {
            "title": "Sample race", "description": "A demo tournament.", "category": "racing",
            "scheduled_at": (timezone.now() + timedelta(days=2)).isoformat(),
            "age_category": "all_ages", "supervision": "facilitated_demo", "game_id": self.first.pk,
        }
        self.assertEqual(self.action("community_action", "sofia", "event", **payload).status_code, 403)
        self.client.force_login(self.organizer)
        self.assertEqual(self.action("community_action", "sofia", "event", **payload).status_code, 200)
        event = CommunityEvent.objects.get()
        self.assertEqual(self.visit("event_detail", "sofia", event.pk).status_code, 404)
        moderate_content(event, self.staff, Moderation.APPROVED, event.updated_at, event_state=CommunityEvent.State.SCHEDULED)
        self.assertContains(self.visit("all_events", category="racing", game=self.first.pk), "Sample race")
        self.assertNotContains(self.visit("all_events", category="board"), "Sample race")
        self.assertContains(self.visit("event_detail", "sofia", event.pk), "Demo event")
        self.assertContains(self.visit("detail", "varna"), "No upcoming demo events.")

    def test_modification_busy_errors_use_no_store_and_retry_after(self):
        import sqlite3
        cause = sqlite3.OperationalError("locked")
        cause.sqlite_errorcode = sqlite3.SQLITE_BUSY
        wrapped = OperationalError("locked")
        wrapped.__cause__ = cause
        with patch("games.community_views.write_community", side_effect=wrapped):
            result = self.action("community_action", "sofia", "join")
        self.assertEqual(result.status_code, 503)
        self.assertIn("no-store", result.headers["Cache-Control"])
        self.assertEqual(result.headers["Retry-After"], "1")

    def test_inactive_and_private_admin_relations_are_not_public(self):
        self.client.force_login(self.staff)
        for model in ("communitymembership", "communitygameinterest", "communitypostlike"):
            self.assertEqual(self.client.get(reverse(f"admin:games_{model}_changelist"), **HTML).status_code, 403)
        self.assertNotContains(self.visit("all_events", period="all"), "Inactive")

    def test_query_count_does_not_scale_with_catalog_or_discussion_rows(self):
        CommunityComment.objects.create(post=self.post, author=self.beta, content="A starting comment.",
                                        moderation_status=Moderation.APPROVED)
        with CaptureQueriesContext(connection) as initial:
            self.visit("catalog")
            self.visit("discussion", "sofia", self.post.pk)
        for index in range(8):
            Community.objects.create(name=f"Sample {index}", city_theme="Test", slug=f"sample-{index}",
                                     country_code="BG", description="Gaming topics.")
            CommunityComment.objects.create(post=self.post, author=self.beta, content="A tip.",
                                            moderation_status=Moderation.APPROVED)
        with CaptureQueriesContext(connection) as expanded:
            self.visit("catalog")
            self.visit("discussion", "sofia", self.post.pk)
        self.assertEqual(len(initial), len(expanded))


class CommunitySchemaTests(TransactionTestCase):
    def migration(self, name):
        MigrationExecutor(connection).migrate([("games", name)])

    def restore_latest_schema(self):
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    def legacy_city(self):
        apps = MigrationExecutor(connection).loader.project_state([("games", MIGRATION)]).apps
        return apps.get_model("games", "Community").objects.create(
            name="Sample", slug="sample", city_theme="Test", country_code="BG",
        )

    def historical(self, migration, name):
        return MigrationExecutor(connection).loader.project_state([("games", migration)]).apps.get_model("games", name)

    def test_game_community_upgrade_preserves_city_members_and_discussions(self):
        self.addCleanup(self.restore_latest_schema)
        self.migration("0024_demo_teammates")
        city = self.legacy_city()
        owner = User.objects.create_user(username="writer")
        member = self.historical("0024_demo_teammates", "CommunityMembership").objects.create(community_id=city.pk, user_id=owner.pk)
        linked = game("Original", 711)
        post = self.historical("0024_demo_teammates", "CommunityPost").objects.create(community_id=city.pk, author_id=owner.pk, game_id=linked.pk,
                                            title="Existing", content="Original post.", category="tips")
        game("Removable on 0024").delete()
        self.migration("0025_game_communities")
        current = self.historical("0025_game_communities", "Community").objects.get(pk=city.pk)
        self.assertEqual((current.game_id, current.city_theme, current.country_code), (None, "Test", "BG"))
        member.refresh_from_db()
        post.refresh_from_db()
        self.assertEqual((member.community_id, post.community_id, post.game_id), (city.pk, city.pk, linked.pk))
        self.assertEqual(post.content, "Original post.")
        self.assertEqual(Community.objects.count(), 1)
        with connection.cursor() as cursor:
            self.assertEqual(cursor.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertFalse(cursor.execute("PRAGMA foreign_key_check").fetchall())

    def test_0021_legacy_deletes_still_work_and_migrated_foreign_keys_protect(self):
        self.addCleanup(self.restore_latest_schema)
        self.migration("0021_compatibility_sharing_settings")
        legacy = User.objects.create_user(username="existing")
        previous = game("Previous")
        entry = LibraryEntry.objects.create(user=legacy, game=previous)
        Review.objects.create(user=legacy, game=previous, rating=8, comment="Review.")
        unrelated = game("Unrelated")
        unrelated.delete()
        User.objects.create_user(username="deletable").delete()
        self.assertEqual(LibraryEntry.objects.get(pk=entry.pk).game_id, previous.pk)
        self.migration(MIGRATION)
        community = self.legacy_city()
        membership = self.historical(MIGRATION, "CommunityMembership").objects.create(community_id=community.pk, user_id=legacy.pk)
        CommunityGameInterest.objects.create(membership_id=membership.pk, game=previous)
        with self.assertRaises(ProtectedError):
            previous.delete()
        with self.assertRaises(ProtectedError):
            legacy.delete()
        with self.assertRaises(IntegrityError), transaction.atomic():
            CommunityReport.objects.create(reporter=legacy, category="other")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.historical(MIGRATION, "CommunityMembership").objects.create(community_id=community.pk, user_id=legacy.pk)
        self.assertEqual(Review.objects.filter(game=previous).count(), 1)
        self.assertTrue(LibraryEntry.objects.filter(user=legacy, game=previous).exists())

    def test_catalog_merge_preserves_all_dependencies_on_both_schemas(self):
        self.addCleanup(self.restore_latest_schema)
        self.migration("0021_compatibility_sharing_settings")
        user = User.objects.create_user(username="legacy")
        account = SteamAccount.objects.create(user=user, steam_id="123")

        def pair(app, igdb):
            source = game(f"Steam {app}")
            Game.objects.filter(pk=source.pk).update(steam_id=app)
            target = game(f"Catalog {igdb}", igdb)
            confirmed(app, igdb)
            LibraryEntry.objects.create(user=user, game=source, status="completed")
            Review.objects.create(user=user, game=source, rating=9)
            SteamOwnedGame.objects.create(steam_account=account, steam_app_id=app, name="Steam", game=source)
            return CatalogMerge(source.pk, target.pk, igdb, app)

        old = pair(555, 777)
        merge_catalog_games([old], apply=True)
        self.assertTrue(all(model.objects.filter(game_id=old.target_id).exists() for model in (LibraryEntry, Review, SteamOwnedGame)))
        self.migration(MIGRATION)
        protected = pair(556, 778)
        community = self.legacy_city()
        membership = self.historical(MIGRATION, "CommunityMembership").objects.create(community_id=community.pk, user_id=user.pk)
        CommunityGameInterest.objects.create(membership_id=membership.pk, game_id=protected.source_id)
        with self.assertRaises(CatalogConflict):
            merge_catalog_games([protected], apply=True)
        self.assertTrue(all(model.objects.filter(game_id=protected.source_id).exists()
                            for model in (LibraryEntry, Review, SteamOwnedGame, CommunityGameInterest)))

    def test_optional_game_migration_preserves_posts_and_relinks_discussions_on_merge(self):
        self.addCleanup(self.restore_latest_schema)
        self.migration(MIGRATION)
        old_models = MigrationExecutor(connection).loader.project_state([("games", MIGRATION)]).apps
        member = User.objects.create_user(username="writer")
        community = self.legacy_city()
        post_id = old_models.get_model("games", "CommunityPost").objects.create(
            community_id=community.pk, author_id=member.pk, title="Legacy post", content="Text.", category="tips",
        ).pk
        game("Removable on schema 0022").delete()
        self.migration(RELATED_DISCUSSIONS_MIGRATION)
        post = self.historical(RELATED_DISCUSSIONS_MIGRATION, "CommunityPost").objects.get(pk=post_id)
        self.assertIsNone(post.game_id)
        old = Game.objects.create(title="Source", release_year=2025, steam_id=810)
        target = game("Canonical", 910)
        confirmed(810, 910)
        CommunityPost.objects.filter(pk=post.pk).update(game=old)
        pair = CatalogMerge(old.pk, target.pk, 910, 810)
        self.assertEqual(merge_catalog_games([pair])[0].discussions, 1)
        merge_catalog_games([pair], apply=True)
        post.refresh_from_db()
        self.assertEqual((post.game_id, post.title), (target.pk, "Legacy post"))

    def test_concurrent_requests_for_membership_and_library_are_idempotent(self):
        user = User.objects.create_user(username="participant")
        selected = game("Game")
        community = Community.objects.create(
            name="Sample", slug="sample", city_theme="Test", country_code="BG",
            statistics_snapshot={"game_ids": [selected.pk], "genre_ids": []}, statistics_published_at=timezone.now(),
        )
        barrier = Barrier(2)

        def run():
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                write_community(lambda: change_membership(community, user, "join"))
                return write_community(lambda: plan_to_play(community, user, selected.pk))
            finally:
                close_old_connections()

        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(run) for _ in range(2)]
            results = [job.result(timeout=10) for job in jobs]
        self.assertEqual(CommunityMembership.objects.count(), 1)
        self.assertEqual(LibraryEntry.objects.count(), 1)
        self.assertIn("Saved as Plan to Play in My Library.", results)

    def test_concurrent_edit_prevents_approval_of_an_older_revision(self):
        author = User.objects.create_user(username="writer")
        moderator = User.objects.create_superuser(username="reviewer")
        community = Community.objects.create(name="Sample", slug="sample", city_theme="Test", country_code="BG")
        CommunityMembership.objects.create(community=community, user=author)
        post = CommunityPost.objects.create(community=community, author=author, title="Original",
                                            content="Original content.", category="general")
        editing = Event()
        approving = Event()

        def edit():
            def change():
                record = CommunityPost.objects.get(pk=post.pk)
                save_post(community, author, {"title": "Revised", "content": "Revised content.", "category": "general"},
                          post=record)
                editing.set()
                if not approving.wait(5):
                    raise TimeoutError("Moderator did not attempt approval.")
            try:
                write_community(change)
            finally:
                close_old_connections()

        def approve():
            def change():
                current = CommunityPost.objects.get(pk=post.pk)
                moderate_content(current, moderator, Moderation.APPROVED, post.updated_at)
            try:
                if not editing.wait(5):
                    raise TimeoutError("Author did not start editing.")
                approving.set()
                write_community(change)
            finally:
                close_old_connections()

        with ThreadPoolExecutor(2) as pool:
            edit_result = pool.submit(edit)
            approval_result = pool.submit(approve)
            edit_result.result(timeout=10)
            with self.assertRaises(StaleSubmission):
                approval_result.result(timeout=10)
        post.refresh_from_db()
        self.assertEqual((post.title, post.moderation_status), ("Revised", Moderation.PENDING))


class DatabaseProvenanceTests(TestCase):
    def test_original_copies_and_replacement_files_are_rejected(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            original = root / "db.sqlite3"
            original.write_bytes(b"test original")
            demo_path = root / "demo.sqlite3"
            demo_path.touch()
            copied = root / "copy.sqlite3"
            copied.write_bytes(original.read_bytes())
            demo = CommunityDemo(demo_path, database_identity(demo_path), {}, root)
            with self.settings(BASE_DIR=root), patch("games.services.community_access.connection") as database:
                database.vendor = "sqlite"
                for path, expected in ((original, False), (copied, False), (demo_path, True)):
                    database.settings_dict = {"NAME": path}
                    self.assertEqual(verified_demo_database(demo), expected)
                demo_path.rename(root / "retained.sqlite3")
                demo_path.write_bytes(original.read_bytes())
                self.assertFalse(verified_demo_database(demo))
