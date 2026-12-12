from games.models import Game
from games.services.teammate_demo_data import seed_team_discovery
from games.services.teammate_discovery import visible_listings
from games.teammate_models import TeamListing

from .run_community_demo import Command as CommunityDemoCommand


class Command(CommunityDemoCommand):
    help = "Run a fresh loopback-only demo of Looking for Teammates."
    default_port = 8766
    destination = "/teammates/"
    teammates = True

    def prepare(self, demo):
        self.stdout.write("Seeding demo teams and library entries...")
        self.stdout.flush()
        seed_team_discovery(demo)
        self.stdout.write(
            f"Ready with {len(demo.accounts)} synthetic accounts, {Game.objects.count()} games and "
            f"{TeamListing.objects.count()} listings ({visible_listings(demo).count()} in Discover Teams)."
        )
        self.stdout.write("Start with Demo Player 01. See docs/teammates-demo.md for examples.")
