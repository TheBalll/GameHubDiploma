"""Run protected Teammates discovery and editor checks in an isolated Chrome session."""

import argparse
import logging
import os
from pathlib import Path
from secrets import token_urlsafe
import sys
from threading import Thread

from run_community_acceptance import ROOT, run_browser


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", required=True)
    parser.add_argument("--node", required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

    import django
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.handlers.wsgi import WSGIHandler
    from django.core.servers.basehttp import ThreadedWSGIServer, WSGIRequestHandler

    django.setup()
    from games.services.community_demo import provision_demo
    from games.services.teammate_demo_data import seed_team_discovery
    from games.teammate_models import ListingState, TeamListing

    logging.getLogger("django.server").setLevel(logging.CRITICAL)
    logging.getLogger("django.request").setLevel(logging.CRITICAL)
    password = token_urlsafe(24)
    with ThreadedWSGIServer(("127.0.0.1", 0), WSGIRequestHandler) as server:
        with provision_demo(server.server_port, password, teammates=True) as demo:
            seed_team_discovery(demo)
            server.set_app(StaticFilesHandler(WSGIHandler()))
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                accounts = {entry.label: entry.username for entry in demo.accounts.values()}
                run_browser(args.chrome, args.node, server.server_port, password, accounts,
                            driver_script=Path(__file__).with_name("teammate_discovery.js"))
            finally:
                server.shutdown()
                thread.join(timeout=10)
                if thread.is_alive():
                    raise RuntimeError("The temporary Django server is still running.")
            revised = TeamListing.objects.get(title="Chrome Team Editor Check Revised")
            assert revised.lifecycle == ListingState.ARCHIVED
            assert list(revised.positions.order_by("number").values_list("role", flat=True)) == ["support", "support", "builder"]
            print("PASS H.4 persisted listing state and positions", flush=True)
    if demo.database.parent.exists():
        raise RuntimeError("The temporary Django database directory was not removed.")
    print("PASS H.3 temporary database and artwork cleanup", flush=True)


if __name__ == "__main__":
    main()
