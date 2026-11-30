"""Reference matching for model comparisons."""

import json
from collections import Counter
from typing import Annotated, Literal

from pydantic import BaseModel, Field, FiniteFloat, model_validator

from api.extraction import ChargeApplicability, RatePeriod, Schedule
from api.tariffs import code_key, normalized


class GoldenCharge(BaseModel):
    type: Annotated[str, Field(min_length=1)]
    value: FiniteFloat | None
    unit: str | None = None
    applicability: ChargeApplicability = Field(default_factory=ChargeApplicability)
    tiers: list | None = None


class GoldenSchedule(BaseModel):
    schedule_name: Annotated[str, Field(min_length=1)]
    schedule_code: str | None = None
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
    return (
        window.start or "",
        window.end or "",
        tuple(sorted(set(window.days))),
        tuple(sorted(set(window.months))),
        normalized(window.season or ""),
        window.season_start or "",
        window.season_end or "",
        normalized(window.timezone or ""),
        normalized(window.holiday_rule or ""),
    )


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
            normalized(charge.unit or ""),
            applicability.phase or schedule.service_phase,
            tuple((name, periods.get(name)) for name in sorted(linked_periods)),
            json.dumps(charge.tiers or [], sort_keys=True),
        )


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
    return {
        "schedules_matched": len(matched_schedules),
        "schedules_expected": len(expected),
        "schedules_reported": len(results) if reference.complete_document else None,
        "charges_matched": sum((expected_charges & matched_candidates).values()),
        "charges_expected": sum(expected_charges.values()),
        "charges_reported": sum(matched_candidates.values())
        + (extra_charges if reference.complete_document else 0),
    }
