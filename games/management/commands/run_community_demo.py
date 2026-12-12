from getpass import getpass

from django.core.management import BaseCommand, CommandError, call_command

from games.services.community_demo import provision_demo


class Command(BaseCommand):
    help = "Run a fresh loopback-only demo of City Gaming Communities."
    requires_system_checks = []
    default_port = 8765
    destination = "/communities/"
    teammates = False

    def add_arguments(self, parser):
        parser.add_argument("--port", type=int, default=self.default_port)

    def prepare(self, demo):
        pass

    def handle(self, *args, **options):
        port = options["port"]
        if not 1024 <= port <= 65535:
            raise CommandError("Choose a local port between 1024 and 65535.")
        password = getpass("Temporary password for synthetic demo accounts: ")
        if len(password) < 12:
            raise CommandError("Use at least 12 characters for the temporary password.")
        def progress(message):
            self.stdout.write(message)
            self.stdout.flush()

        with provision_demo(port, password, progress=progress, teammates=self.teammates) as demo:
            self.prepare(demo)
            self.stdout.write(f"Demo login: http://127.0.0.1:{port}/login/?next={self.destination}")
            for account in demo.accounts.values():
                if account.label in {"Demo Player 01", "Demo Observer", "Demo Organizer", "Demo Moderator"}:
                    self.stdout.write(f"{account.label} - {account.username}")
            call_command("runserver", f"127.0.0.1:{port}", use_reloader=False)
