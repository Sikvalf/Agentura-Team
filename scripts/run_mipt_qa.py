"""Run the fixed MIPT QA set and produce transparent raw/adjusted metrics."""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from agent.application.mipt_service import MiptTravelService  # noqa: E402

DEFAULT_QA = PROJECT_ROOT / "data" / "mipt" / "qa" / "qa.jsonl"
KNOWN_DATA_ISSUES = {
    "Q-003": (
        "После уменьшения бюджета остаётся 120000 ₽. Ожидаемая сборка "
        "FL-412 + HT-301 стоит 128005 ₽, а тур TR-114 — 128000 ₽; "
        "оба варианта превышают бюджет."
    )
}
ENTITY_FIELDS = {
    "flight_id": "recommended_flight_id",
    "hotel_id": "recommended_hotel_id",
    "tour_id": "recommended_tour_id",
}


def load_cases(path: str | Path = DEFAULT_QA) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _metric(rows: list[dict[str, Any]], key: str) -> dict[str, Any]:
    scored = [row for row in rows if not row["known_data_issue"]]
    matched = sum(bool(row[key]) for row in rows)
    scored_matched = sum(bool(row[key]) for row in scored)
    return {
        "total": len(rows),
        "matched": matched,
        "accuracy": round(matched / len(rows), 4) if rows else None,
        "excluding_known_data_issues": {
            "total": len(scored),
            "matched": scored_matched,
            "accuracy": round(scored_matched / len(scored), 4) if scored else None,
        },
    }


def evaluate_cases(service: MiptTravelService, cases: list[dict[str, Any]]) -> dict[str, Any]:
    results = []
    for case in cases:
        actual = service.handle(case["user_request"], case.get("group_id"))
        actual_data = actual.model_dump(mode="json")
        actual_entities = {
            expected_name: actual_data.get(result_field)
            for expected_name, result_field in ENTITY_FIELDS.items()
        }
        expected_entities = case.get("expected_entities", {})
        entity_match = all(
            actual_entities.get(name) == value for name, value in expected_entities.items()
        )
        outcome_match = actual_data["outcome_type"] == case["expected_outcome_type"]
        results.append(
            {
                "case_id": case["case_id"],
                "category": case["category"],
                "expected_outcome_type": case["expected_outcome_type"],
                "expected_entities": expected_entities,
                "actual_outcome_type": actual_data["outcome_type"],
                "actual_entities": actual_entities,
                "outcome_match": outcome_match,
                "entity_match": entity_match,
                "known_data_issue": case["case_id"] in KNOWN_DATA_ISSUES,
                "data_issue": KNOWN_DATA_ISSUES.get(case["case_id"]),
                "decision_rationale": actual_data.get("decision_rationale")
                or actual_data.get("answer"),
                "issues": actual_data.get("issues", []),
            }
        )

    entity_rows = [row for row in results if row["expected_entities"]]
    by_category: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_outcome: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in results:
        by_category[row["category"]].append(row)
        by_outcome[row["expected_outcome_type"]].append(row)

    return {
        "total_cases": len(results),
        "outcomes": _metric(results, "outcome_match"),
        "entities": _metric(entity_rows, "entity_match"),
        "by_category": {
            name: _metric(rows, "outcome_match") for name, rows in sorted(by_category.items())
        },
        "by_expected_outcome": {
            name: _metric(rows, "outcome_match") for name, rows in sorted(by_outcome.items())
        },
        "known_data_issues": [
            {"case_id": case_id, "reason": reason} for case_id, reason in KNOWN_DATA_ISSUES.items()
        ],
        "cases": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qa", type=Path, default=DEFAULT_QA)
    parser.add_argument("--output", type=Path, help="Путь для JSON-отчёта")
    args = parser.parse_args()

    report = evaluate_cases(MiptTravelService(), load_cases(args.qa))
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)

    unresolved = [
        row
        for row in report["cases"]
        if not row["known_data_issue"] and not (row["outcome_match"] and row["entity_match"])
    ]
    return 1 if unresolved else 0


if __name__ == "__main__":
    raise SystemExit(main())
