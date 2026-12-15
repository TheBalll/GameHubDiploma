from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from games.models import IgdbFeatureName, IgdbGameMetadata
from games.services.community_demo_data import GENRES
from games.services.teammate_actions import change_participation, create_listing, submit_request
from games.services.teammate_builder import GENRE_TEMPLATES, builder_catalog, builder_templates
from games.teammate_models import ParticipationState, TeamListing
from games.teammate_options import MAX_TEAM_SIZE, ROLES, GameMode, Playstyle, RoleCategory, TeamObjective

from .test_teammate_foundation import approve_listing, game, make_draft, setup_demo


class SmartBuilderTests(TestCase):
    def test_all_demo_genres_and_goals_have_valid_editable_setups(self):
        templates = builder_templates()
        for genre in GENRES:
            self.assertIn(GENRE_TEMPLATES[genre.casefold()], templates)
        for key, setup in templates.items():
            with self.subTest(template=key):
                self.assertIn(setup["owner"], ROLES)
                self.assertIn(setup["goal"], TeamObjective.values)
                self.assertEqual(set(setup["variants"]), set(TeamObjective.values))
                for variant in setup["variants"].values():
                    self.assertIn(variant["playstyle"], Playstyle.values)
                    self.assertTrue(variant["roles"])
                    for role, count in variant["roles"].items():
                        self.assertIn(role, ROLES)
                        self.assertGreater(count, 0)
                    self.assertLessEqual(1 + sum(variant["roles"].values()), MAX_TEAM_SIZE)
        strategy = templates[RoleCategory.STRATEGY]["variants"]
        self.assertNotEqual(strategy["training"]["roles"], strategy["casual_play"]["roles"])

    def test_batched_features_preserve_unknowns_and_require_verified_mode_names(self):
        games = {}
        for index in range(1, 7):
            item = game(f"Local {index}", igdb_id=index)
            item.genre = "Unknown"
            games[item.pk] = item
            IgdbGameMetadata.objects.create(igdb_id=index, genres=[1], game_modes=[2, 3] if index > 1 else [3])
        for kind, key, name in (("genres", 1, "Racing"), ("game_modes", 2, "Co-operative"),
                                ("game_modes", 3, "Single player"), ("genres", 3, "Multiplayer")):
            IgdbFeatureName.objects.create(kind=kind, igdb_id=key, name=name, observed_at=timezone.now())
        with self.assertNumQueries(2):
            profiles = builder_catalog(games)
        self.assertEqual(profiles[item.pk], {"template": RoleCategory.RACING, "modes": [GameMode.CO_OP]})
        self.assertEqual(profiles[next(iter(games))]["modes"], [])
        item.igdb_id = None
        self.assertEqual(builder_catalog({item.pk: item})[item.pk], {"template": RoleCategory.GENERAL, "modes": []})

    def test_practice_profiles_keep_catalog_categories_themes_and_verified_modes(self):
        shooter = game("Sample shooter", igdb_id=100)
        puzzle = game("Sample puzzle", igdb_id=101)
        unknown = game("Unclassified", igdb_id=102)
        shooter.genre, puzzle.genre, unknown.genre = "Shooter, Strategy", "Platform, Puzzle", "Unknown"
        for kind, key, name in (("themes", 21, "Survival"), ("game_modes", 3, "Co-operative")):
            IgdbFeatureName.objects.create(kind=kind, igdb_id=key, name=name, observed_at=timezone.now())
        IgdbGameMetadata.objects.create(igdb_id=100, game_modes=[3], themes=[21])
        with self.assertNumQueries(2):
            profiles = builder_catalog({item.pk: item for item in (shooter, puzzle, unknown)}, practice=True)
        self.assertEqual(profiles[shooter.pk]["templates"], [RoleCategory.TACTICAL, RoleCategory.STRATEGY, RoleCategory.SURVIVAL])
        self.assertEqual(profiles[shooter.pk]["modes"], [GameMode.CO_OP])
        self.assertEqual(profiles[puzzle.pk]["templates"][0], "puzzle")
        self.assertEqual(profiles[puzzle.pk]["modes"], [])
        self.assertEqual(profiles[unknown.pk]["templates"], [RoleCategory.GENERAL])

        setups = builder_templates(practice=True)
        self.assertEqual(setups[RoleCategory.RPG]["owner"], "coordinator")
        self.assertEqual(setups[RoleCategory.RACING]["variants"]["casual_play"]["roles"],
                         {"practice_partner": 1, "coordinator": 1})
        self.assertEqual(setups[RoleCategory.SURVIVAL]["variants"]["resource_gathering"]["roles"],
                         {"gatherer": 2, "resource_manager": 1})
        self.assertEqual(builder_templates()[RoleCategory.RPG]["owner"], "tank")

    def test_builder_is_guarded_read_only_and_edit_exposes_only_occupied_counts(self):
        owner = User.objects.create_user(username="demo-owner")
        player = User.objects.create_user(username="demo-player")
        setup_demo(self, owner, player)
        self.enterContext(patch("games.services.community_access.verified_demo_database", return_value=True))
        create = reverse("teammates:create")
        self.assertEqual(self.client.get(create, HTTP_HOST="localhost").status_code, 404)
        self.client.force_login(owner)
        selected = game()
        page = self.client.get(create, HTTP_HOST="localhost")
        self.assertContains(page, "Review suggested setup")
        self.assertFalse(TeamListing.objects.exists())
        team = create_listing(owner, make_draft(selected), {"support": 2}, uuid4())
        approve_listing(team)
        request = submit_request(player, team.pk, "support", uuid4(), team.updated_at)
        edit = reverse("teammates:edit", args=[team.pk])
        self.assertEqual(self.client.get(edit, HTTP_HOST="localhost").context["builder"]["occupied"], {})
        change_participation(owner, team.pk, request.pk, ParticipationState.ACCEPTED)
        page = self.client.get(edit, HTTP_HOST="localhost")
        self.assertEqual(page.context["builder"]["occupied"], {"support": 1})
        self.assertNotContains(page, player.username)
        self.assertEqual(TeamListing.objects.count(), 1)
