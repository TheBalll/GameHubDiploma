
import requests


STEAM_SEARCH_URL = (
    "https://store.steampowered.com/api/storesearch/"
)
HTTP_TIMEOUT = (3.05, 10)


def search_steam_games(name, limit=5):
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Game name cannot be empty.")

    if not isinstance(limit, int) or not 1 <= limit <= 20:
        raise ValueError("Limit must be between 1 and 20.")

    response = requests.get(
        STEAM_SEARCH_URL,
        params={
            "term": name.strip(),
            "l": "english",
            "cc": "us",
        },
        timeout=HTTP_TIMEOUT,
    )

    response.raise_for_status()

    data = response.json()
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ValueError("Steam returned an invalid search response.")

    games = []

    for item in items[:limit]:
        steam_id = item.get("id") if isinstance(item, dict) else None
        title = item.get("name") if isinstance(item, dict) else None
        if type(steam_id) is not int or not 0 < steam_id <= 2**32 - 1 or not isinstance(title, str) or not title.strip():
            raise ValueError("Steam returned an invalid search result.")

        games.append({
            "id": steam_id,
            "title": title,
            "image": item["tiny_image"] if isinstance(item.get("tiny_image"), str) else "",
            "source": "steam",
        })

    return games

def get_steam_game_by_id(steam_id):
    if not isinstance(steam_id, int) or steam_id <= 0:
        raise ValueError("Invalid Steam game ID.")

    response = requests.get(
        "https://store.steampowered.com/api/appdetails/",
        params={
            "appids": steam_id,
            "l": "english",
            "cc": "us",
        },
        timeout=HTTP_TIMEOUT,
        allow_redirects=False,
    )

    response.raise_for_status()

    result = response.json()
    game_data = result.get(str(steam_id)) if isinstance(result, dict) else None
    if not isinstance(game_data, dict) or type(game_data.get("success")) is not bool:
        raise ValueError("Steam returned an invalid product response.")
    if not game_data["success"]:
        return None

    data = game_data.get("data")
    if not isinstance(data, dict) or type(data.get("steam_appid")) is not int or data["steam_appid"] != steam_id:
        raise ValueError("Steam returned an unexpected AppID.")
    return data
