"""Fictional personal collections layered onto the existing community and team fixtures."""

from datetime import timedelta
from secrets import token_hex

from django.conf import settings
from django.contrib.auth.models import Permission, User
from django.db import transaction
from django.utils import timezone

from games.models import (
    FriendRequest, Game, IgdbFeatureName, IgdbGameMetadata, LibraryEntry, Review,
    SteamAccount, SteamProduct, UserProfile,
)
from .community_access import DemoAccount, approved_account, verified_demo_database
from .steam_sync import _save_owned_games
from .teammate_demo_data import LIBRARIES


MAIN = "Demo Player 01"
ORGANIZER = "Demo Organizer"
OBSERVER = "Demo Observer"
MODERATOR = "Demo Moderator"
ADMIN = "Demo Admin"
SHARING = (MAIN, ORGANIZER, "Demo Player 02", "Demo Player 03")
PROFILES = {
    MAIN: "Strategy, exploration and co-op campaigns. I like building a plan with the team.",
    ORGANIZER: "I host short co-op runs and compare strategies between sessions.",
    "Demo Player 02": "I enjoy mapping new worlds and managing a growing settlement.",
    "Demo Player 03": "I prefer short races, rhythm challenges and competitive matches.",
    OBSERVER: "Trying out new games. My gaming preferences are private.",
    MODERATOR: "Reviews fictional discussions and team listings.",
    ADMIN: "Technical overview of the temporary GameHub catalog.",
}
EXTRA_SHELF = (
    "Signal Harbor", "Cloud Orchard", "Astral Switchyard", "Marble Frontier", "Ember Observatory",
    "Tempest Cartographers", "Gale Dispatch", "Glyph Garden", "Driftwood Colony", "Clockwork Atlas",
)
REVIEWS = (
    ("Star Foundry", 10, "Power management makes every station layout feel different."),
    ("Amber Quest", 9, "Deciphering the cartographer's notes was the best part of the valley."),
    ("Signal Harbor", 9, "Coordinating the lighthouse crews is rewarding with a partner."),
    ("Orbital Freight", 8, "The final approach takes patience but the controls feel precise."),
    ("Moon Circuit", 6, "Great first lap, though I wanted more route choices."),
    ("Prism Rivals", 3, "The timing challenges were too fast for my playstyle."),
    ("Tempest Cartographers", 10, "I loved making my own tools to explore the islands."),
    ("Astral Switchyard", 9, "There is always a better way to route the next train."),
)
THEMES = {
    "Exploration": ("Adventure", "RPG", "Survival"),
    "Management": ("Strategy", "Simulation", "Sandbox"),
    "Competition": ("Racing", "Sports", "Fighting", "MOBA"),
    "Discovery": ("Puzzle", "Platformer", "Stealth"),
}
STEAM_MAIN = "demo-player"
STEAM_ORGANIZER = "demo-organizer"
STEAM_UNAVAILABLE = "demo-private"


def staff_accounts(demo, users, moderator_password, admin_password):
    moderator = users[MODERATOR]
    moderator.is_superuser = False
    moderator.set_password(moderator_password)
    moderator.save(update_fields=["is_superuser", "password"])
    admin = User.objects.create_user(f"demo-admin-{token_hex(8)}", password=admin_password, is_staff=True)
    demo.accounts[admin.pk] = DemoAccount(admin.username, ADMIN)
    users[ADMIN] = admin
    permissions = Permission.objects.filter(content_type__app_label="games")
    moderation = permissions.filter(content_type__model__in=[
        "teamlisting", "teamreport", "communitypost", "communitycomment", "communityreport",
        "communityevent", "compatibilityreport",
    ], codename__startswith="change_")
    moderator.user_permissions.add(*moderation)
    # Technical staff can inspect the rest of the catalog, without user or permission editing.
    admin.user_permissions.add(*moderation, *permissions.filter(codename__startswith="view_"),
                               *permissions.filter(codename__in=["change_community", "publish_community_statistics"]))


def seed_people(users, games, now):
    mode = UserProfile.CompatibilitySharingMode
    UserProfile.objects.bulk_create(
        UserProfile(user=user, profile_name=label, bio=PROFILES.get(label, ""),
                    compatibility_sharing_mode=mode.FRIENDS if label in SHARING else mode.PRIVATE)
        for label, user in users.items()
    )
    player = users[MAIN]
    for label in (*SHARING[1:], OBSERVER):
        FriendRequest.objects.create(sender=player, receiver=users[label], status=FriendRequest.Status.ACCEPTED)
    FriendRequest.objects.create(sender=users["Demo Player 04"], receiver=player)
    FriendRequest.objects.create(sender=player, receiver=users["Demo Player 05"])

    if not games:
        return
    collection = (*LIBRARIES[MAIN], *EXTRA_SHELF)
    shelves = {
        MAIN: collection,
        ORGANIZER: tuple(dict.fromkeys((*LIBRARIES[ORGANIZER], *collection[:7], *EXTRA_SHELF[:6]))),
        "Demo Player 02": (*collection[:8], *EXTRA_SHELF[:8], "Moss and Meteor", "Lunar Pact"),
        "Demo Player 03": ("Moon Circuit", "Prism Rivals", "Gale Dispatch", "Paper Champions", "Meadow Switch",
                           "Comet Relay", "Beacon Drift", "Lantern League", "Skyline Strikers", "Satellite Bop"),
    }
    for label, titles in shelves.items():
        statuses = ("completed", "playing", "completed", "playing", "plan_to_play", "playing")
        for i, title in enumerate(titles):
            status = "dropped" if title == "Prism Rivals" and label != "Demo Player 03" else statuses[i % len(statuses)]
            entry, _ = LibraryEntry.objects.update_or_create(
                user=users[label], game=games[title], defaults={"status": status},
            )
            LibraryEntry.objects.filter(pk=entry.pk).update(added_at=now - timedelta(days=2 * (len(titles) - i)))

    reviewed = set()
    for index, (title, score, comment) in enumerate(REVIEWS):
        if games[title].pk in reviewed:
            continue
        reviewed.add(games[title].pk)
        if getattr(settings, "PRESENTATION_CHILD", False):
            comment = "A memorable game from my sample collection."
        review = Review.objects.create(user=player, game=games[title], rating=score, comment=comment)
        Review.objects.filter(pk=review.pk).update(created_at=now - timedelta(hours=5 + 13 * index))
    comments = (
        "A good choice for short sessions with a team.", "The second half made me rethink my opening plan.",
        "I liked the pacing and the way each round builds on the last.", "A fun challenge to replay with friends.",
        "The first few challenges took some practice.", "I would have liked more ways to play.",
    )
    for i, label in enumerate(SHARING[1:]):
        titles = shelves[label]
        reviewed = set()
        for j, title in enumerate(titles[:10]):
            if games[title].pk in reviewed:
                continue
            reviewed.add(games[title].pk)
            score = (9, 8, 10, 7, 8, 9)[(i + j) % 6]
            if title == "Prism Rivals":
                score = 10 if i == 2 else 4
            Review.objects.create(user=users[label], game=games[title], rating=score, comment=comments[(i + j) % 6])


def seed_steam(users, games, now):
    # All products are local catalog games. Keep some outside the primary saved collection.
    titles = (*LIBRARIES[MAIN][:7], *EXTRA_SHELF[:5], "Runes of Glass", "Lunar Pact", "Moss and Meteor",
              "Copper Sentinel", "Meadow Switch", "Echo Locks", "Prism Boulevard", "Beacon Drift", "Spindle Jump",
              "Helix Run", "Lantern Underpass", "Festival Frequencies", "Paper Champions", "Copper Gardens")
    products = [games[title] for title in titles]
    for game in products:
        game.steam_id = 4_000_000_000 + game.igdb_id
    Game.objects.bulk_update(products, ["steam_id"])
    SteamProduct.objects.bulk_create(
        SteamProduct(steam_app_id=game.steam_id, product_type="game", source=SteamProduct.Source.CATALOG,
                     source_type="game", type_checked_at=now) for game in products
    )
    responses = {}
    for label, identity, selection in (
        (MAIN, STEAM_MAIN, products), (ORGANIZER, STEAM_ORGANIZER, products[:8]),
        ("Demo Player 03", "demo-racing", products[14:]), (OBSERVER, STEAM_UNAVAILABLE, []),
    ):
        account = SteamAccount.objects.create(user=users[label], steam_id=identity, auto_sync_enabled=label == MAIN)
        SteamAccount.objects.filter(pk=account.pk).update(connected_at=now - timedelta(days=45))
        if not selection:
            continue
        data = []
        for index, game in enumerate(selection):
            minutes = (3890, 1870, 640, 1420, 960)[index] if index < 5 else (index * 127) % 820
            item = {"appid": game.steam_id, "name": game.title}
            if index != len(selection) - 1:
                item["playtime_forever"] = 0 if index == len(selection) - 2 else minutes
                if item["playtime_forever"]:
                    item["rtime_last_played"] = int((now - timedelta(days=index + 2)).timestamp())
            data.append(item)
        _save_owned_games(account.pk, data, now)
        SteamAccount.objects.filter(pk=account.pk).update(
            last_synced_at=now - timedelta(days=1), last_sync_result=SteamAccount.SyncResult.SUCCESS,
        )
        data[0] = dict(data[0], playtime_forever=data[0]["playtime_forever"] + 45,
                       rtime_last_played=int(now.timestamp()))
        responses[identity] = data
    return responses


def seed_complete_data(demo, moderator_password, admin_password):
    if not (settings.DEBUG and getattr(settings, "COMMUNITY_DEMO", None) is demo and demo.complete
            and demo.teammates_enabled and verified_demo_database(demo)):
        raise ValueError("A verified temporary GameHub demo is required.")
    users = {demo.accounts[u.pk].label: u for u in User.objects.filter(pk__in=demo.accounts)}
    if len(users) != len(demo.accounts) or not all(approved_account(user, demo) for user in users.values()):
        raise ValueError("The demo account list changed.")
    now = timezone.now()
    with transaction.atomic():
        staff_accounts(demo, users, moderator_password, admin_password)
        games = {game.title: game for game in Game.objects.all()}
        for number, (theme, genres) in enumerate(THEMES.items(), 1):
            IgdbFeatureName.objects.create(kind="themes", igdb_id=number, name=theme, observed_at=now)
            ids = [game.igdb_id for game in games.values() if game.genre in genres]
            IgdbGameMetadata.objects.filter(pk__in=ids).update(themes=[number], fetched_at=now)
        seed_people(users, games, now)
        return seed_steam(users, games, now)
