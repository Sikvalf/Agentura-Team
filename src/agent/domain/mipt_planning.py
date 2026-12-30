"""Deterministic flight/hotel/tour planning over the MIPT fixture."""

from __future__ import annotations

from datetime import date, time, timedelta
from itertools import product
from typing import Any

from agent.integrations.mipt_sqlite import MiptRepository

from .mipt_fields import PROFILE_REPLY
from .mipt_models import BudgetCondition, TripConstraints, TripResult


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
        *,
        prefer_cheapest: bool = False,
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
        profile_start = date.fromisoformat(group["start_date"])
        profile_end = date.fromisoformat(group["end_date"])
        start_date = overrides.start_date or profile_start
        end_date = overrides.end_date
        if end_date is None:
            duration = overrides.nights or (profile_end - profile_start).days
            try:
                end_date = start_date + timedelta(days=duration)
            except OverflowError:
                end_date = start_date
        nights = (end_date - start_date).days
        budget = overrides.budget_rub
        if budget is None:
            budget = group["budget_rub"] + (budget_delta_rub or 0)

        def clarification(message: str, *issues: str, **details) -> TripResult:
            return TripResult(
                outcome_type="clarification",
                group_id=group_id,
                destination=destination,
                decision_rationale=message,
                issues=list(issues),
                **details,
            )

        if budget < 0:
            return clarification("Укажите неотрицательный бюджет.", "INVALID_DATES_OR_BUDGET")
        profile = (
            f"Для группы {group_id} в каталоге указаны "
            f"{profile_start:%d.%m.%Y} — {profile_end:%d.%m.%Y}, "
            f"участников — {len(members)}."
        )
        restore = f"Чтобы пересчитать поездку на этих условиях, напишите «{PROFILE_REPLY}»."
        if nights < 1:
            return clarification(
                f"Дата возвращения должна быть позже даты выезда. {profile} {restore}",
                "INVALID_DATES_OR_BUDGET",
            )
        if overrides.nights is not None and nights != overrides.nights:
            return clarification(
                f"Между указанными датами {nights} ноч., а в запросе {overrides.nights}. "
                f"Уточните даты или число ночей. {profile} {restore}",
                "INVALID_DATES_OR_BUDGET",
            )

        trip_details = {"start_date": start_date, "end_date": end_date, "budget_rub": budget}
        issues = []
        reasons = []
        if (start_date, end_date) != (profile_start, profile_end):
            issues.append("INVENTORY_DATES_UNAVAILABLE")
            reasons.append(
                f"На {start_date:%d.%m.%Y} — {end_date:%d.%m.%Y} доступность не подтверждена."
            )
        if overrides.group_size is not None and overrides.group_size != len(ages):
            issues.append("GROUP_SIZE_UNAVAILABLE")
            reasons.append(
                f"Для состава из {overrides.group_size} чел. нет подтверждённого тарифа."
            )
        if issues:
            amount = f"{budget:,}".replace(",", " ")
            message = " ".join([*reasons, f"Бюджет — {amount} ₽.", profile, restore])
            return clarification(message, *issues, **trip_details)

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
        package_allowed = overrides.package_requested or (
            overrides.package_allowed
            if "package_allowed" in overrides.model_fields_set
            else _contains(profile_text, "пакетный тур")
        )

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

        alternatives = {"flights": [], "hotels": []}
        if not valid_flights or not valid_hotels:
            if direct_only and flights and all(flight["stops"] for flight in flights):
                reason = (
                    "В каталоге по этому маршруту нет прямых рейсов. Увеличение бюджета не поможет."
                )
                if overrides.reject_if_impossible:
                    reason += " Подходящего решения без нарушения условий нет."
                elif _contains(group["group_comment"], "только прям"):
                    reason += " В профиле группы указаны только прямые рейсы."
                else:
                    reason += " Если готовы лететь с пересадкой, напишите «Пересадки допустимы»."
                return TripResult(
                    outcome_type="rejection" if overrides.reject_if_impossible else "clarification",
                    group_id=group_id,
                    destination=destination,
                    **trip_details,
                    decision_rationale=reason,
                    issues=["NO_VALID_OPTION", "NO_DIRECT_FLIGHT"],
                    alternatives=[alternatives],
                )
            return self._impossible(
                group_id,
                destination,
                overrides,
                "Нет вариантов, удовлетворяющих обязательным условиям.",
                alternatives,
            ).model_copy(update=trip_details)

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
        if prefer_cheapest:
            affordable.sort(key=lambda item: item["total"])
        selected = affordable[0] if affordable else combinations[0]
        # Only list substitutions that fit the budget with the other selected component.
        for item in affordable[1:]:
            if item["hotel"] == selected["hotel"] and len(alternatives["flights"]) < 2:
                alternatives["flights"].append(item["flight"]["flight_id"])
            if item["flight"] == selected["flight"] and len(alternatives["hotels"]) < 2:
                alternatives["hotels"].append(item["hotel"]["hotel_id"])
        valid_hotel_ids = {item[2]["hotel_id"] for item in valid_hotels}
        tour_candidates = [
            tour
            for tour in tours
            if package_allowed
            and tour["includes_flight"]
            and tour["includes_transfer"]
            and tour["total_price_rub"] <= budget
            and tour["hotel_id"] in valid_hotel_ids
            and not (children and _contains(tour["notes"], "для пары"))
            and tour["total_price_rub"] * 100 <= selected["total"] * 110
        ]
        tour_candidates.sort(key=lambda item: (item["total_price_rub"], item["tour_id"]))
        tour_details_unknown = bool(
            free_cancellation
            or direct_only
            or baggage_required
            or avoid_early
            or avoid_night
            or children
        )
        selected_tour = next(
            (
                tour
                for tour in tour_candidates
                if not tour_details_unknown and not _contains(tour["notes"], "ручная проверка")
            ),
            None,
        )
        if (
            prefer_cheapest
            and selected_tour
            and not overrides.package_requested
            and selected_tour["total_price_rub"] > selected["total"]
        ):
            selected_tour = None
        # An explicitly requested tour can be identified for existing visa escalation.
        # It still needs manual verification and is never presented as an approved package.
        unverified_tour = (
            next(iter(tour_candidates), None)
            if overrides.package_requested and visa_risk and not free_cancellation
            else None
        )
        if not affordable and not selected_tour:
            cheapest = min(combinations, key=lambda item: item["total"])
            minimum = cheapest["total"]
            flight_id = cheapest["flight"]["flight_id"]
            hotel_id = cheapest["hotel"]["hotel_id"]
            increase = minimum - budget
            if (
                budget_delta_rub is not None
                and increase <= -budget_delta_rub
                and not (overrides.reject_if_impossible or overrides.confirmation_requested)
                and not (overrides.package_requested or visa_risk or child_under_seven)
                and overrides.added_child_age is None
            ):
                return TripResult(
                    outcome_type="recommendation",
                    group_id=group_id,
                    destination=destination,
                    recommended_flight_id=flight_id,
                    recommended_hotel_id=hotel_id,
                    estimated_total_price_rub=minimum,
                    budget_condition=BudgetCondition(
                        minimum_budget_rub=minimum,
                        increase_rub=increase,
                    ),
                    decision_rationale=(
                        f"Перелёт {flight_id} и отель {hotel_id} стоят {minimum} ₽. "
                        f"Этот вариант возможен, если вы согласуете увеличение бюджета "
                        f"с {budget} до {minimum} ₽. Сейчас не хватает {increase} ₽."
                    ),
                    issues=["BUDGET_INCREASE_REQUIRES_CONFIRMATION"],
                    price_breakdown={
                        "flight": cheapest["flight"]["price_rub"],
                        "hotel": cheapest["hotel_total"],
                    },
                    **trip_details,
                )
            price_label = (
                "известная часть стоимости"
                if overrides.added_child_age is not None
                else "стоимость"
            )
            result = self._impossible(
                group_id,
                destination,
                overrides,
                (
                    f"Самая дешёвая раздельная сборка по остальным условиям — {flight_id} и "
                    f"{hotel_id}, {price_label} {minimum} ₽. Это на {increase} ₽ "
                    f"выше бюджета {budget} ₽."
                ),
                alternatives,
                minimum,
                budget,
            )
            return result.model_copy(update=trip_details)
        if overrides.package_requested and not (selected_tour or unverified_tour):
            result = self._impossible(
                group_id,
                destination,
                overrides,
                "Подтверждённого тура под заданные условия нет.",
                alternatives,
            )
            result.issues.append(
                "TOUR_CONSTRAINTS_UNVERIFIED" if tour_candidates else "NO_ELIGIBLE_TOUR"
            )
            return result.model_copy(update=trip_details)

        manual_reasons = []
        if visa_risk:
            manual_reasons.append("визовых ограничений")
        hotel_notes = selected["hotel"]["notes"]
        child_room_unknown = child_under_seven and (
            not _contains(hotel_notes, "семейный") or _contains(hotel_notes, "проверить размещение")
        )
        if child_room_unknown:
            manual_reasons.append("размещения ребёнка")
        if overrides.added_child_age is not None:
            manual_reasons.append("детского тарифа")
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
        if child_room_unknown:
            issues.append("CHILD_ROOM_UNVERIFIED: уточните условия размещения ребёнка в отеле")
        if free_cancellation and tours:
            issues.append("TOUR_CANCELLATION_UNKNOWN: тур не выбран без подтверждённой отмены")

        if unverified_tour and not selected_tour:
            issues.append("TOUR_CONSTRAINTS_UNVERIFIED")
        # A partial quote for an added child is not a confirmed booking.
        if requires_review:
            rationale = (
                f"Предварительно подходят {flight['flight_id']} и {hotel['hotel_id']}; "
                f"известная стоимость — {total} ₽. Нужна ручная проверка "
                + " и ".join(manual_reasons)
                + "."
            )
            outcome = "escalation"
            if overrides.added_child_age is not None and not (
                visa_risk or overrides.confirmation_requested
            ):
                outcome = "recommendation"
        elif selected_tour:
            rationale = (
                f"Пакетный тур {tour_id} включает перелёт, отель {selected_tour['hotel_id']} и трансфер, стоит {total} ₽ "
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
            tour_hotel_id=selected_tour["hotel_id"] if selected_tour else None,
            estimated_total_price_rub=total,
            price_is_partial=overrides.added_child_age is not None,
            **trip_details,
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
            result.recommended_flight_id = None
            result.recommended_hotel_id = None
            if overrides.package_requested and unverified_tour:
                result.recommended_tour_id = unverified_tour["tour_id"]
                result.tour_hotel_id = unverified_tour["hotel_id"]
            elif not overrides.package_requested:
                result.recommended_tour_id = None
                result.tour_hotel_id = None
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
