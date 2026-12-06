import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError, OperationalError, connection, connections, transaction
from django.test import Client, TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from games.models import Game, LibraryEntry, Review, UserProfile
from games.services.catalog_identity import CatalogConflict, write_catalog
from games.services.catalog_merge import CatalogMerge, merge_catalog_games

from .test_catalog_identity import confirmed


AJAX = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
REVIEW_FIELDS = {"rating": 8, "comment": "Original review text"}


class ReviewUniquenessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.user = users.create_user("review-owner")
        cls.other = users.create_user("review-visitor")
        cls.staff = users.create_superuser("review-staff")
        UserProfile.objects.create(user=cls.user)
        cls.game = Game.objects.create(title="Review fixture", release_year=2020)
        cls.other_game = Game.objects.create(title="Other fixture", release_year=2021)

    def setUp(self):
        self.client.force_login(self.user)
        self.detail = reverse("game_detail", args=[self.game.pk])

    def review(self, *, user=None, game=None, **fields):
        return Review.objects.create(user=user or self.user, game=game or self.game, **(REVIEW_FIELDS | fields))

    def test_first_native_post_shows_edit_and_delete_instead_of_add(self):
        first = self.client.get(self.detail)
        self.assertContains(first, "<h2>Add Review</h2>", html=True)
        self.assertNotContains(first, "Review already exists")
        response = self.client.post(self.detail, REVIEW_FIELDS)
        self.assertRedirects(response, self.detail + "#reviews")
        review = Review.objects.get(user=self.user, game=self.game)
        page = self.client.get(self.detail)
        self.assertContains(page, f'id="review-{review.pk}"')
        self.assertContains(page, reverse("edit_review", args=[review.pk]))
        self.assertContains(page, "Edit Review")
        self.assertContains(page, reverse("delete_review", args=[review.pk]))
        self.assertNotContains(page, "<h2>Add Review</h2>", html=True)
        self.assertNotContains(page, "Review already exists")

    def test_ajax_duplicate_preserves_the_original_review_fields(self):
        first = self.client.post(self.detail, REVIEW_FIELDS, **AJAX)
        self.assertEqual(first.status_code, 201)
        original = Review.objects.values().get()
        second = self.client.post(self.detail, {"rating": 2, "comment": "Replacement"}, **AJAX)
        self.assertEqual(second.status_code, 409)
        self.assertFalse(second.json()["success"])
        self.assertIn("already have a review", second.json()["message"])
        self.assertEqual(second.json()["edit_url"], reverse("edit_review", args=[original["id"]]))
        self.assertEqual(Review.objects.values().get(), original)

    def test_stale_native_add_form_shows_existing_review_and_an_explanation(self):
        self.assertContains(self.client.get(self.detail), "<h2>Add Review</h2>", html=True)
        review = self.review()
        for fields in ({"rating": 3, "comment": "Other words"}, {"rating": "", "comment": ""}):
            with self.subTest(fields=fields):
                page = self.client.post(self.detail, fields)
                self.assertContains(page, "Review already exists", status_code=409)
                self.assertContains(page, "You've already reviewed this game. You can edit your existing review instead.",
                                    status_code=409)
                self.assertContains(
                    page,
                    f'<a href="{reverse("edit_review", args=[review.pk])}" class="edit-review-btn" '
                    f'data-review-id="{review.pk}" aria-haspopup="dialog" aria-controls="editReviewModal">Edit my review</a>',
                    html=True, status_code=409,
                )
                self.assertContains(page, 'aria-label="Dismiss review warning"', status_code=409)
                html = page.content.decode()
                self.assertLess(html.index("<h2>Reviews</h2>"), html.index('class="review-conflict"'))
                self.assertLess(html.index('class="review-conflict"'), html.index('class="review-card"'))
                self.assertNotContains(page, "<h2>Add Review</h2>", html=True, status_code=409)
        self.assertEqual(Review.objects.values_list("rating", "comment").get(), (8, REVIEW_FIELDS["comment"]))

    def test_database_enforces_pair_uniqueness_for_direct_writes(self):
        existing = self.review()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.review(rating=2, comment="Duplicate")
        self.assertEqual(Review.objects.values_list("pk", flat=True).get(), existing.pk)

    def test_review_uniqueness_allows_other_games_and_other_users(self):
        first = self.review()
        self.assertEqual(self.client.post(reverse("game_detail", args=[self.other_game.pk]), REVIEW_FIELDS, **AJAX).status_code, 201)
        self.client.force_login(self.other)
        page = self.client.get(self.detail)
        self.assertContains(page, first.comment)
        self.assertContains(page, "<h2>Add Review</h2>", html=True)
        self.assertNotContains(page, reverse("edit_review", args=[first.pk]))
        self.assertNotContains(page, reverse("delete_review", args=[first.pk]))
        self.assertEqual(self.client.post(self.detail, REVIEW_FIELDS, **AJAX).status_code, 201)
        self.assertCountEqual(Review.objects.values_list("user_id", "game_id"), [
            (self.user.pk, self.game.pk), (self.user.pk, self.other_game.pk), (self.other.pk, self.game.pk),
        ])

    def test_edit_prefills_fields_and_preserves_original_id_timestamp_and_owner(self):
        review = self.review()
        url = reverse("edit_review", args=[review.pk])
        form = self.client.get(url).context["form"]
        self.assertEqual((form["rating"].value(), form["comment"].value()), (review.rating, review.comment))
        page = self.client.post(url, {
            "rating": 9, "comment": "Updated text", "game": self.other_game.pk, "user": self.other.pk,
        }, **AJAX)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.json()["review"], {"id": review.pk, "rating": 9, "comment": "Updated text"})
        updated = Review.objects.get()
        expected = (review.pk, review.created_at, self.user.pk, self.game.pk)
        self.assertEqual((updated.pk, updated.created_at, updated.user_id, updated.game_id), expected)

    def test_delete_own_review_restores_add_and_allows_a_new_review(self):
        before = self.review()
        url = reverse("delete_review", args=[before.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertRedirects(self.client.post(url), self.detail + "#reviews")
        page = self.client.get(self.detail)
        self.assertContains(page, "<h2>Add Review</h2>", html=True)
        self.assertNotContains(page, before.comment)
        self.assertEqual(self.client.post(self.detail, REVIEW_FIELDS, **AJAX).status_code, 201)
        self.assertNotEqual(Review.objects.get().pk, before.pk)
        self.assertEqual(self.client.post(url).status_code, 404)
        self.assertEqual(Review.objects.count(), 1)

    def test_stale_edit_cannot_recreate_a_review_deleted_before_the_update(self):
        review = self.review()
        url = reverse("edit_review", args=[review.pk])

        def delete_before_update(operation):
            Review.objects.filter(pk=review.pk).delete()
            return operation()

        with patch("games.views.write_catalog", side_effect=delete_before_update):
            response = self.client.post(url, {"rating": 9, "comment": "Old form"}, **AJAX)
        self.assertEqual(response.status_code, 404)
        self.assertIn("no longer available", response.json()["message"])
        repeated = self.client.post(url, REVIEW_FIELDS, **AJAX)
        self.assertEqual(repeated.status_code, 404)
        self.assertEqual(repeated.json(), response.json())
        self.assertFalse(Review.objects.exists())

    def test_create_rechecks_that_the_game_still_exists_after_acquiring_the_write_lock(self):
        def merge_before_write(operation):
            source = Game.objects.get(pk=self.game.pk)
            source.steam_id = 801
            source.save(update_fields=["steam_id"])
            target = Game.objects.get(pk=self.other_game.pk)
            target.igdb_id = 701
            target.save(update_fields=["igdb_id"])
            confirmed(801, 701)
            merge_catalog_games([CatalogMerge(source.pk, target.pk, 701, 801)], apply=True)
            return write_catalog(operation)

        with patch("games.views.write_catalog", side_effect=merge_before_write):
            response = self.client.post(self.detail, REVIEW_FIELDS, **AJAX)
        self.assertEqual(response.status_code, 404)
        self.assertFalse(Review.objects.exists())

    def test_normal_user_cannot_edit_or_delete_another_users_review(self):
        review = self.review(user=self.other)
        edit = reverse("edit_review", args=[review.pk])
        delete = reverse("delete_review", args=[review.pk])
        profile_delete = reverse("delete_review_from_profile", args=[review.pk])
        self.assertEqual(self.client.get(edit).status_code, 404)
        self.assertEqual(self.client.post(edit, REVIEW_FIELDS).status_code, 404)
        self.assertEqual(self.client.post(delete).status_code, 403)
        self.assertEqual(self.client.post(profile_delete).status_code, 403)
        self.assertEqual(Review.objects.get().pk, review.pk)

    def test_staff_retains_profile_and_game_detail_moderation(self):
        detail_review = self.review()
        profile_review = self.review(game=self.other_game)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.post(reverse("delete_review", args=[detail_review.pk])).status_code, 302)
        self.assertRedirects(self.client.post(reverse("delete_review_from_profile", args=[profile_review.pk])),
                             reverse("public_profile", args=[self.user.pk]))
        self.assertFalse(Review.objects.exists())

    def test_guests_can_read_reviews_and_cannot_write(self):
        review = self.review()
        guest = Client()
        page = guest.get(self.detail)
        self.assertContains(page, review.comment)
        self.assertContains(page, "Login to Review")
        self.assertNotContains(page, reverse("edit_review", args=[review.pk]))
        self.assertNotContains(page, reverse("delete_review", args=[review.pk]))
        self.assertRedirects(guest.post(self.detail, REVIEW_FIELDS), reverse("login"))
        self.assertEqual(guest.post(self.detail, REVIEW_FIELDS, **AJAX).status_code, 403)
        for route in ("edit_review", "delete_review", "delete_review_from_profile"):
            self.assertEqual(guest.post(reverse(route, args=[review.pk]), REVIEW_FIELDS).status_code, 302)
        self.assertEqual(Review.objects.get().pk, review.pk)

    def test_review_writes_require_csrf(self):
        review = self.review(game=self.other_game)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        page = client.get(self.detail)
        for path in (self.detail, reverse("edit_review", args=[review.pk]), reverse("delete_review", args=[review.pk])):
            self.assertEqual(client.post(path, REVIEW_FIELDS).status_code, 403)
        token = page.cookies["csrftoken"].value
        self.assertEqual(client.post(self.detail, REVIEW_FIELDS, HTTP_X_CSRFTOKEN=token, **AJAX).status_code, 201)
        self.assertEqual(Review.objects.count(), 2)

    def test_invalid_ratings_and_blank_comments_are_rejected_on_add_and_edit(self):
        review = self.review(game=self.other_game)
        paths = (self.detail, reverse("edit_review", args=[review.pk]))
        for path in paths:
            for fields, field in (({"rating": 0}, "rating"), ({"rating": 11}, "rating"),
                                  ({"rating": "invalid"}, "rating"), ({"comment": "   "}, "comment")):
                with self.subTest(path=path, fields=fields):
                    response = self.client.post(path, REVIEW_FIELDS | fields, **AJAX)
                    self.assertEqual(response.status_code, 400)
                    self.assertIn(field, response.json()["errors"])
        page = self.client.post(self.detail, REVIEW_FIELDS | {"rating": 11})
        self.assertContains(page, "<h2>Add Review</h2>", html=True)
        self.assertTrue(page.context["form"].errors["rating"])
        self.assertEqual(Review.objects.values_list("rating", "comment").get(), (8, REVIEW_FIELDS["comment"]))

    def test_sqlite_lock_after_retries_returns_a_retryable_response(self):
        def locked(*args, **kwargs):
            cause = sqlite3.OperationalError("database is locked")
            cause.sqlite_errorcode = sqlite3.SQLITE_BUSY
            raise OperationalError("database is locked") from cause

        with patch("games.views.Review.objects.get_or_create", side_effect=locked) as attempt:
            response = self.client.post(self.detail, REVIEW_FIELDS, **AJAX)
        self.assertEqual(response.status_code, 503)
        self.assertIn("Please try again", response.json()["message"])
        self.assertGreater(attempt.call_count, 1)
        self.assertFalse(Review.objects.exists())

    def test_unrelated_database_failures_are_not_reported_as_review_duplicates(self):
        for error in (OperationalError("no such table"), IntegrityError("unrelated integrity failure")):
            with self.subTest(error=type(error)), patch("games.views.Review.save", side_effect=error):
                with self.assertRaises(type(error)):
                    self.client.post(self.detail, REVIEW_FIELDS, **AJAX)
        self.assertFalse(Review.objects.exists())

    def test_review_lifecycle_updates_the_community_average_and_keeps_library_separate(self):
        self.review(user=self.other, rating=4)
        entry = LibraryEntry.objects.create(user=self.user, game=self.game, status="completed")
        saved = LibraryEntry.objects.values().get(pk=entry.pk)

        def average():
            items = self.client.get(reverse("home")).context["community_picks"]
            return next((game.avg_rating, game.review_count) for game in items if game.pk == self.game.pk)

        self.assertEqual(average(), (4, 1))
        self.assertEqual(self.client.post(self.detail, REVIEW_FIELDS, **AJAX).status_code, 201)
        self.assertEqual(LibraryEntry.objects.values().get(pk=entry.pk), saved)
        self.assertEqual(average(), (6, 2))
        review = Review.objects.get(user=self.user)
        self.assertEqual(self.client.post(
            reverse("edit_review", args=[review.pk]), {"rating": 10, "comment": "Updated review"},
        ).status_code, 302)
        review.refresh_from_db()
        self.assertEqual((review.rating, review.comment), (10, "Updated review"))
        self.assertEqual(LibraryEntry.objects.values().get(pk=entry.pk), saved)
        self.assertEqual(average(), (7, 2))
        self.assertContains(self.client.get(reverse("profile")), review.comment)
        self.assertContains(self.client.get(reverse("public_profile", args=[self.user.pk])), review.comment)
        self.assertEqual(self.client.post(reverse("delete_review", args=[review.pk])).status_code, 302)
        self.assertEqual(average(), (4, 1))
        self.assertEqual(LibraryEntry.objects.values().get(pk=entry.pk), saved)

    def test_detail_and_profile_query_counts_do_not_grow_with_reviews(self):
        self.review()
        urls = (self.detail, reverse("profile"), reverse("public_profile", args=[self.user.pk]))

        def query_count(url):
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(self.client.get(url).status_code, 200)
            return len(queries)

        before = [query_count(url) for url in urls]
        for index in range(12):
            user = get_user_model().objects.create_user(f"more-reviewer-{index}")
            self.review(user=user)
            self.review(game=Game.objects.create(title=f"Other fixture {index}", release_year=2020))
        self.assertEqual([query_count(url) for url in urls], before)


class ReviewAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.staff = users.create_superuser("admin-review-staff")
        cls.owner = users.create_user("admin-review-owner")
        cls.game = Game.objects.create(title="Admin review fixture", release_year=2020)
        cls.other_game = Game.objects.create(title="Second admin fixture", release_year=2021)
        cls.review = Review.objects.create(user=cls.owner, game=cls.game, **REVIEW_FIELDS)

    def setUp(self):
        self.client.force_login(self.staff)

    def test_admin_rejects_duplicate_creation_and_allows_a_distinct_pair(self):
        url = reverse("admin:games_review_add")
        fields = REVIEW_FIELDS | {"user": self.owner.pk, "game": self.game.pk}
        response = self.client.post(url, fields)
        self.assertEqual(response.status_code, 200)
        self.assertIn("This user already has a review for this game.",
                      response.context["adminform"].form.non_field_errors())
        self.assertEqual(Review.objects.count(), 1)
        self.assertEqual(self.client.post(url, fields | {"game": self.other_game.pk}).status_code, 302)

    def test_admin_rejects_edit_to_conflict_and_can_edit_an_existing_pair(self):
        other = Review.objects.create(user=self.owner, game=self.other_game, **REVIEW_FIELDS)
        url = reverse("admin:games_review_change", args=[other.pk])
        fields = {"user": self.owner.pk, "game": self.game.pk, "rating": 10, "comment": "Admin edit"}
        response = self.client.post(url, fields)
        self.assertEqual(response.status_code, 200)
        self.assertIn("This user already has a review for this game.",
                      response.context["adminform"].form.non_field_errors())
        other.refresh_from_db()
        self.assertEqual((other.game_id, other.rating, other.comment), (self.other_game.pk, 8, REVIEW_FIELDS["comment"]))
        self.assertEqual(self.client.post(url, fields | {"game": self.other_game.pk}).status_code, 302)
        other.refresh_from_db()
        self.assertEqual((other.game_id, other.rating, other.comment), (self.other_game.pk, 10, "Admin edit"))


class ConcurrentReviewTests(TransactionTestCase):
    def setUp(self):
        self.author = get_user_model().objects.create_user("concurrent-reviewer")
        self.game = Game.objects.create(title="Concurrent fixture", release_year=2020)
        self.url = reverse("game_detail", args=[self.game.pk])

    def logged_in_client(self, user):
        client = Client()
        client.force_login(user)
        return client

    def run_post(self, client, url, fields, **headers):
        try:
            return client.post(url, fields, **headers)
        finally:
            connections.close_all()

    def test_two_simultaneous_posts_create_one_review_on_separate_connections(self):
        first, second = [self.logged_in_client(self.author) for _ in range(2)]
        barrier = Barrier(2, timeout=5)

        def wait_then_write(operation):
            db = connections["default"]
            db.ensure_connection()
            db_connection = db.connection
            barrier.wait()
            connection_ids.append(id(db_connection))
            return write_catalog(operation)

        connection_ids = []
        with patch("games.views.write_catalog", side_effect=wait_then_write), ThreadPoolExecutor(2) as pool:
            requests = [
                pool.submit(self.run_post, client, self.url, REVIEW_FIELDS | {"rating": rating}, **AJAX)
                for client, rating in ((first, 6), (second, 9))
            ]
            responses = [request.result(timeout=12) for request in requests]
        self.assertEqual(len(set(connection_ids)), 2)
        self.assertCountEqual((response.status_code for response in responses), (201, 409))
        created = next(response.json()["review"] for response in responses if response.status_code == 201)
        self.assertEqual(Review.objects.values_list("pk", "rating").get(), (created["id"], created["rating"]))

    def test_admin_and_public_creation_serialize_without_duplicate_or_server_error(self):
        admin = self.logged_in_client(get_user_model().objects.create_superuser("concurrent-admin"))
        author = self.logged_in_client(self.author)
        barrier = Barrier(2, timeout=5)

        def wait_then_write(operation):
            barrier.wait()
            return write_catalog(operation)

        with (
            patch("games.admin.write_catalog", side_effect=wait_then_write),
            patch("games.views.write_catalog", side_effect=wait_then_write),
            ThreadPoolExecutor(2) as pool,
        ):
            site = pool.submit(self.run_post, author, self.url, REVIEW_FIELDS, **AJAX)
            staff = pool.submit(self.run_post, admin, reverse("admin:games_review_add"),
                                REVIEW_FIELDS | {"user": self.author.pk, "game": self.game.pk})
            statuses = (site.result(timeout=12).status_code, staff.result(timeout=12).status_code)
        self.assertIn(statuses, ((409, 302), (201, 200)))
        self.assertEqual(Review.objects.count(), 1)


class ReviewCatalogMergeTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("merge-review-author")
        self.source = Game.objects.create(title="Steam fixture", steam_id=801, release_year=2020)
        self.target = Game.objects.create(title="IGDB fixture", igdb_id=701, release_year=2020)
        confirmed(801, 701)
        self.pair = CatalogMerge(self.source.pk, self.target.pk, 701, 801)

    def test_overlapping_reviews_refuse_merge_before_moving_any_dependency(self):
        for game in (self.source, self.target):
            Review.objects.create(user=self.user, game=game, **REVIEW_FIELDS)
        entry = LibraryEntry.objects.create(user=self.user, game=self.source)
        before = list(Review.objects.order_by("pk").values())
        with self.assertRaisesMessage(CatalogConflict, "overlapping Review"):
            merge_catalog_games([self.pair], apply=True)
        self.assertEqual(list(Review.objects.order_by("pk").values()), before)
        self.assertEqual(LibraryEntry.objects.values_list("game_id", flat=True).get(pk=entry.pk), self.source.pk)
        self.assertEqual(Game.objects.count(), 2)

    def test_merge_preserves_distinct_users_reviews_and_all_review_fields(self):
        other = get_user_model().objects.create_user("second-merge-author")
        Review.objects.create(user=self.user, game=self.source, **REVIEW_FIELDS)
        Review.objects.create(user=other, game=self.target, rating=4, comment="Second opinion")
        before = list(Review.objects.order_by("pk").values())
        merge_catalog_games([self.pair], apply=True)
        self.assertEqual(list(Review.objects.order_by("pk").values()),
                         [dict(row, game_id=self.target.pk) for row in before])
