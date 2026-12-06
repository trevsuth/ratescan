"""Reference matching for model comparisons."""

import json
from collections import Counter
from typing import Annotated, Literal

from pydantic import BaseModel, Field, FiniteFloat, model_validator

from api.commodities import Commodity
from api.extraction import (
    BillingUnit,
    ChargeApplicability,
    RatePeriod,
    Schedule,
    StoredTier,
)
from api.tariffs import code_key, normalized


class GoldenCharge(BaseModel):
    type: Annotated[str, Field(min_length=1)]
    value: FiniteFloat | None
    unit: BillingUnit | None = None
    applicability: ChargeApplicability = Field(default_factory=ChargeApplicability)
    tiers: list[StoredTier] | None = None


class GoldenSchedule(BaseModel):
    schedule_name: Annotated[str, Field(min_length=1)]
    schedule_code: str | None = None
    commodity: Commodity | None = None
    service_phase: Literal[1, 3] | None = None
    periods: list[RatePeriod] = Field(default_factory=list)
    charges: list[GoldenCharge]

    @model_validator(mode="after")
    def validate_period_references(self):
        names = {normalized(period.name) for period in self.periods}
        if len(names) != len(self.periods) or "" in names:
            raise ValueError(
                "Period names must be unique and nonempty within a schedule."
            )
        for charge in self.charges:
            if any(
                normalized(name) not in names for name in charge.applicability.periods
            ):
                raise ValueError(
                    "Each charge period must have a corresponding period definition."
                )
        return self


class GoldenRecord(BaseModel):
    complete_document: bool = False
    schedules: Annotated[list[GoldenSchedule], Field(min_length=1, max_length=500)]

    @model_validator(mode="after")
    def validate_schedule_identities(self):
        keys = [schedule_key(schedule) for schedule in self.schedules]
        if len(set(keys)) != len(keys) or ("name", "") in keys:
            raise ValueError(
                "Schedules must have unique codes or unique nonempty names."
            )
        return self


def schedule_key(schedule):
    code = code_key(schedule.schedule_code)
    return ("code", code) if code else ("name", normalized(schedule.schedule_name))


def reference_key(actual, expected, names):
    key = schedule_key(actual)
    if key in expected:
        return key
    matches = names.get(normalized(actual.schedule_name), [])
    if len(matches) == 1 and (key[0] == "name" or matches[0][0] == "name"):
        return matches[0]
    return None


def window_key(window):
    month_only = window.covers_whole_months()
    return (
        "" if month_only else window.start or "",
        "" if month_only else window.end or "",
        () if month_only else tuple(sorted(set(window.days))),
        tuple(sorted(set(window.months))),
        "" if month_only else normalized(window.season or ""),
        "" if month_only else window.season_start or "",
        "" if month_only else window.season_end or "",
        normalized(window.timezone or ""),
        normalized(window.holiday_rule or ""),
    )


def billing_unit_key(unit):
    label = normalized(unit or "")
    for prefix in ("usd/", "$/"):
        if label.startswith(prefix):
            return f"per {label[len(prefix) :].strip()}"
    for prefix in ("% of ", "percentage of ", "percent of "):
        if label.startswith(prefix):
            return f"percent of {label[len(prefix) :].removeprefix('the ')}"
    return label


def resolved_period_key(linked_periods):
    if linked_periods and all(windows for _, windows in linked_periods):
        return tuple(sorted({("", windows) for _, windows in linked_periods}))
    return linked_periods


def charge_keys(schedule):
    periods = {
        normalized(period.name): tuple(
            sorted({window_key(window) for window in period.windows})
        )
        for period in schedule.periods
    }
    for charge in schedule.charges:
        applicability = charge.applicability
        linked_periods = {normalized(name) for name in applicability.periods}
        yield (
            normalized(charge.type),
            charge.value,
            billing_unit_key(charge.unit),
            applicability.phase or schedule.service_phase,
            resolved_period_key(
                tuple((name, periods.get(name)) for name in sorted(linked_periods))
            ),
            json.dumps(charge.tiers or [], sort_keys=True),
        )


def component_counts(charges):
    amounts, boundaries, periods = Counter(), Counter(), Counter()
    for (schedule, charge), count in charges.items():
        kind, value, _, _, linked_periods, tiers_json = charge
        if value is not None and tiers_json == "[]":
            amounts[schedule, kind, None, value] += count
        for index, tier in enumerate(json.loads(tiers_json)):
            if (
                not isinstance(tier, dict)
                or not {"basis", "limit", "value"} <= tier.keys()
            ):
                continue
            basis = tier["basis"]
            boundary = tier.get("upper_bound")
            rate = tier["value"]
            if not isinstance(basis, str) or not isinstance(rate, (int, float)):
                continue
            if boundary is not None and not isinstance(boundary, (int, float)):
                continue
            amounts[schedule, kind, index, rate] += count
            boundaries[schedule, kind, index, normalized(basis), boundary] += count
        if linked_periods and all(windows for _, windows in linked_periods):
            periods[
                schedule, kind, tuple(sorted(windows for _, windows in linked_periods))
            ] += count
    return {"amounts": amounts, "tier_boundaries": boundaries, "periods": periods}


def match_reference(reference, results):
    expected = {schedule_key(schedule): schedule for schedule in reference.schedules}
    names = {}
    for key, schedule in expected.items():
        names.setdefault(normalized(schedule.schedule_name), []).append(key)
    matched_schedules = set()
    expected_charges = Counter(
        (key, charge)
        for key, schedule in expected.items()
        for charge in charge_keys(schedule)
    )
    matched_candidates = Counter()
    extra_charges = 0
    for result in results:
        actual = Schedule.model_validate(result)
        key = reference_key(actual, expected, names)
        if key is None:
            extra_charges += len(actual.charges)
            continue
        matched_schedules.add(key)
        matched_candidates.update((key, charge) for charge in charge_keys(actual))
    expected_components = component_counts(expected_charges)
    actual_components = component_counts(matched_candidates)
    return {
        "schedules_matched": len(matched_schedules),
        "schedules_expected": len(expected),
        "schedules_reported": len(results) if reference.complete_document else None,
        "charges_matched": sum((expected_charges & matched_candidates).values()),
        "charges_expected": sum(expected_charges.values()),
        "charges_reported": sum(matched_candidates.values())
        + (extra_charges if reference.complete_document else 0),
        "components": {
            name: {
                "matched": sum((expected & actual_components[name]).values()),
                "expected": sum(expected.values()),
            }
            for name, expected in expected_components.items()
        },
    }
