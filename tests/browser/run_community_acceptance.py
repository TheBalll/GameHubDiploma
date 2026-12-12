"""Run Community acceptance against a temporary Django server and real Chrome."""

import argparse
import json
import logging
import os
from pathlib import Path
from secrets import token_urlsafe
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread, Timer
from time import monotonic, sleep
from urllib.request import build_opener, ProxyHandler

from chrome_connection import ChromeConnection


ROOT = Path(__file__).resolve().parents[2]


def wait_for_port(profile, chrome):
    port_file = profile / "DevToolsActivePort"
    deadline = monotonic() + 15
    while monotonic() < deadline:
        if chrome.poll() is not None:
            raise RuntimeError(f"Chrome exited before DevTools was ready ({chrome.returncode}).")
        if port_file.exists():
            return int(port_file.read_text(encoding="utf-8").splitlines()[0])
        sleep(0.1)
    raise RuntimeError("Chrome DevTools did not become ready.")


def run_driver(node_path, address, chrome_target, password, accounts, driver_script):
    with ChromeConnection(chrome_target) as chrome, subprocess.Popen([
        node_path, "--preserve-symlinks", "--preserve-symlinks-main",
        str(driver_script),
    ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as driver:
        def send(message):
            driver.stdin.write((message + "\n").encode("utf-8"))

        send(json.dumps({"origin": address, "password": password, "accounts": accounts}))

        def receive_events():
            try:
                for message in chrome.messages():
                    send(message)
            except (OSError, ValueError):
                return

        relay = Thread(target=receive_events, daemon=True)
        relay.start()
        timeout = Timer(160, driver.kill)
        timeout.start()
        try:
            for line in driver.stdout:
                command = json.loads(line)
                if "progress" in command:
                    print(command["progress"], flush=True)
                else:
                    try:
                        chrome.send(line.decode("utf-8").strip())
                    except (BrokenPipeError, ConnectionResetError):
                        if command["method"] != "Browser.close":
                            raise
            if code := driver.wait():
                raise RuntimeError(f"Chrome acceptance driver exited with status {code}.")
        finally:
            timeout.cancel()


def run_browser(chrome_path, node_path, port, password, accounts, *, driver_script=Path(__file__).with_name("community_acceptance.js")):
    with TemporaryDirectory(prefix="gamehub-chrome-") as directory:
        profile = Path(directory)
        with subprocess.Popen([
            chrome_path, "--headless=new", "--remote-debugging-port=0", "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={profile}", "--disable-background-networking", "--no-first-run",
            "--no-default-browser-check", "--disable-extensions", "--disable-breakpad",
            "--disable-crashpad-for-testing",
            "--window-size=1440,1000", "about:blank",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as chrome:
            try:
                devtools = wait_for_port(profile, chrome)
                opener = build_opener(ProxyHandler({}))
                with opener.open(f"http://127.0.0.1:{devtools}/json/list", timeout=5) as response:
                    targets = json.load(response)
                target = next(item for item in targets if item["type"] == "page")
                run_driver(node_path, f"http://127.0.0.1:{port}", target["webSocketDebuggerUrl"], password, accounts, driver_script)
            finally:
                try:
                    chrome.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    chrome.terminate()
                    chrome.wait(timeout=10)
        for _ in range(10):
            try:
                profile.rename(profile)
                break
            except PermissionError:
                sleep(0.25)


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
    from django.contrib.auth.models import User
    from django.db import connection
    from games.community_models import Community, CommunityComment, CommunityEvent, CommunityPost, CommunityPostLike
    from games.models import Game, IgdbFeatureName, LibraryEntry
    from games.services.community_demo import provision_demo

    logging.getLogger("django.server").setLevel(logging.CRITICAL)
    logging.getLogger("django.request").setLevel(logging.CRITICAL)
    password = token_urlsafe(24)
    with ThreadedWSGIServer(("127.0.0.1", 0), WSGIRequestHandler) as server:
        port = server.server_port
        started = monotonic()
        with provision_demo(port, password, progress=lambda message: print(message, flush=True)) as demo:
            print(f"PASS G.12 Demo startup in {monotonic() - started:.2f} seconds.", flush=True)
            assert (User.objects.count(), Community.objects.count(), Game.objects.count(), IgdbFeatureName.objects.count()) == (60, 8, 42, 12)
            assert (CommunityPost.objects.count(), CommunityComment.objects.count(), CommunityPostLike.objects.count(),
                    CommunityEvent.objects.count()) == (36, 96, 128, 8)
            assert len(list(demo.assets.glob("*.png"))) == 50
            server.set_app(StaticFilesHandler(WSGIHandler()))
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                accounts = {entry.label: entry.username for entry in demo.accounts.values()}
                run_browser(args.chrome, args.node, port, password, accounts)
            finally:
                server.shutdown()
                thread.join(timeout=10)
                if thread.is_alive():
                    raise RuntimeError("The temporary Django server is still running.")
            post = CommunityPost.objects.select_related("game").get(title="Chrome demo discussion edited")
            assert post.game.title == "Moon Circuit" and post.moderation_status == "approved"
            player = User.objects.get(username=accounts["Demo Player 01"])
            assert set(LibraryEntry.objects.filter(user=player).values_list("game__title", "status")) == {
                ("Star Foundry", "plan_to_play"), ("Astral Switchyard", "plan_to_play"),
            }
            assert not list(connection.cursor().execute("PRAGMA foreign_key_check"))
            print("PASS G.12 Browser actions persisted canonical discussions and library records", flush=True)

    if demo.database.parent.exists():
        raise RuntimeError("The temporary demo directory was not removed.")
    print("PASS 24 Temporary Database Cleanup")


if __name__ == "__main__":
    main()
