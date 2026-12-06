"""Build the local MIPT SQLite fixture from the supplied CSV files."""

from __future__ import annotations

import argparse
import csv
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA_DIR = PROJECT_ROOT / "data" / "mipt" / "travelers"
DEFAULT_OUTPUT = PROJECT_ROOT / "data" / "mipt" / "travelers.sqlite"

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE travelers (
    traveler_id TEXT PRIMARY KEY,
    full_name TEXT NOT NULL,
    age INTEGER NOT NULL CHECK (age >= 0),
    citizenship TEXT NOT NULL,
    home_airport TEXT NOT NULL,
    loyalty_program TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE traveler_preferences (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    traveler_id TEXT NOT NULL REFERENCES travelers(traveler_id),
    preference_type TEXT NOT NULL,
    preference_value TEXT NOT NULL,
    comment TEXT NOT NULL DEFAULT ''
);

CREATE TABLE travel_groups (
    group_id TEXT PRIMARY KEY,
    origin_city TEXT NOT NULL,
    destination TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    budget_rub INTEGER NOT NULL CHECK (budget_rub >= 0),
    group_comment TEXT NOT NULL DEFAULT ''
);

CREATE TABLE group_members (
    group_id TEXT NOT NULL REFERENCES travel_groups(group_id),
    traveler_id TEXT NOT NULL REFERENCES travelers(traveler_id),
    role_in_group TEXT NOT NULL,
    PRIMARY KEY (group_id, traveler_id)
);

CREATE TABLE flights (
    flight_id TEXT PRIMARY KEY,
    origin_city TEXT NOT NULL,
    destination TEXT NOT NULL,
    price_rub INTEGER NOT NULL CHECK (price_rub >= 0),
    baggage_included INTEGER NOT NULL CHECK (baggage_included IN (0, 1)),
    stops INTEGER NOT NULL CHECK (stops >= 0),
    departure_time TEXT NOT NULL,
    arrival_time TEXT NOT NULL,
    fare_type TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE hotels (
    hotel_id TEXT PRIMARY KEY,
    destination TEXT NOT NULL,
    stars INTEGER NOT NULL CHECK (stars BETWEEN 1 AND 5),
    price_per_night_rub INTEGER NOT NULL CHECK (price_per_night_rub >= 0),
    breakfast_included INTEGER NOT NULL CHECK (breakfast_included IN (0, 1)),
    free_cancellation INTEGER NOT NULL CHECK (free_cancellation IN (0, 1)),
    rating REAL NOT NULL,
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE tours (
    tour_id TEXT PRIMARY KEY,
    destination TEXT NOT NULL,
    total_price_rub INTEGER NOT NULL CHECK (total_price_rub >= 0),
    includes_flight INTEGER NOT NULL CHECK (includes_flight IN (0, 1)),
    includes_transfer INTEGER NOT NULL CHECK (includes_transfer IN (0, 1)),
    hotel_id TEXT NOT NULL REFERENCES hotels(hotel_id),
    notes TEXT NOT NULL DEFAULT ''
);

CREATE INDEX idx_preferences_traveler ON traveler_preferences(traveler_id);
CREATE INDEX idx_group_members_group ON group_members(group_id);
CREATE INDEX idx_flights_route ON flights(origin_city, destination);
CREATE INDEX idx_hotels_destination ON hotels(destination);
CREATE INDEX idx_tours_destination ON tours(destination);
"""

TABLES: dict[str, tuple[str, dict[str, Any]]] = {
    "travelers": (
        "travelers.csv",
        {
            "traveler_id": str,
            "full_name": str,
            "age": int,
            "citizenship": str,
            "home_airport": str,
            "loyalty_program": str,
            "notes": str,
        },
    ),
    "traveler_preferences": (
        "traveler_preferences.csv",
        {
            "traveler_id": str,
            "preference_type": str,
            "preference_value": str,
            "comment": str,
        },
    ),
    "travel_groups": (
        "travel_groups.csv",
        {
            "group_id": str,
            "origin_city": str,
            "destination": str,
            "start_date": str,
            "end_date": str,
            "budget_rub": int,
            "group_comment": str,
        },
    ),
    "group_members": (
        "group_members.csv",
        {"group_id": str, "traveler_id": str, "role_in_group": str},
    ),
    "flights": (
        "flights.csv",
        {
            "flight_id": str,
            "origin_city": str,
            "destination": str,
            "price_rub": int,
            "baggage_included": int,
            "stops": int,
            "departure_time": str,
            "arrival_time": str,
            "fare_type": str,
            "notes": str,
        },
    ),
    "hotels": (
        "hotels.csv",
        {
            "hotel_id": str,
            "destination": str,
            "stars": int,
            "price_per_night_rub": int,
            "breakfast_included": int,
            "free_cancellation": int,
            "rating": float,
            "notes": str,
        },
    ),
    "tours": (
        "tours.csv",
        {
            "tour_id": str,
            "destination": str,
            "total_price_rub": int,
            "includes_flight": int,
            "includes_transfer": int,
            "hotel_id": str,
            "notes": str,
        },
    ),
}


def read_rows(path: Path, converters: dict[str, Any]) -> list[dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(f"Не найден файл данных: {path}")
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        missing = set(converters) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"В {path.name} отсутствуют поля: {', '.join(sorted(missing))}")
        return [
            {
                name: converter((row.get(name) or "").strip())
                for name, converter in converters.items()
            }
            for row in reader
        ]


def import_mipt_data(data_dir: Path = DEFAULT_DATA_DIR, output: Path = DEFAULT_OUTPUT) -> Path:
    """Create a complete fixture and atomically replace the previous generated DB."""
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.name + ".tmp")
    if temporary.exists():
        temporary.unlink()
    try:
        # sqlite3's context manager commits but does not close the connection,
        # and Windows refuses os.replace while the target is still open.
        with closing(sqlite3.connect(temporary)) as db, db:
            db.executescript(SCHEMA)
            for table, (filename, converters) in TABLES.items():
                rows = read_rows(data_dir / filename, converters)
                columns = list(converters)
                placeholders = ",".join("?" for _ in columns)
                db.executemany(
                    f"INSERT INTO {table} ({','.join(columns)}) VALUES ({placeholders})",
                    [[row[column] for column in columns] for row in rows],
                )
            db.execute("PRAGMA user_version = 1")
        os.replace(temporary, output)
    finally:
        if temporary.exists():
            temporary.unlink()
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    result = import_mipt_data(args.data_dir, args.output)
    print(result)


if __name__ == "__main__":
    main()
