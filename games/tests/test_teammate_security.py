from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from games.teammate_models import TeamReport

from .test_teammate_moderation import LOCAL, ModerationFixture


class TeamSecurityTests(ModerationFixture, TestCase):
    answers = {"fit-role": "support", "fit-mode": "co_op"}

    def test_comparison_links_are_private_to_one_session(self):
        self.approve()
        post = {**self.answers, "q": "Practice", "next": "/admin/", "csrfmiddlewaretoken": "ignored"}
        response = self.client.post(reverse("teammates:compare"), post, **LOCAL)
        self.assertEqual(response.status_code, 302)
        query = parse_qs(urlsplit(response.url).query)
        self.assertEqual(set(query), {"q", "fit"})
        self.assertEqual(query["q"], ["Practice"])
        page = self.client.get(response.url, **LOCAL)
        self.assertContains(page, "Great fit")
        self.assertNotContains(page, "fit-role=support")
        self.assertEqual(page["Referrer-Policy"], "strict-origin")
        self.assertIn("no-store", page["Cache-Control"])
        detail = self.details + "?fit=" + query["fit"][0]
        self.assertContains(self.client.get(detail, **LOCAL), "Great fit")
        for user in (self.player, self.staff):
            client = Client()
            client.force_login(user)
            for url in (response.url, detail):
                result = client.get(url, **LOCAL)
                self.assertContains(result, "This comparison has expired")
                self.assertNotContains(result, "Great fit")
        with patch("games.services.teammate_preferences.cache.get", return_value=None):
            self.assertContains(self.client.get(response.url, **LOCAL), "This comparison has expired")
        self.assertContains(self.client.get(self.details, {"fit": "invalid"}, **LOCAL), "This comparison has expired")

    def test_comparison_validation_visibility_and_post_only(self):
        url = reverse("teammates:compare_team", args=[self.team.pk])
        self.assertEqual(self.client.post(url, self.answers, **LOCAL).status_code, 404)
        self.approve()
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.player)
        for endpoint in (url, reverse("teammates:compare"), reverse("teammates:compare_mine")):
            self.assertEqual(csrf.post(endpoint, self.answers, **LOCAL).status_code, 403)
            self.assertEqual(self.client.get(endpoint, **LOCAL).status_code, 405)
            self.assertEqual(self.client.post(endpoint, {"fit-role": "bad"}, **LOCAL).status_code, 400)
            response = self.client.post(endpoint, self.answers, **LOCAL)
            self.assertIn("?fit=", response.url)
            self.assertNotIn("fit-role", response.url)
        self.assertEqual(self.client.post(url, {}, **LOCAL).url, self.details + "#team-fit")

    def test_direct_and_fragment_access_stays_closed(self):
        self.approve()
        ajax = {**LOCAL, "HTTP_ACCEPT": "application/json", "HTTP_X_TEAMMATES_FRAGMENT": "1"}
        self.assertEqual(self.client.get(self.details, HTTP_X_FORWARDED_FOR="127.0.0.1", **ajax).status_code, 404)
        self.assertEqual(self.client.get(reverse("teammates:detail", args=[2**80]), **ajax).status_code, 404)
        guest = Client()
        outsider = User.objects.create_superuser(username="outside-demo")
        self.client.force_login(outsider)
        for client in (guest, self.client):
            for url in (reverse("teammates:discover"), self.details, reverse("admin:games_teamreport_changelist")):
                response = client.get(url, **ajax)
                self.assertEqual(response.status_code, 404)
                self.assertEqual(set(response.json()), {"error"})
                self.assertIn("no-store", response["Cache-Control"])
                self.assertNotContains(response, self.team.title, status_code=404)
            for url in (reverse("teammates:compare"), self.report_url):
                self.assertEqual(client.post(url, self.answers, **ajax).status_code, 404)
        self.assertFalse(TeamReport.objects.exists())
