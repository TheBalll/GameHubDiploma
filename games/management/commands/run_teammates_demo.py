from games.services.teammate_demo_data import seed_team_discovery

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
