from getpass import GetPassWarning, getpass
from time import monotonic
from warnings import catch_warnings, simplefilter

from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.core.handlers.wsgi import WSGIHandler
from django.core.management import BaseCommand, CommandError
from django.core.servers.basehttp import ThreadedWSGIServer, WSGIRequestHandler

from games.services.complete_demo import complete_demo


class DemoServer(ThreadedWSGIServer):
    # Wait for worker connections to close before deleting the temporary database.
    daemon_threads = False

    def get_request(self):
        client, address = super().get_request()
        client.settimeout(5)
        return client, address


def password_for(label):
    with catch_warnings():
        simplefilter("error", GetPassWarning)
        try:
            password = getpass(f"Temporary password for {label} (12+ characters): ")
        except (GetPassWarning, EOFError) as error:
            raise CommandError("Start this command in an interactive terminal with hidden input.") from error
    if len(password.strip()) < 12:
        raise CommandError("Use at least 12 characters for each temporary password.")
    return password


class Command(BaseCommand):
    help = "Start the offline GameHub presentation on a temporary local database."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("--port", type=int, default=8000)

    def handle(self, *args, **options):
        port = options["port"]
        if not 1024 <= port <= 65535:
            raise CommandError("Choose a local port between 1024 and 65535.")
        try:
            server = DemoServer(("127.0.0.1", port), WSGIRequestHandler, allow_reuse_address=False)
        except OSError as error:
            alternative = 8001 if port != 8001 else 8002
            raise CommandError(
                f"Port {port} is unavailable. Try python manage.py run_gamehub_demo --port {alternative}"
            ) from error

        try:
            password = password_for("demo players")
            staff_password = password_for("Demo Moderator")
            admin_password = password_for("Demo Admin")
            if len({password, staff_password, admin_password}) != 3:
                raise CommandError("Choose separate passwords for players, moderator and administrator.")
            start = monotonic()
            with complete_demo(port, password, staff_password, admin_password, progress=self.stdout.write) as demo:
                with server:
                    server.set_app(StaticFilesHandler(WSGIHandler()))
                    self.stdout.write(f"Ready in {monotonic() - start:.1f}s. Offline demo with fictional data only.")
                    self.stdout.write(f"Open http://127.0.0.1:{port}/login/ and start with Demo Player 01.")
                    for account in demo.accounts.values():
                        if account.label in {"Demo Player 01", "Demo Observer", "Demo Organizer",
                                             "Demo Moderator", "Demo Admin"}:
                            group = account.label if account.label in {"Demo Moderator", "Demo Admin"} else "players"
                            self.stdout.write(f"{account.label} ({group}) - {account.username}")
                    self.stdout.write("Use the temporary password for the indicated group. Stop with Ctrl+C.")
                    self.stdout.flush()
                    server.serve_forever()
        except KeyboardInterrupt:
            self.stdout.write("GameHub demo stopped.")
        finally:
            server.server_close()
