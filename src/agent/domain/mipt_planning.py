"""Deterministic flight/hotel/tour planning over the MIPT fixture."""

from __future__ import annotations

from datetime import date, time
from itertools import product
from typing import Any

from agent.integrations.mipt_sqlite import MiptRepository

from .mipt_models import TripConstraints, TripResult


def _before_07(value: str) -> bool:
    return time.fromisoformat(value) < time(7, 0)


def _night_arrival(value: str) -> bool:
    return time.fromisoformat(value) >= time(23, 0)


def _contains(data: Any, needle: str) -> bool:
    return needle in str(data).casefold().replace("ё", "е")


class MiptPlanner:
    def __init__(self, repository: MiptRepository):
        self.repository = repository

    def plan(
        self,
        group_id: str,
        overrides: TripConstraints | None = None,
        budget_delta_rub: int | None = None,
    ) -> TripResult:
        overrides = overrides or TripConstraints()
        context = self.repository.get_group_context(group_id)
        group = context["group"]
        members = context["members"]
        preferences = [item for member in members for item in member["preferences"]]
        profile_text = " ".join(
            [group["group_comment"]]
            + [member["notes"] for member in members]
            + [item["comment"] for item in preferences]
        )
        ages = [member["age"] for member in members]
        if overrides.added_child_age is not None:
            ages.append(overrides.added_child_age)
        children = [age for age in ages if age < 18]
        child_under_seven = any(age < 7 for age in children)
        visa_risk = any(
            item["preference_type"] == "restriction" and item["preference_value"] == "visa_check"
            for item in preferences
        ) or _contains(profile_text, "визов")

        destination = overrides.destination or group["destination"]
        start_date = overrides.start_date or date.fromisoformat(group["start_date"])
        end_date = overrides.end_date or date.fromisoformat(group["end_date"])
        nights = (end_date - start_date).days
        budget = overrides.budget_rub
        if budget is None:
            budget = group["budget_rub"] + (budget_delta_rub or 0)
        if nights < 1 or budget < 0:
            return TripResult(
                outcome_type="clarification",
                group_id=group_id,
                destination=destination,
                decision_rationale="Нужны корректные даты поездки и неотрицательный бюджет.",
                issues=["INVALID_DATES_OR_BUDGET"],
            )

        direct_only = overrides.direct_only or _contains(group["group_comment"], "только прям")
        min_stars = overrides.min_stars
        if min_stars is None and any(item["preference_value"] == "4plus" for item in preferences):
            min_stars = 4
        if _contains(group["group_comment"], "только 5*"):
            min_stars = 5
        breakfast_required = overrides.breakfast_required or any(
            item["preference_value"] == "breakfast" and _contains(item["comment"], "обязат")
            for item in preferences
        )
        free_cancellation = overrides.free_cancellation_required or any(
            item["preference_value"] == "free" for item in preferences
        )
        baggage_required = overrides.baggage_required or any(
            item["preference_value"] == "included" and item["preference_type"] == "baggage"
            for item in preferences
        )
        avoid_early = overrides.avoid_early_departure or any(
            item["preference_type"] == "departure_time" and _contains(item["comment"], "избегает")
            for item in preferences
        )
        avoid_night = overrides.avoid_night_arrival or (
            bool(children)
            and any(item["preference_value"] == "avoid_night_arrival" for item in preferences)
        )
        short_layover_preferred = any(
            item["preference_value"] == "max_2h" for item in preferences
        ) or _contains(profile_text, "без лишних пересадок")
        beach_preferred = any(
            item["preference_value"] == "quiet_beach" for item in preferences
        ) or _contains(profile_text, "пляж")
        city_center_preferred = any(
            item["preference_value"] == "city_center" for item in preferences
        )
        comfort_schedule = _contains(profile_text, "комфортный график")
        package_allowed = overrides.package_allowed or _contains(profile_text, "пакетный тур")

        flights = self.repository.list_flights(group["origin_city"], destination)
        hotels = self.repository.list_hotels(destination)
        tours = self.repository.list_tours(destination)

        valid_flights = []
        for flight in flights:
            violations = []
            if direct_only and flight["stops"]:
                violations.append("DIRECT_ONLY")
            if baggage_required and not flight["baggage_included"]:
                violations.append("BAGGAGE_REQUIRED")
            if avoid_early and _before_07(flight["departure_time"]):
                violations.append("EARLY_DEPARTURE")
            if avoid_night and _night_arrival(flight["arrival_time"]):
                violations.append("NIGHT_ARRIVAL")
            if violations:
                continue
            soft_score = 0.0
            if short_layover_preferred and _contains(flight["notes"], "длинная пересадка"):
                soft_score += 4
            if short_layover_preferred:
                soft_score += flight["stops"] * 0.5
            if comfort_schedule and _before_07(flight["departure_time"]):
                soft_score += 3
            if children and not flight["baggage_included"]:
                soft_score += 2
            if nights >= 7 and not flight["baggage_included"]:
                soft_score += 1
            valid_flights.append((soft_score, flight["price_rub"], flight))
        valid_flights.sort(key=lambda item: (item[0], item[1], item[2]["flight_id"]))

        valid_hotels = []
        for hotel in hotels:
            violations = []
            if min_stars is not None and hotel["stars"] < min_stars:
                violations.append("HOTEL_CLASS")
            if breakfast_required and not hotel["breakfast_included"]:
                violations.append("BREAKFAST_REQUIRED")
            if free_cancellation and not hotel["free_cancellation"]:
                violations.append("FREE_CANCELLATION_REQUIRED")
            if hotel["rating"] < 7.5 and not _contains(profile_text, "бюджет"):
                violations.append("RATING_TOO_LOW")
            if violations:
                continue
            soft_score = 0.0
            if beach_preferred:
                soft_score += -2 if _contains(hotel["notes"], "пляж") else 1
            if city_center_preferred:
                soft_score += -1 if _contains(hotel["notes"], "центр") else 0.5
            if child_under_seven and _contains(hotel["notes"], "семейный"):
                soft_score -= 1
            valid_hotels.append((soft_score, hotel["price_per_night_rub"], hotel))
        valid_hotels.sort(key=lambda item: (item[0], item[1], item[2]["hotel_id"]))

        alternatives = {
            "flights": [item[2]["flight_id"] for item in valid_flights[1:3]],
            "hotels": [item[2]["hotel_id"] for item in valid_hotels[1:3]],
        }
        if not valid_flights or not valid_hotels:
            return self._impossible(
                group_id,
                destination,
                overrides,
                "Нет вариантов, удовлетворяющих обязательным условиям.",
                alternatives,
            )

        combinations = []
        for flight_item, hotel_item in product(valid_flights, valid_hotels):
            flight, hotel = flight_item[2], hotel_item[2]
            hotel_total = hotel["price_per_night_rub"] * nights
            total = flight["price_rub"] + hotel_total
            combinations.append(
                {
                    "soft_score": flight_item[0] + hotel_item[0],
                    "total": total,
                    "flight": flight,
                    "hotel": hotel,
                    "hotel_total": hotel_total,
                }
            )
        combinations.sort(
            key=lambda item: (
                item["soft_score"],
                item["total"],
                item["flight"]["flight_id"],
                item["hotel"]["hotel_id"],
            )
        )
        affordable = [item for item in combinations if item["total"] <= budget]
        if not affordable:
            minimum = min(item["total"] for item in combinations)
            return self._impossible(
                group_id,
                destination,
                overrides,
                f"Минимальная подходящая сборка стоит {minimum} ₽, что превышает бюджет {budget} ₽.",
                alternatives,
                minimum,
                budget,
            )
        selected = affordable[0]

        selected_tour = None
        if package_allowed and not free_cancellation:
            tour_candidates = []
            for tour in tours:
                if not tour["includes_flight"] or not tour["includes_transfer"]:
                    continue
                if tour["total_price_rub"] > budget:
                    continue
                if children and _contains(tour["notes"], "для пары"):
                    continue
                if tour["hotel_id"] != selected["hotel"]["hotel_id"]:
                    matching = next(
                        (item for item in valid_hotels if item[2]["hotel_id"] == tour["hotel_id"]),
                        None,
                    )
                    if matching is None:
                        continue
                if tour["total_price_rub"] <= selected["total"] * 1.10:
                    tour_candidates.append(tour)
            if tour_candidates:
                selected_tour = sorted(
                    tour_candidates, key=lambda item: (item["total_price_rub"], item["tour_id"])
                )[0]
        if overrides.package_requested:
            requested = [
                tour
                for tour in tours
                if tour["total_price_rub"] <= budget
                and tour["includes_flight"]
                and tour["includes_transfer"]
            ]
            selected_tour = requested[0] if requested else selected_tour

        manual_reasons = []
        if visa_risk:
            manual_reasons.append("визовых ограничений")
        if child_under_seven and (
            _contains(selected["hotel"]["notes"], "проверить размещение")
            or _contains(profile_text, "визов")
        ):
            manual_reasons.append("размещения ребёнка")
        requires_review = bool(manual_reasons)

        flight = selected["flight"]
        hotel = selected["hotel"]
        price_breakdown = {
            "flight": flight["price_rub"],
            "hotel": selected["hotel_total"],
        }
        total = selected["total"]
        tour_id = None
        if selected_tour:
            tour_id = selected_tour["tour_id"]
            total = selected_tour["total_price_rub"]
            price_breakdown = {"tour": total}

        applied_rules = ["BUDGET_TOTAL"]
        if baggage_required:
            applied_rules.append("FLIGHT_BAGGAGE")
        if avoid_early:
            applied_rules.append("FLIGHT_EARLY_DEPARTURE")
        if avoid_night:
            applied_rules.append("FLIGHT_NIGHT_ARRIVAL")
        if breakfast_required:
            applied_rules.append("HOTEL_BREAKFAST")
        if free_cancellation:
            applied_rules.append("HOTEL_FREE_CANCELLATION")
        if selected_tour:
            applied_rules.append("TOUR_10_PERCENT")
        if requires_review:
            applied_rules.append("MANUAL_REVIEW")

        issues = []
        if overrides.added_child_age is not None:
            issues.append(
                "CHILD_PRICE_NOT_AVAILABLE: стоимость пересчитана только по известным тарифам"
            )
        if free_cancellation and tours:
            issues.append("TOUR_CANCELLATION_UNKNOWN: тур не выбран без подтверждённой отмены")

        if requires_review:
            rationale = (
                f"Предварительно подходят {flight['flight_id']} и {hotel['hotel_id']}; "
                f"известная стоимость — {total} ₽. Нужна ручная проверка "
                + " и ".join(manual_reasons)
                + "."
            )
            outcome = "escalation"
        elif selected_tour:
            rationale = (
                f"Пакетный тур {tour_id} включает перелёт, отель и трансфер, стоит {total} ₽ "
                f"и отличается от раздельной сборки не более чем на 10%. "
                f"Базовые рекомендации: {flight['flight_id']} и {hotel['hotel_id']}."
            )
            outcome = "recommendation"
        else:
            rationale = (
                f"Выбраны {flight['flight_id']} и {hotel['hotel_id']}: они проходят обязательные "
                f"условия и профильные предпочтения. Стоимость — {total} ₽ при бюджете {budget} ₽."
            )
            outcome = "recommendation"

        result = TripResult(
            outcome_type=outcome,
            group_id=group_id,
            destination=destination,
            recommended_flight_id=flight["flight_id"],
            recommended_hotel_id=hotel["hotel_id"],
            recommended_tour_id=tour_id,
            estimated_total_price_rub=total,
            decision_rationale=rationale,
            issues=issues,
            applied_rules=applied_rules,
            price_breakdown=price_breakdown,
            alternatives=[alternatives],
            requires_manual_review=requires_review,
        )
        if requires_review and overrides.confirmation_requested:
            result.decision_rationale = (
                "Автоматически подтвердить вариант нельзя: требуется ручная проверка "
                + " и ".join(manual_reasons)
                + "."
            )
            result.estimated_total_price_rub = None
            result.price_breakdown = {}
            if overrides.package_requested and tour_id:
                result.recommended_flight_id = None
                result.recommended_hotel_id = None
            else:
                result.recommended_flight_id = None
                result.recommended_hotel_id = None
                result.recommended_tour_id = None
        return result

    @staticmethod
    def _impossible(
        group_id: str,
        destination: str,
        overrides: TripConstraints,
        reason: str,
        alternatives: dict[str, list[str]],
        minimum: int | None = None,
        budget: int | None = None,
    ) -> TripResult:
        rejection = overrides.reject_if_impossible
        rationale = reason
        if rejection:
            rationale += " Подходящего решения без нарушения условий нет."
        else:
            rationale += " Уточните, какое ограничение можно изменить: перелёт, отель или бюджет."
        issues = ["NO_VALID_OPTION"]
        if minimum is not None and budget is not None:
            issues.append(f"BUDGET_EXCEEDED: minimum={minimum}, budget={budget}")
        return TripResult(
            outcome_type="rejection" if rejection else "clarification",
            group_id=group_id,
            destination=destination,
            decision_rationale=rationale,
            issues=issues,
            alternatives=[alternatives],
        )
