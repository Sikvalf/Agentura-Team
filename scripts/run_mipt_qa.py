"""Run the fixed MIPT QA set and produce transparent raw/adjusted metrics."""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import sys
import time
import urllib.request
import uuid
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from agent.application.mipt_service import MiptTravelService  # noqa: E402

DEFAULT_DIALOGUES = PROJECT_ROOT / "tests" / "agent" / "fixtures" / "mipt_dialogues.jsonl"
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
    return evaluate_responses(
        lambda case: service.handle(case["user_request"], case.get("group_id")).model_dump(
            mode="json"
        ),
        cases,
    )


def evaluate_responses(respond: Callable[[dict], dict], cases: list[dict]) -> dict:
    results = []
    for case in cases:
        actual_data = respond(case)
        available = "GIGACHAT_UNAVAILABLE" not in actual_data.get("issues", [])
        actual_entities = {
            expected_name: actual_data.get(result_field)
            for expected_name, result_field in ENTITY_FIELDS.items()
        }
        expected_entities = case.get("expected_entities", {})
        entity_match = available and all(
            actual_entities.get(name) == value for name, value in expected_entities.items()
        )
        outcome_match = available and actual_data["outcome_type"] == case["expected_outcome_type"]
        budget_condition = actual_data.get("budget_condition") or {}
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
                "known_issue_safe": case["case_id"] != "Q-003"
                or (
                    outcome_match
                    and entity_match
                    and actual_data.get("budget_rub") == 120000
                    and actual_data.get("estimated_total_price_rub") == 128005
                    and budget_condition.get("minimum_budget_rub") == 128005
                    and budget_condition.get("increase_rub") == 8005
                    and "BUDGET_INCREASE_REQUIRES_CONFIRMATION" in actual_data.get("issues", [])
                ),
                "budget_condition": budget_condition or None,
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


class HttpTravelAgent:
    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")
        self.client = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

    def request(self, path: str, payload: dict | None = None) -> dict:
        data = None if payload is None else json.dumps(payload).encode()
        headers = (
            {}
            if data is None
            else {
                "Content-Type": "application/json",
                "Idempotency-Key": str(uuid.uuid4()),
            }
        )
        request = urllib.request.Request(self.base_url + path, data=data, headers=headers)
        with self.client.open(request, timeout=10) as response:
            return json.load(response)

    def start(self, group_id: str | None) -> str:
        return self.request("/api/v1/sessions", {"group_id": group_id})["session"]["id"]

    def send(self, session_id: str, text: str) -> dict:
        path = f"/api/v1/sessions/{session_id}"
        self.request(path + "/messages", {"text": text})
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            snapshot = self.request(path)
            status = snapshot["active_run"]["status"]
            if status == "completed":
                return snapshot["result"]
            if status not in {"queued", "running"}:
                return {"outcome_type": "run_failed", "issues": [status]}
            time.sleep(0.1)
        return {"outcome_type": "run_failed", "issues": ["timeout"]}


def evaluate_dialogues(agent: HttpTravelAgent, cases: list[dict]) -> dict:
    dialogues = []
    turns = []
    for case in cases:
        session_id = agent.start(case.get("group_id"))
        case_turns = []
        for turn in case["turns"]:
            result = agent.send(session_id, turn["text"])
            available = "GIGACHAT_UNAVAILABLE" not in result.get("issues", [])
            expected = turn["expect"]
            actual = {key: result.get(key) for key in expected}
            case_turns.append(
                {
                    "expected": expected,
                    "actual": actual,
                    "matched": available and actual == expected,
                    "outcome_match": available
                    and actual["outcome_type"] == expected["outcome_type"],
                    "issues": result.get("issues", []),
                    "known_data_issue": False,
                }
            )
        turns.extend(case_turns)
        dialogues.append(
            {
                "case_id": case["case_id"],
                "turns": case_turns,
                "known_data_issue": False,
                "matched": all(turn["matched"] for turn in case_turns),
            }
        )
    return {
        "complete_matches": _metric(dialogues, "matched"),
        "turn_matches": _metric(turns, "matched"),
        "outcomes": _metric(turns, "outcome_match"),
        "cases": dialogues,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qa", type=Path, default=DEFAULT_QA)
    parser.add_argument("--base-url", help="Проверить HTTP вместо прямого вызова сервиса")
    parser.add_argument("--dialogues", type=Path, default=DEFAULT_DIALOGUES)
    parser.add_argument(
        "--skip-llm-dialogues", action="store_true", help="Исключить диалоги для языковой модели"
    )
    parser.add_argument("--output", type=Path, help="Путь для JSON-отчёта")
    parser.add_argument(
        "--strict-reference",
        action="store_true",
        help="Вернуть ошибку при любом расхождении с преподавательским эталоном",
    )
    args = parser.parse_args()

    cases = load_cases(args.qa)
    if args.base_url:
        agent = HttpTravelAgent(args.base_url)
        meta = agent.request("/api/v1/meta")
        report = evaluate_responses(
            lambda case: agent.send(agent.start(case.get("group_id")), case["user_request"]), cases
        )
        report["llm_configured"] = meta["llm_configured"]
        dialogues = load_cases(args.dialogues)
        if args.skip_llm_dialogues:
            dialogues = [case for case in dialogues if not case.get("requires_llm")]
        report["dialogues"] = evaluate_dialogues(agent, dialogues)
    else:
        report = evaluate_cases(MiptTravelService(), cases)
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    # Windows consoles often use legacy encodings that cannot print characters like ₽.
    sys.stdout.reconfigure(errors="replace")
    print(rendered)

    unresolved = [
        row
        for row in report["cases"]
        if not row["known_issue_safe"]
        or (not row["known_data_issue"] and not (row["outcome_match"] and row["entity_match"]))
    ]
    if args.strict_reference and any(
        not (row["outcome_match"] and row["entity_match"]) for row in report["cases"]
    ):
        return 1
    dialogue_accuracy = report.get("dialogues", {}).get("complete_matches", {}).get("accuracy")
    return 1 if unresolved or dialogue_accuracy not in (1.0, None) else 0


if __name__ == "__main__":
    raise SystemExit(main())
