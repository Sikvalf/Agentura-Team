"""Read-only, parameterized access to the MIPT travel fixture."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any


class MiptDataError(RuntimeError):
    pass


class GroupNotFoundError(MiptDataError):
    pass


class MiptRepository:
    def __init__(self, database_path: str | Path):
        self.database_path = Path(database_path)

    def connect(self) -> sqlite3.Connection:
        if not self.database_path.is_file():
            raise MiptDataError(
                f"База МФТИ не найдена: {self.database_path}. "
                "Запустите python3 scripts/import_mipt_data.py."
            )
        connection = sqlite3.connect(
            f"file:{self.database_path.as_posix()}?mode=ro", uri=True, timeout=5
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @staticmethod
    def _dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    def get_group(self, group_id: str) -> dict[str, Any]:
        with closing(self.connect()) as db:
            group = self._dict(
                db.execute("SELECT * FROM travel_groups WHERE group_id = ?", (group_id,)).fetchone()
            )
        if group is None:
            raise GroupNotFoundError(f"Неизвестная группа: {group_id}")
        return group

    def get_members(self, group_id: str) -> list[dict[str, Any]]:
        self.get_group(group_id)
        with closing(self.connect()) as db:
            members = [
                dict(row)
                for row in db.execute(
                    """
                    SELECT gm.role_in_group, t.*
                    FROM group_members AS gm
                    JOIN travelers AS t ON t.traveler_id = gm.traveler_id
                    WHERE gm.group_id = ?
                    ORDER BY t.traveler_id
                    """,
                    (group_id,),
                )
            ]
            preferences = [
                dict(row)
                for row in db.execute(
                    """
                    SELECT p.traveler_id, p.preference_type, p.preference_value, p.comment
                    FROM traveler_preferences AS p
                    JOIN group_members AS gm ON gm.traveler_id = p.traveler_id
                    WHERE gm.group_id = ?
                    ORDER BY p.id
                    """,
                    (group_id,),
                )
            ]
        by_traveler: dict[str, list[dict[str, Any]]] = {}
        for preference in preferences:
            by_traveler.setdefault(preference["traveler_id"], []).append(preference)
        for member in members:
            member["preferences"] = by_traveler.get(member["traveler_id"], [])
        return members

    def get_group_context(self, group_id: str) -> dict[str, Any]:
        return {"group": self.get_group(group_id), "members": self.get_members(group_id)}

    def list_groups(self) -> list[dict[str, Any]]:
        with closing(self.connect()) as db:
            return [
                dict(row) for row in db.execute("SELECT * FROM travel_groups ORDER BY group_id")
            ]

    def list_flights(self, origin_city: str, destination: str) -> list[dict[str, Any]]:
        with closing(self.connect()) as db:
            return [
                dict(row)
                for row in db.execute(
                    """
                    SELECT * FROM flights
                    WHERE origin_city = ? COLLATE NOCASE AND destination = ? COLLATE NOCASE
                    ORDER BY flight_id
                    """,
                    (origin_city, destination),
                )
            ]

    def list_hotels(self, destination: str) -> list[dict[str, Any]]:
        with closing(self.connect()) as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM hotels WHERE destination = ? COLLATE NOCASE ORDER BY hotel_id",
                    (destination,),
                )
            ]

    def list_tours(self, destination: str) -> list[dict[str, Any]]:
        with closing(self.connect()) as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM tours WHERE destination = ? COLLATE NOCASE ORDER BY tour_id",
                    (destination,),
                )
            ]

    def capabilities(self) -> dict[str, Any]:
        with closing(self.connect()) as db:
            destinations = [
                row[0]
                for row in db.execute(
                    "SELECT DISTINCT destination FROM travel_groups ORDER BY destination"
                )
            ]
            origins = [
                row[0]
                for row in db.execute(
                    "SELECT DISTINCT origin_city FROM travel_groups ORDER BY origin_city"
                )
            ]
        return {
            "groups": [group["group_id"] for group in self.list_groups()],
            "destinations": destinations,
            "origin_cities": origins,
            "services": ["flights", "hotels", "tours"],
            "synthetic_data": True,
        }
