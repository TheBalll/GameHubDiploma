from secrets import token_urlsafe

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse


@override_settings(DEBUG=True, GAMEHUB_PRESENTATION=False)
class AccountSettingsTests(TestCase):
    def setUp(self):
        self.password = token_urlsafe(24)
        self.user = User.objects.create_user(username="river", password=self.password)
        self.client = Client(HTTP_HOST="localhost")
        self.client.force_login(self.user)
        self.url = reverse("account_settings")

    def test_profile_and_account_navigation(self):
        self.assertNotContains(self.client.get(reverse("edit_profile")), "settings-tabs")
        page = self.client.get(self.url)
        self.assertContains(page, reverse("privacy_settings"))
        self.assertContains(page, reverse("steam_settings"))
        self.assertIn("no-store", page.headers["Cache-Control"])

    def test_email_requires_password(self):
        data = {"action": "email", "email": "river@example.com", "password": "wrong"}
        self.assertContains(self.client.post(self.url, data), "Check your current password")
        self.user.refresh_from_db()
        self.assertFalse(self.user.email)
        data["password"] = self.password
        self.assertRedirects(self.client.post(self.url, data), self.url)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, data["email"])

    def test_change_password_preserves_session(self):
        new = token_urlsafe(24)
        data = {"action": "password", "old_password": self.password,
                "new_password1": new, "new_password2": "different"}
        self.assertEqual(self.client.post(self.url, data).status_code, 200)
        data["new_password2"] = new
        self.assertRedirects(self.client.post(self.url, data), self.url)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(new))

    def test_access(self):
        browser = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
        self.assertEqual(browser.get(self.url).status_code, 302)
        browser.force_login(self.user)
        self.assertEqual(browser.post(self.url, {}).status_code, 403)
        with override_settings(GAMEHUB_PRESENTATION=True):
            self.assertEqual(browser.get(self.url).status_code, 404)
