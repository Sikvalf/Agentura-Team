import sqlite3
from pathlib import Path

import pytest

from agent.integrations.mipt_sqlite import GroupNotFoundError, MiptRepository
from scripts.import_mipt_data import import_mipt_data

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data" / "mipt" / "travelers"


@pytest.fixture
def repository(tmp_path):
    database = import_mipt_data(DATA_DIR, tmp_path / "mipt.sqlite")
    return MiptRepository(database)


def test_import_is_repeatable_and_creates_typed_data(tmp_path):
    database = import_mipt_data(DATA_DIR, tmp_path / "mipt.sqlite")
    first = database.read_bytes()
    import_mipt_data(DATA_DIR, database)
    assert database.read_bytes() == first
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT COUNT(*) FROM travelers").fetchone()[0] == 10
        assert db.execute("SELECT COUNT(*) FROM flights").fetchone()[0] == 12
        assert db.execute("PRAGMA foreign_key_list(tours)").fetchall()
    with MiptRepository(database).connect() as db:
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_group_contains_members_and_their_preferences(repository):
    context = repository.get_group_context("G-0001")
    assert context["group"]["destination"] == "IST"
    assert len(context["members"]) == 3
    child = next(member for member in context["members"] if member["traveler_id"] == "T-0003")
    assert child["age"] == 6
    assert child["preferences"][0]["preference_value"] == "avoid_night_arrival"
    mother = next(member for member in context["members"] if member["traveler_id"] == "T-0002")
    assert {item["preference_value"] for item in mother["preferences"]} == {
        "4plus",
        "breakfast",
    }


def test_inventory_queries_are_scoped_to_route_and_destination(repository):
    flights = repository.list_flights("Moscow", "IST")
    assert [item["flight_id"] for item in flights] == ["FL-102", "FL-118"]
    assert flights[0]["baggage_included"] == 1
    hotels = repository.list_hotels("IST")
    assert [item["hotel_id"] for item in hotels] == ["HT-045", "HT-052"]
    assert repository.list_tours("IST") == []


def test_visa_risk_is_available_in_group_context(repository):
    context = repository.get_group_context("G-0006")
    member = next(item for item in context["members"] if item["traveler_id"] == "T-0010")
    assert member["preferences"][0]["preference_value"] == "visa_check"


def test_unknown_group_fails_explicitly(repository):
    with pytest.raises(GroupNotFoundError):
        repository.get_group("G-UNKNOWN")


def test_capabilities_come_from_actual_data(repository):
    capabilities = repository.capabilities()
    assert len(capabilities["groups"]) == 6
    assert "BCN" in capabilities["destinations"]
    assert capabilities["services"] == ["flights", "hotels", "tours"]
