from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import AnonymousUser, User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models import ProtectedError
from django.http import Http404
from django.test import RequestFactory, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from games.community_models import Community, Moderation
from games.models import Game
from games.services.catalog_merge import CatalogMerge, merge_catalog_games
from games.services.community_access import CommunityDemo, DemoAccount, database_identity
from games.services.community_actions import InvalidInput, StaleSubmission
from games.services.community_references import RELATED_DISCUSSIONS_MIGRATION
from games.services.teammate_access import require_teammate_account, teammates_demo
from games.services.teammate_actions import (
    ListingDraft, active_positions, change_listing_state, change_participation, create_listing, edit_listing,
    submit_request,
)
from games.services.teammate_references import TEAMMATES_MIGRATION
from games.teammate_models import (
    ListingState, ParticipationState, TeamListing, TeamParticipation, TeamPosition, TeamReport,
)
from games.teammate_options import ROLES, GameMode, Playstyle, RoleCategory, TeamObjective

from .test_catalog_identity import confirmed


def game(title="Sample game", **identity):
    return Game.objects.create(title=title, description="A synthetic catalog game.", genre="Strategy",
                               release_year=2025, developer="Demo Studio", **identity)


def setup_demo(test, *users):
    roster = {user.pk: DemoAccount(user.username, f"Demo Player {index}") for index, user in enumerate(users, 1)}
    demo = CommunityDemo(Path("unused-in-unit-test"), (1, 1), roster, Path("."), teammates_enabled=True)
    test.enterContext(override_settings(COMMUNITY_DEMO=demo, DEBUG=True))
    test.enterContext(patch("games.services.teammate_access.verified_demo_database", return_value=True))


def make_draft(selected):
    return ListingDraft(selected.pk, "Learn the map", "Practice routes together.", TeamObjective.TRAINING,
                        GameMode.CO_OP, Playstyle.LEARNING, "strategist")


def approve_listing(team):
    team.moderation_status = Moderation.APPROVED
    team.save(update_fields=["moderation_status", "updated_at"])


class TeammateFoundationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="demo-owner")
        cls.first = User.objects.create_user(username="demo-first")
        cls.second = User.objects.create_user(username="demo-second")
        cls.outside = User.objects.create_user(username="outside")
        cls.game = game()

    def setUp(self):
        setup_demo(self, self.owner, self.first, self.second)
        self.draft = make_draft(self.game)

    def make_listing(self, slots=None):
        return create_listing(self.owner, self.draft, slots or {"support": 1}, uuid4())

    def test_role_categories_reuse_the_same_role_identifiers(self):
        self.assertIn(RoleCategory.RPG, ROLES["support"][2])
        self.assertIn(RoleCategory.MOBA, ROLES["support"][2])
        self.assertEqual(len([key for key, definition in ROLES.items() if definition[0] == "Builder"]), 1)
        self.assertEqual(set(RoleCategory), {category for _, _, categories in ROLES.values() for category in categories})
        self.assertTrue(all(description for _, description, _ in ROLES.values()))

    def test_create_is_idempotent_and_validates_content_and_size_in_the_backend(self):
        key = uuid4()
        team = create_listing(self.owner, self.draft, {"support": 2}, key)
        self.assertEqual(team.moderation_status, Moderation.PENDING)
        self.assertEqual(1 + active_positions(team).count(), 3)
        self.assertEqual(create_listing(self.owner, self.draft, {"support": 2}, key).pk, team.pk)
        with self.assertRaises(Http404):
            create_listing(self.first, self.draft, {"support": 2}, key)
        with self.assertRaises(PermissionDenied):
            create_listing(self.outside, self.draft, {"support": 2}, uuid4())
        for slots in ({}, {"fake": 2}, {"support": True}, {"support": 12}):
            with self.subTest(slots=slots), self.assertRaises(InvalidInput):
                create_listing(self.owner, self.draft, slots, uuid4())
        for draft in (replace(self.draft, title=" "), replace(self.draft, playstyle="unlisted"),
                      replace(self.draft, description="Find the invitation at https://example.com")):
            with self.subTest(draft=draft), self.assertRaises(ValidationError):
                create_listing(self.owner, draft, {"support": 1}, uuid4())
        self.assertEqual(TeamListing.objects.count(), 1)
        self.assertEqual(TeamPosition.objects.count(), 2)

    def test_acceptance_and_leave_respect_owner_and_role(self):
        team = self.make_listing()
        with self.assertRaises(Http404):
            submit_request(self.first, team.pk, "support", uuid4(), team.updated_at)
        approve_listing(team)
        for user, role in ((self.owner, "support"), (self.first, "strategist")):
            with self.assertRaises(InvalidInput):
                submit_request(user, team.pk, role, uuid4(), team.updated_at)
        key = uuid4()
        request = submit_request(self.first, team.pk, "support", key, team.updated_at)
        self.assertIsNone(request.position_id)
        self.assertEqual(active_positions(team).filter(occupied=False).count(), 1)
        with self.assertRaises(Http404):
            change_participation(self.second, team.pk, request.pk, ParticipationState.ACCEPTED)
        with self.assertRaises(InvalidInput):
            submit_request(self.first, team.pk, "support", uuid4(), team.updated_at)
        accepted = change_participation(self.owner, team.pk, request.pk, ParticipationState.ACCEPTED)
        self.assertEqual(accepted.position.role, "support")
        self.assertEqual(active_positions(team).filter(occupied=True).count(), 1)
        left = change_participation(self.first, team.pk, request.pk, ParticipationState.LEFT)
        self.assertEqual(left.position_id, accepted.position_id)
        self.assertEqual(active_positions(team).filter(occupied=False).count(), 1)
        self.assertEqual(submit_request(self.first, team.pk, "support", key, team.updated_at).status,
                         ParticipationState.LEFT)

    def test_removed_synthetic_accounts_cannot_create_or_receive_new_approvals(self):
        team = self.make_listing()
        approve_listing(team)
        entry = submit_request(self.first, team.pk, "support", uuid4(), team.updated_at)
        User.objects.filter(pk=self.first.pk).update(is_active=False)
        with self.assertRaises(InvalidInput):
            change_participation(self.owner, team.pk, entry.pk, ParticipationState.ACCEPTED)
        User.objects.filter(pk=self.owner.pk).update(username="renamed-owner")
        with self.assertRaises(Http404):
            submit_request(self.second, team.pk, "support", uuid4(), team.updated_at)

    def test_edits_preserve_occupied_slots_and_cancel_old_pending_requests(self):
        team = self.make_listing({"support": 2})
        approve_listing(team)
        first = submit_request(self.first, team.pk, "support", uuid4(), team.updated_at)
        second = submit_request(self.second, team.pk, "support", uuid4(), team.updated_at)
        accepted = change_participation(self.owner, team.pk, first.pk, ParticipationState.ACCEPTED)
        revision = team.updated_at
        with self.assertRaises(InvalidInput):
            edit_listing(self.owner, team.pk, self.draft, {"tank": 1}, revision)
        with self.assertRaises(Http404):
            edit_listing(self.first, team.pk, self.draft, {"support": 1}, revision)
        team.refresh_from_db()
        self.assertEqual((team.moderation_status, team.updated_at), (Moderation.APPROVED, revision))
        self.assertEqual(active_positions(team).count(), 2)
        edit_listing(self.owner, team.pk, self.draft, {"support": 1, "tank": 1}, revision)
        team.refresh_from_db()
        self.assertEqual(team.moderation_status, Moderation.PENDING)
        self.assertEqual(list(active_positions(team).filter(occupied=True).values_list("pk", flat=True)), [accepted.position_id])
        second.refresh_from_db()
        self.assertEqual(second.status, ParticipationState.CANCELLED)
        with self.assertRaises(StaleSubmission):
            change_participation(self.owner, team.pk, second.pk, ParticipationState.ACCEPTED)
        with self.assertRaises(StaleSubmission):
            edit_listing(self.owner, team.pk, self.draft, {"support": 2}, revision)

    def test_closing_and_archiving_keep_participation_history(self):
        team = self.make_listing()
        approve_listing(team)
        request = submit_request(self.first, team.pk, "support", uuid4(), team.updated_at)
        pending = submit_request(self.second, team.pk, "support", uuid4(), team.updated_at)
        accepted = change_participation(self.owner, team.pk, request.pk, ParticipationState.ACCEPTED)
        closed = change_listing_state(self.owner, team.pk, ListingState.CLOSED, team.updated_at)
        pending.refresh_from_db()
        self.assertEqual(pending.status, ParticipationState.CANCELLED)
        with self.assertRaises(InvalidInput):
            change_listing_state(self.owner, team.pk, ListingState.OPEN, closed.updated_at)
        archived = change_listing_state(self.owner, team.pk, ListingState.ARCHIVED, closed.updated_at)
        accepted.refresh_from_db()
        self.assertEqual(accepted.status, ParticipationState.ENDED)
        self.assertIsNotNone(accepted.position_id)
        with self.assertRaises(InvalidInput):
            change_listing_state(self.owner, team.pk, ListingState.OPEN, archived.updated_at)

    def test_database_enforces_listing_position_and_participation_constraints(self):
        team = self.make_listing({"support": 2})
        position = team.positions.get(number=1)
        second_position = team.positions.get(number=2)
        TeamParticipation.objects.create(team=team, user=self.first, requested_role="support", position=position,
                                         status=ParticipationState.ACCEPTED)
        with self.assertRaises(IntegrityError), transaction.atomic():
            TeamListing.objects.filter(pk=team.pk).update(lifecycle="invalid")
        for fields in ({"number": 1, "role": "tank"}, {"number": 12, "role": "tank"}, {"number": 3, "role": "unlisted"}):
            with self.subTest(fields=fields), self.assertRaises(IntegrityError), transaction.atomic():
                TeamPosition.objects.create(team=team, **fields)
        for user, status, seat in (
            (self.first, ParticipationState.PENDING, None),
            (self.second, ParticipationState.ACCEPTED, None),
            (self.second, ParticipationState.ACCEPTED, position),
            (self.second, ParticipationState.PENDING, second_position),
            (self.second, "invalid", None),
        ):
            with self.subTest(status=status, seat=seat), self.assertRaises(IntegrityError), transaction.atomic():
                TeamParticipation.objects.create(team=team, user=user, requested_role="support", position=seat, status=status)

    def test_report_versions_are_unique_and_parents_are_protected(self):
        community = Community.objects.create(name="Sample", slug="sample", city_theme="Demo", country_code="BG")
        team = create_listing(self.owner, replace(self.draft, community_id=community.pk), {"support": 1}, uuid4())
        fields = {"team": team, "reporter": self.first, "category": "other", "listing_revision": team.updated_at}
        TeamReport.objects.create(**fields)
        with self.assertRaises(IntegrityError), transaction.atomic():
            TeamReport.objects.create(**fields)
        TeamReport.objects.create(**{**fields, "listing_revision": timezone.now()})
        for record in (community, self.game, self.owner, self.first, team):
            with self.subTest(model=type(record)), self.assertRaises(ProtectedError):
                record.delete()


class TeammateSchemaTests(TransactionTestCase):
    def test_schema_0023_preserves_deletes_and_a_legacy_merge_before_upgrade(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        executor.migrate([("games", RELATED_DISCUSSIONS_MIGRATION)])
        game().delete()
        User.objects.create_user(username="legacy-user").delete()
        legacy = executor.loader.project_state([("games", RELATED_DISCUSSIONS_MIGRATION)]).apps
        city = legacy.get_model("games", "Community").objects.create(
            name="Old", slug="old", city_theme="Old", country_code="BG",
        )
        Community.objects.only("pk").get(pk=city.pk).delete()
        source = game(steam_id=801)
        target = game(igdb_id=901)
        confirmed(801, 901)
        plan = merge_catalog_games([CatalogMerge(source.pk, target.pk, 901, 801)], apply=True)[0]
        self.assertIsNone(plan.teams)
        MigrationExecutor(connection).migrate(latest)
        self.assertTrue(all(not model.objects.exists() for model in (TeamListing, TeamPosition, TeamParticipation, TeamReport)))
        self.assertTrue(Game.objects.filter(pk=target.pk, steam_id=801).exists())
        self.assertIn(("games", TEAMMATES_MIGRATION), MigrationExecutor(connection).loader.applied_migrations)

    def test_catalog_merge_moves_listing_in_place_without_losing_children(self):
        owner = User.objects.create_user(username="demo-owner")
        player = User.objects.create_user(username="demo-player")
        setup_demo(self, owner, player)
        source = game(steam_id=802)
        team = create_listing(owner, make_draft(source), {"support": 1}, uuid4())
        approve_listing(team)
        entry = submit_request(player, team.pk, "support", uuid4(), team.updated_at)
        accepted = change_participation(owner, team.pk, entry.pk, ParticipationState.ACCEPTED)
        report = TeamReport.objects.create(team=team, reporter=player, category="other", listing_revision=team.updated_at)
        target = game(igdb_id=902)
        confirmed(802, 902)
        pair = CatalogMerge(source.pk, target.pk, 902, 802)
        self.assertEqual(merge_catalog_games([pair])[0].teams, 1)
        merge_catalog_games([pair], apply=True)
        team.refresh_from_db()
        self.assertEqual(team.game_id, target.pk)
        self.assertEqual(team.participations.get().position_id, accepted.position_id)
        self.assertEqual(team.reports.get().pk, report.pk)
        self.assertFalse(Game.objects.filter(pk=source.pk).exists())

    def test_concurrent_approvals_allocate_the_last_place_once(self):
        owner = User.objects.create_user(username="demo-owner")
        first = User.objects.create_user(username="demo-first")
        second = User.objects.create_user(username="demo-second")
        setup_demo(self, owner, first, second)
        team = create_listing(owner, make_draft(game()), {"support": 1}, uuid4())
        approve_listing(team)
        requests = [submit_request(user, team.pk, "support", uuid4(), team.updated_at) for user in (first, second)]
        barrier = Barrier(2)

        def accept(request_id):
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                change_participation(owner, team.pk, request_id, ParticipationState.ACCEPTED)
                return "accepted"
            except StaleSubmission:
                return "stale"
            finally:
                close_old_connections()

        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(accept, item.pk) for item in requests]
            self.assertCountEqual([job.result(timeout=10) for job in jobs], ["accepted", "stale"])
        self.assertEqual(team.participations.filter(status=ParticipationState.ACCEPTED).count(), 1)
        self.assertEqual(team.participations.filter(status=ParticipationState.PENDING).count(), 1)
        self.assertFalse(active_positions(team).filter(occupied=False).exists())


class TeammateAccessTests(TestCase):
    def test_opt_in_and_verified_database_are_required_for_requests_and_writes(self):
        player = User.objects.create_user(username="demo-member")
        outsider = User.objects.create_user(username="outsider", is_staff=True)
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve(strict=True)
            demo_path = root / "demo.sqlite3"
            original = root / "db.sqlite3"
            copy = root / "copy.sqlite3"
            for path in (demo_path, original, copy):
                path.touch()
            demo = CommunityDemo(demo_path, database_identity(demo_path), {player.pk: DemoAccount(player.username, "Demo Member")},
                                 root, teammates_enabled=True)
            factory = RequestFactory(HTTP_HOST="localhost", REMOTE_ADDR="127.0.0.1")
            request = factory.get("/teammates/")
            request.user = player
            with override_settings(DEBUG=True, BASE_DIR=root, COMMUNITY_DEMO=demo), patch.dict(connection.settings_dict, NAME=demo_path):
                self.assertIs(teammates_demo(request), demo)
                self.assertIs(require_teammate_account(player), demo)
                for path in (original, copy):
                    with patch.dict(connection.settings_dict, NAME=path):
                        self.assertIsNone(teammates_demo(request))
                        with self.assertRaises(PermissionDenied):
                            require_teammate_account(player)
                with override_settings(COMMUNITY_DEMO=replace(demo, teammates_enabled=False)):
                    self.assertIsNone(teammates_demo(request))
                    with self.assertRaises(PermissionDenied):
                        require_teammate_account(player)
                with override_settings(DEBUG=False):
                    self.assertIsNone(teammates_demo(request))
                for headers in ({"HTTP_FORWARDED": "for=127.0.0.1"}, {"REMOTE_ADDR": "192.0.2.1"}, {"HTTP_HOST": "testserver"}):
                    blocked = factory.get("/teammates/", **headers)
                    blocked.user = player
                    self.assertIsNone(teammates_demo(blocked))
                for user in (outsider, AnonymousUser()):
                    request.user = user
                    self.assertIsNone(teammates_demo(request))
                request.user = player
                player.username = "changed-name"
                self.assertIsNone(teammates_demo(request))
                player.username = demo.accounts[player.pk].username
                demo_path.rename(root / "previous.sqlite3")
                demo_path.touch()
                self.assertIsNone(teammates_demo(request))
