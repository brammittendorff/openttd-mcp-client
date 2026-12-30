"""Names behind the numbers of OpenTTD 16.0. Used by game.py (memory of the official Windows game) and link_game.py (the bot's own client)."""
import datetime
from pathlib import Path

VTYPES = ["train", "road", "ship", "aircraft"]
TILE_TYPES = ["clear", "railway", "road", "house", "trees", "station", "water", "void", "industry",
              "tunnel/bridge", "object"]
ORDERS = ["nothing", "go to station", "go to depot", "loading", "leaving station", "dummy", "go to waypoint",
          "conditional", "implicit stop"]
FACILITIES = {0: "train", 1: "truck", 2: "bus", 3: "airport", 4: "dock", 7: "waypoint"}
EXPENSES = ["construction", "new_vehicles", "train_running", "road_running", "aircraft_running", "ship_running",
            "property", "train_income", "road_income", "aircraft_income", "ship_income", "loan_interest", "other"]
SPECIAL_OWNERS = {0x0F: "town", 0x10: "nobody", 0x11: "water", 0x12: "deity"}
ENGINE_NAMES = (Path(__file__).parent / "engine_names.txt").read_text(encoding="utf-8").splitlines()


class MemError(RuntimeError):
    """The game cannot be read now."""


def ymd(days):
    """OpenTTD date (days since year 0, proleptic Gregorian) to ISO text."""
    try:
        return (datetime.date(1, 1, 1) + datetime.timedelta(days=days - 366)).isoformat()
    except (OverflowError, ValueError):
        return None
