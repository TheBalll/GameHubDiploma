from django.core.exceptions import PermissionDenied
from django.db import OperationalError
from django.test import Client, SimpleTestCase, override_settings
from django.urls import path, reverse

from config.urls import handler403, handler404, handler500, urlpatterns as main_patterns


def forbidden_fixture(request):
    raise PermissionDenied("private test reason")


def database_failure_fixture(request):
    raise OperationalError("private test reason")


urlpatterns = [
    path("error-fixture/forbidden/", forbidden_fixture),
    path("error-fixture/unexpected/", database_failure_fixture),
    *main_patterns,
]


@override_settings(DEBUG=False, ROOT_URLCONF=__name__)
class ErrorPageTests(SimpleTestCase):
    def test_browser_pages_keep_error_status_and_recovery_links(self):
        client = Client(raise_request_exception=False)
        for url, status, title in (
            ("/error-fixture/forbidden/", 403, "Access denied"),
            ("/error-fixture/missing/", 404, "Page not found"),
            ("/error-fixture/unexpected/", 500, "Something went wrong"),
        ):
            with self.subTest(status=status):
                response = client.get(url)
                self.assertContains(response, f"<h1>{title}</h1>", status_code=status)
                self.assertContains(response, f'href="{reverse("home")}"', status_code=status)
                self.assertNotContains(response, "private test reason", status_code=status)
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                if status == 404:
                    self.assertContains(response, f'href="{reverse("games_list")}"', status_code=status)

    def test_json_clients_receive_safe_error_responses(self):
        client = Client(raise_request_exception=False)
        for url, status in (
            ("/error-fixture/forbidden/", 403),
            ("/error-fixture/missing/", 404),
            ("/error-fixture/unexpected/", 500),
        ):
            with self.subTest(status=status):
                response = client.get(url, headers={"Accept": "application/json"})
                self.assertEqual(response.status_code, status)
                self.assertTrue(response.json()["error"])
                self.assertNotContains(response, "private test reason", status_code=status)

    def test_csrf_failure_keeps_403_for_html_and_ajax(self):
        client = Client(enforce_csrf_checks=True)
        url = reverse("logout")
        response = client.post(url)
        self.assertContains(response, "<h1>Access denied</h1>", status_code=403)
        response = client.post(url, headers={"X-Requested-With": "XMLHttpRequest"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"error": "You don't have permission to access this page."})
