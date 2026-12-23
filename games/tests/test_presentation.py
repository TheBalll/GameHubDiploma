import re
from secrets import token_urlsafe
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.models import User
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from games.community_models import Community, CommunityMembership
from games.models import Game, IgdbGameMetadata, IgdbFeatureName
from games.presentation import _workers, shutdown
from games.services.presentation_catalog import catalog_sample, seed_presentation
from games.teammate_models import TeamListing


@override_settings(DEBUG=True, GAMEHUB_PRESENTATION=True, ALLOWED_HOSTS=["127.0.0.1", "testserver"])
class LocalPresentationTests(TestCase):
    def setUp(self):
        self.addCleanup(shutdown)
        self.client = Client(enforce_csrf_checks=True, HTTP_HOST="127.0.0.1:8000")
        self.password = token_urlsafe()
        self.owner = User.objects.create_user(username="normal-presenter", password=self.password)

    def post(self, url, fields=None):
        return self.client.post(url, fields or {},
                                HTTP_X_CSRFTOKEN=self.client.cookies[settings.CSRF_COOKIE_NAME].value)

    def sign_in(self):
        self.client.get("/login/")
        self.assertEqual(self.post("/login/", {
            "username": self.owner.username, "password": self.password,
        }).status_code, 302)

    def test_explicit_local_access_only(self):
        page = "/demo/communities/"
        with patch("games.presentation._exchange") as exchange:
            self.assertEqual(self.client.get(page).status_code, 404)
            self.assertEqual(self.client.get("/presentation/teammates/").status_code, 404)
            self.assertEqual(self.client.get("/sandbox/teammates/").status_code, 404)
            self.sign_in()
            for flag in ("DEBUG", "GAMEHUB_PRESENTATION"):
                with override_settings(**{flag: False}):
                    self.assertNotContains(self.client.get("/friends/"), "/presentation/communities/")
                    self.assertEqual(self.client.get(page).status_code, 404)
            for meta in ({"HTTP_HOST": "testserver"}, {"REMOTE_ADDR": "192.0.2.1"},
                         {"HTTP_FORWARDED": "test"}, {"HTTP_X_FORWARDED_PROTO": "https"},
                         {"HTTP_X_REAL_IP": "127.0.0.1"}, {"HTTP_VIA": "test"}):
                self.assertEqual(self.client.get(page, **meta).status_code, 404)
            for url in ("/teammates/", "/communities/", "/compatibility/2/data/", "/demo/admin/",
                        "/presentation/unknown/", "/presentation/admin/",
                        "/demo/login/", "/sandbox/profile/", "/demo/games/../admin/"):
                self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.get("/presentation/teammates/", HTTP_X_FORWARDED_FOR="127.0.0.1").status_code, 404)
            self.assertEqual(self.post("/presentation/teammates/").status_code, 405)
            self.assertEqual(self.client.post("/sandbox/teammates/create/").status_code, 403)
            exchange.assert_not_called()

    @override_settings(GAMEHUB_PRESENTATION=False)
    def test_dashboard_links_respect_authentication_and_staff_permissions(self):
        guest = self.client.get('/')
        for path in ('/games/', '/upcoming/', '/login/', '/register/'):
            self.assertContains(guest, f'href="{path}"')
        for path in ('/steam/library/', '/library/', '/profile/', '/admin/'):
            self.assertNotContains(guest, f'href="{path}"')

        self.sign_in()
        home = self.client.get('/')
        for path in ('/games/', '/library/', '/friends/', '/profile/', '/settings/'):
            self.assertEqual(self.nav_href(home, 'gh-sidebar-nav', path), path)
        self.assertContains(self.client.get('/games/'), 'href="/upcoming/"')
        self.assertNotContains(self.client.get('/library/'), 'href="/steam/library/"')
        self.assertContains(self.client.get('/steam/'), 'href="/library/?platform=steam"')
        self.assertNotContains(home, 'href="/presentation/teammates/"')
        self.assertNotContains(home, 'href="/admin/"')
        self.assertContains(home, 'name="q"')
        self.assertContains(self.client.get('/search/', {'q': 'Test'}), 'href="/games/" aria-current="page"')
        self.assertContains(self.client.get('/friends/'), 'href="/friends/requests/"')

        self.owner.is_staff = True
        self.owner.save(update_fields=['is_staff'])
        self.assertContains(self.client.get('/'), 'href="/admin/"')

    def test_request_boundary_does_not_copy_the_normal_session(self):
        self.sign_in()
        with patch("games.presentation._exchange", return_value=(200, "html", "")) as exchange:
            self.post("/sandbox/teammates/compare/", {
                "username": self.owner.username, "password": self.password, "fit-role": "builder",
            })
            message = exchange.call_args.args[1]
            self.assertEqual(message["form"], {"fit-role": ["builder"]})
            self.assertFalse(any(value in str(message) for value in (
                self.password, self.owner.username, self.client.session.session_key,
                self.client.cookies[settings.CSRF_COOKIE_NAME].value,
            )))

    def test_only_project_public_catalog_fields_and_valid_cover_ids(self):
        Game.objects.bulk_create(
            Game(title=title, genre="Adventure, Racing", igdb_id=pk, steam_id=9000 + pk,
                 release_year=2026, developer="Excluded", description="Excluded",
                 background_image="https://invalid.example/private")
            for pk, title in enumerate(("Sample A", "Sample B", "Sample A", "No metadata"), 1)
        )
        IgdbGameMetadata.objects.bulk_create([
            IgdbGameMetadata(igdb_id=1, cover_image_id="cover_1", game_modes=[1, 2]),
            IgdbGameMetadata(igdb_id=2, cover_image_id="../invalid", game_modes=[1]),
            IgdbGameMetadata(igdb_id=3, game_modes=None),
        ])
        with self.assertNumQueries(3):
            entries, metadata, labels = catalog_sample()
        self.assertEqual(len(entries), 4)  # Identical titles can have distinct canonical identities.
        self.assertTrue(all("steam_id" not in row and "developer" not in row for row in entries))
        self.assertEqual(entries[0]["background_image"], "https://images.igdb.com/igdb/image/upload/t_cover_big/cover_1.jpg")
        self.assertEqual(entries[1]["background_image"], "")
        with self.assertRaises(ValueError):
            seed_presentation(None, [], None)
        self.assertEqual(Game.objects.filter(developer="Excluded").count(), 4)

    def seed_catalog(self):
        for kind, pk, label in [("genres", 1, "Strategy"), ("genres", 2, "Adventure"),
                                ("game_modes", 2, "Multiplayer"), ("game_modes", 3, "Co-operative")]:
            IgdbFeatureName.objects.create(kind=kind, igdb_id=pk, name=label, observed_at=timezone.now())
        for i in range(80):
            Game.objects.create(igdb_id=i + 100, title=f"Game {i}", genre="Strategy", release_year=2019)
            IgdbGameMetadata.objects.create(igdb_id=i + 100, cover_image_id=f"image{i}",
                                            game_modes=[2, 3], genres=[1 + i % 2])

    def test_normal_game_details_use_the_same_local_catalog_cards(self):
        game = Game.objects.create(title="Source", igdb_id=100, release_year=2019)
        similar = Game.objects.create(title="Same catalog reference", igdb_id=101, release_year=2020, genre="Adventure")
        IgdbGameMetadata.objects.create(igdb_id=100, similar_games=[100, 101, 101, 99999])
        self.sign_in()
        with override_settings(GAMEHUB_PRESENTATION=False):
            response = self.client.get(f"/games/{game.pk}/")
        self.assertContains(response, 'class="game-similar-list"')
        self.assertContains(response, "Adventure &middot;")
        self.assertContains(response, "2020")
        self.assertContains(response, similar.title, count=2)  # Link title and visible title.
        self.assertContains(response, f'href="/games/{similar.pk}/"')
        self.assertContains(response, 'style.css?v=similar-game-rows')
        self.assertNotContains(response, 'Related Demo Teams')
        self.assertRedirects(self.client.get("/favicon.ico"), "/static/games/favicon.svg", fetch_redirect_response=False)

    def test_game_community_uses_public_identity_and_active_presentation_session(self):
        self.seed_catalog()
        selected = Game.objects.get(igdb_id=105)
        game_path = f"/games/{selected.pk}/"
        path = "/communities/game/105/"
        self.assertEqual(self.client.get("/presentation" + path).status_code, 404)
        self.sign_in()
        with override_settings(GAMEHUB_PRESENTATION=False):
            normal = self.client.get(game_path)
            self.assertNotContains(normal, "/presentation/communities/")
            self.assertContains(normal, f"/game-communities/{selected.pk}/")
            self.assertEqual(self.client.get(path).status_code, 404)
        self.assertContains(self.client.get(game_path), "/presentation" + path)
        self.assertRedirects(self.client.get("/presentation" + path), "/demo" + path, fetch_redirect_response=False)
        self.assertContains(self.client.get("/demo/communities/"), "<h1>Game Communities</h1>")
        self.assertContains(self.client.get("/demo/communities/?scope=all"), "Sofia Gaming")
        page = self.client.get("/demo" + path)
        self.assertContains(page, "Game 5")
        self.assertNotContains(page, "Join Community")
        self.assertContains(self.client.get("/sandbox" + path), "Join Community")
        self.assertRedirects(self.client.get("/presentation" + path), "/sandbox" + path, fetch_redirect_response=False)
        join = "/communities/c/game-igdb-105/actions/join/"
        self.assertEqual(self.post("/demo" + join).status_code, 405)
        self.assertEqual(self.client.post("/sandbox" + join).status_code, 403)
        self.assertEqual(self.post("/sandbox" + join).status_code, 302)
        self.assertContains(self.client.get("/sandbox" + path), "Leave Community")
        self.assertNotContains(self.client.get("/demo" + path), "Leave Community")
        self.assertContains(self.client.get("/demo/communities/game/999/"), "Community unavailable")
        self.assertFalse(Community.objects.exists())
        self.assertFalse(CommunityMembership.objects.exists())

    def test_single_login_read_only_views_separate_writes_and_logout(self):
        self.seed_catalog()
        IgdbGameMetadata.objects.filter(pk=100).update(similar_games=[100, 101, 101, 99999], total_rating=82)
        original_name = connection.settings_dict["NAME"]
        self.sign_in()
        self.assertContains(self.client.get("/friends/"), "/presentation/friends/")
        before = self.nav_href(self.client.get('/'), 'gh-sidebar-nav', '/teammates/')
        self.assertRedirects(self.client.get(before), '/demo/teammates/', fetch_redirect_response=False)
        profiles = self.client.get("/demo/friends/")
        self.assertContains(profiles, "Private preferences")
        self.assertContains(profiles, "Demo Data")
        link = re.search(rb'href="(/demo/compatibility/\d+/)"', profiles.content).group(1).decode()
        self.assertContains(self.client.get(link), "Common Games")
        data = self.client.get(link + "data/").json()
        self.assertGreater(data["common_games_count"], 0)
        self.assertTrue(all(row["title"].startswith("Game ") for row in data["common_games"]))
        self.assertTrue(data["common_games"][0]["cover_url"].startswith("https://images.igdb.com/"))
        self.assertContains(self.client.get(data["common_games"][0]["details_url"]), data["common_games"][0]["title"])
        self.assertEqual(self.client.get(link + "data/", HTTP_X_GAMEHUB_ACCOUNT="wrong").status_code, 404)
        self.assertEqual(self.client.get(link + "data/", HTTP_X_GAMEHUB_ACCOUNT="99999").status_code, 404)
        for url in ("communities/", "communities/c/sofia/discussions/", "communities/events/",
                    "teammates/my-games/", "teammates/my-listings/", "teammates/my-teams/"):
            self.assertContains(self.client.get("/demo/" + url), "Demo Data")
        teams = self.client.get("/demo/teammates/?q=First+Shift", HTTP_X_TEAMMATES_FRAGMENT="1")
        self.assertContains(teams, "First Shift")
        self.assertNotContains(teams, 'class="gh-site-header')
        compare = self.post("/demo/teammates/compare/", {
            "q": "First Shift", "fit-role": "flex", "fit-mode": "co_op",
            "fit-playstyle": "strategic", "fit-objective": "training",
        })
        self.assertTrue(compare.url.startswith("/demo/teammates/?"))
        self.assertNotIn("flex", compare.url)
        self.assertContains(self.client.get(compare.url), "Great fit")
        for role, mode, style, goal, label in (
            ("flex", "co_op", "creative", "training", "Good fit"),
            ("tank", "co_op", "creative", "training", "Some things in common"),
            ("tank", "custom", "creative", "exploration", "Different preferences"),
            ("", "", "", "", "Tell us a little more"),
        ):
            updated = self.post("/demo/teammates/compare/", {
                "q": "First Shift", "fit-role": role, "fit-mode": mode, "fit-playstyle": style,
                "fit-objective": goal, "compare": "1",
            })
            self.assertNotIn("fit-role", updated.url)
            self.assertContains(self.client.get(updated.url), label)
        social = "/communities/c/sofia/"
        leave = social + "actions/leave/"
        self.assertNotContains(self.client.get("/demo" + social), "Leave Community")
        self.assertContains(self.client.get("/demo" + social), "data-community-recommendations")
        self.assertEqual(self.post("/demo" + social + "actions/post/").status_code, 405)
        self.assertEqual(self.post("/demo" + leave).status_code, 405)
        self.assertEqual(self.client.get("/demo/teammates/create/").status_code, 404)
        Game.objects.create(title="Catalog & Racing", genre="Racing", igdb_id=805, release_year=2019)
        IgdbGameMetadata.objects.create(igdb_id=805, cover_image_id="image01", game_modes=[1, 2])
        editor = self.client.get("/sandbox/teammates/create/")
        self.assertContains(editor, "Team Preview")
        self.assertNotContains(editor, 'target="_blank"')
        preview = self.client.get("/sandbox/teammates/games/1/", HTTP_X_TEAMMATES_FRAGMENT="1")
        for value in ('data-game-preview="1"', "Game 0", "Co-operative", "82.0/100", "image0.jpg"):
            self.assertContains(preview, value)
        for value in ("addToLibraryForm", "Similar Games", "Your Practice Teams", 'class="gh-site-header'):
            self.assertNotContains(preview, value)
        full_page = self.client.get("/sandbox/games/1/")
        self.assertContains(full_page, 'class="community-card" href="/sandbox/games/2/"', count=1)
        self.assertNotContains(full_page, 'data-practice-teams')
        self.assertNotContains(self.client.get("/sandbox/games/2/"), "Similar Games")
        self.assertContains(editor, "Catalog &amp; Racing")
        self.assertEqual(self.client.get("/sandbox/teammates/games/?q=Racing").json()["games"], [81])
        self.check_practice_team()
        catalog = self.client.get("/sandbox/teammates/?q=Catalog")
        self.assertContains(catalog, "https://images.igdb.com/igdb/image/upload/t_cover_big/image01.jpg")
        self.assertNotContains(self.client.get("/sandbox/communities/events/"), "Moon Circuit")
        self.assertNotContains(self.client.get("/demo/teammates/"), "Catalog &amp; Racing")
        self.assertContains(self.client.get("/sandbox" + social), "Leave Community")
        self.assertEqual(self.client.post("/sandbox" + leave).status_code, 403)
        self.assertEqual(self.post("/sandbox" + leave).status_code, 302)
        self.assertContains(self.client.get("/sandbox" + social), "Join Community")
        self.assertContains(self.client.get("/demo" + social), "Joined")
        self.assertEqual(connection.settings_dict["NAME"], original_name)
        self.assertEqual(User.objects.count(), 1)
        self.assertEqual(Game.objects.count(), 81)
        for model in (Community, CommunityMembership, TeamListing):
            self.assertFalse(model.objects.exists())
        self.assertEqual(len(_workers), 2)
        self.assertEqual(self.post("/logout/").status_code, 302)
        self.assertFalse(_workers)
        self.assertEqual(self.client.get(before).status_code, 404)
        self.sign_in()
        self.assertRedirects(self.client.get(before), "/demo/teammates/", fetch_redirect_response=False)
        self.post("/logout/")
        self.assertEqual(self.client.get(link).status_code, 404)
        self.assertEqual(self.client.get("/sandbox" + social).status_code, 404)

    def check_practice_team(self):
        create = "/sandbox/teammates/create/"
        self.assertContains(self.client.get("/sandbox/teammates/my-teams/"), "No practice teams yet")
        self.assertNotContains(self.client.get("/demo/teammates/my-teams/"), "Create a private team")
        fields = {
            "submission_id": str(uuid4()), "game_id": 1, "objective": "training",
            "title": "Private practice squad", "description": "Work together on one challenge at a time.",
            "owner_role": "general_player", "mode": "co_op", "playstyle": "strategic",
            "positions-TOTAL_FORMS": 1, "positions-INITIAL_FORMS": 0,
            "positions-0-role": "flex", "positions-0-count": 2,
        }
        self.assertEqual(self.client.post(create, fields).status_code, 403)
        created = self.post(create, fields)
        self.assertEqual(created.status_code, 302)
        self.assertEqual(self.post(create, fields).url, created.url)
        detail = self.client.get(created.url)
        self.assertContains(detail, "Private practice team")
        self.assertNotContains(detail, "Under review")
        for path in ("teammates/my-teams/", "teammates/my-listings/", "games/1/"):
            page = self.client.get("/sandbox/" + path)
            for value in (fields["title"], "Private practice team", "General Player", "Flex × 2",
                          "Team size · 3", "1 of 3 filled", "View Team", created.url + "edit/"):
                self.assertContains(page, value)
        another = self.post(create, {**fields, "submission_id": str(uuid4()), "title": "Another private team"})
        self.assertEqual(another.status_code, 302)
        # Follow actual navigation links from the private exercise through the normal site.
        self.assert_active_navigation(detail, fields["title"], "Another private team")
        for path in ("teammates/my-teams/", "games/1/"):
            page = self.client.get("/sandbox/" + path)
            self.assertContains(page, 'class="teammates-status teammates-practice-label"', count=2)
            self.assertContains(page, "Another private team")
        for path in ("/sandbox/games/2/", "/demo/games/1/", "/sandbox/teammates/my-listings/?status=review",
                     "/sandbox/teammates/?q=Private+practice", "/sandbox/teammates/related/game/1/"):
            self.assertNotContains(self.client.get(path), fields["title"], msg_prefix=path)
        for action, state in (("close", "Closed"), ("archive", "Archived")):
            path = created.url + "manage/" + action + "/"
            form = self.client.get(path)
            revision = re.search(rb'name="revision" value="([^"]+)"', form.content).group(1).decode()
            self.assertEqual(self.post(path, {"revision": revision}).status_code, 302)
            game = self.client.get("/sandbox/games/1/")
            self.assertContains(game, fields["title"])
            self.assertContains(game, state)
            self.assertNotContains(game, "addToLibraryForm")
            self.assertContains(game, another.url + "edit/")
            if action == "archive":
                self.assertNotContains(game, created.url + "edit/")
                self.assertEqual(self.client.get(created.url + "edit/").status_code, 404)
            else:
                self.assertContains(game, created.url + "edit/")

    def nav_href(self, response, nav_class, href_suffix):
        nav = re.search(rb'<nav[^>]* class="' + re.escape(nav_class.encode()) + rb'[^"]*".*?</nav>',
                        response.content, re.S)
        self.assertIsNotNone(nav, nav_class)
        href = re.search(rb'href="([^"]*' + re.escape(href_suffix.encode()) + rb')"', nav[0])
        self.assertIsNotNone(href, href_suffix)
        return href[1].decode()

    def assert_active_navigation(self, detail, *team_titles):
        for suffix in ('/', '/library/'):
            normal_page = self.client.get(self.nav_href(detail, 'gh-sidebar-nav', suffix))
            resume = self.nav_href(normal_page, 'gh-sidebar-nav', '/teammates/')
            redirect = self.client.get(resume)
            self.assertIn("no-store", redirect["Cache-Control"])
            self.assertRedirects(redirect, '/sandbox/teammates/', fetch_redirect_response=False)
            teams = self.client.get(redirect.url)
            my_teams = self.nav_href(teams, 'teammates-tabs', '/my-teams/')
            for team_title in team_titles:
                self.assertContains(self.client.get(my_teams), team_title)
        home = self.client.get('/')
        compatibility = self.nav_href(home, 'gh-shortcuts', '/friends/')
        self.assertRedirects(self.client.get(compatibility), '/sandbox/friends/', fetch_redirect_response=False)

        # Accessing a fragment from the other worker cannot switch the navigation context.
        self.client.get('/demo/teammates/', HTTP_X_TEAMMATES_FRAGMENT='1')
        self.assertRedirects(self.client.get(resume), '/sandbox/teammates/', fetch_redirect_response=False)
        self.assertContains(self.client.get(my_teams), team_titles[0])
        read_only = self.nav_href(self.client.get(my_teams), 'demo-notice presentation-bar', '/demo/teammates/')
        self.assertEqual(self.client.get(read_only).status_code, 200)
        self.assertRedirects(self.client.get(resume), read_only, fetch_redirect_response=False)
        self.assertNotContains(self.client.get('/demo/teammates/my-teams/'), team_titles[0])
        self.assertContains(self.client.get(my_teams), team_titles[0])
