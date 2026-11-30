from .igdb import query_igdb


POPSCORE_LIMIT = 240
POPSCORE_NAME = "most wishlisted upcoming"


def _is_steam_record(row):
    source = row.get("external_popularity_source")
    return isinstance(source, dict) and str(source.get("name", "")).casefold() == "steam"


def load_steam_popularity_type():
    rows = query_igdb("popularity_types", "fields id,name,external_popularity_source.name; limit 50;")
    if not isinstance(rows, list):
        raise ValueError("Invalid IGDB popularity types.")
    ids = {
        row["id"] for row in rows if isinstance(row, dict)
        and str(row.get("name", "")).casefold() == POPSCORE_NAME and _is_steam_record(row)
        and type(row.get("id")) is int and 0 < row["id"] <= 2**63 - 1
    }
    if len(ids) != 1:
        raise ValueError("IGDB did not identify a unique Steam upcoming popularity type.")
    return ids.pop()


def fetch_steam_popularity(type_id):
    rows = query_igdb(
        "popularity_primitives",
        "fields game_id,value,external_popularity_source.name; "
        f"where popularity_type = {type_id}; sort value desc; limit {POPSCORE_LIMIT};",
    )
    if not isinstance(rows, list) or len(rows) > POPSCORE_LIMIT:
        raise ValueError("Invalid IGDB popularity response.")
    scores = {}
    for row in rows:
        if not isinstance(row, dict) or not _is_steam_record(row):
            raise ValueError("Invalid IGDB Steam popularity record.")
        game_id, value = row.get("game_id"), row.get("value")
        if type(game_id) is not int or not 0 < game_id <= 2**63 - 1 or type(value) not in (int, float):
            raise ValueError("Invalid IGDB popularity value or identity.")
        if not 0 <= value < float("inf"):
            raise ValueError("Invalid IGDB popularity value.")
        if value > 0:
            scores[game_id] = max(value, scores.get(game_id, 0))
    return dict(sorted(scores.items(), key=lambda item: (-item[1], item[0])))
