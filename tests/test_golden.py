from copy import deepcopy
from pathlib import Path
from unittest import TestCase

from pydantic import ValidationError

from api.benchmarks import metrics_for
from api.extraction import ExtractionPayload
from api.golden import GoldenRecord, match_reference

EXAMPLE = (
    Path(__file__).resolve().parents[1] / "frontend/public/golden-record.example.json"
)


class GoldenRecordTests(TestCase):
    def setUp(self):
        self.reference = GoldenRecord.model_validate_json(EXAMPLE.read_bytes())
        self.schedule = self.reference.schedules[0].model_dump()
        self.schedule.update(eligibility={"summary": ""}, citations=[])

    def test_missing_windows_and_wrong_phase_are_not_exact_matches(self):
        actual = deepcopy(self.schedule)
        actual["charges"][0]["applicability"]["phase"] = 3
        actual["periods"][0]["windows"][0]["start"] = "14:00"
        score = match_reference(self.reference, [actual])
        self.assertEqual(score["schedules_matched"], 1)
        self.assertEqual(score["charges_matched"], 0)
        self.assertEqual(score["charges_expected"], 2)

    def test_tier_components_score_independently_of_season_and_billing_unit(self):
        schedule = deepcopy(self.schedule)
        schedule["charges"] = [
            {
                "type": "energy",
                "value": None,
                "unit": "per kWh",
                "applicability": {"periods": [schedule["periods"][0]["name"]]},
                "tiers": [
                    {"basis": "kWh", "upper_bound": 300, "value": 0.099},
                    {"basis": "kWh", "upper_bound": None, "value": 0.079},
                ],
            }
        ]
        reference = GoldenRecord.model_validate({"schedules": [schedule]})
        actual = deepcopy(schedule)
        actual["charges"][0]["unit"] = "USD/kWh"
        self.assertEqual(match_reference(reference, [actual])["charges_matched"], 1)
        actual["charges"][0]["applicability"]["periods"] = []
        actual["charges"][0]["tiers"][0]["upper_bound"] = 250
        score = match_reference(reference, [actual])
        self.assertEqual(score["charges_matched"], 0)
        self.assertEqual(
            score["components"],
            {
                "amounts": {"matched": 2, "expected": 2},
                "tier_boundaries": {"matched": 1, "expected": 2},
                "periods": {"matched": 0, "expected": 1},
            },
        )

    def test_generation_schema_uses_typed_tiers_while_legacy_references_load(self):
        schema = ExtractionPayload.model_json_schema()["$defs"]
        self.assertEqual(
            schema["Charge"]["properties"]["tiers"]["anyOf"][0]["items"],
            {
                "anyOf": [
                    {"$ref": "#/$defs/BoundedTier"},
                    {"$ref": "#/$defs/OpenEndedTier"},
                ]
            },
        )
        self.assertCountEqual(
            schema["BoundedTier"]["required"],
            ["limit", "basis", "upper_bound", "value"],
        )
        self.assertNotIn("upper_bound", schema["OpenEndedTier"]["properties"])
        self.schedule["charges"][0]["tiers"] = [{"up_to_kwh": 300, "value": 0.099}]
        reference = GoldenRecord.model_validate({"schedules": [self.schedule]})
        self.assertEqual(
            reference.schedules[0].charges[0].tiers,
            [{"limit": "bounded", "basis": "kWh", "upper_bound": 300, "value": 0.099}],
        )

    def test_open_ended_tier_cannot_have_a_bound_and_timed_charge_needs_a_link(self):
        charge = self.schedule["charges"][0]
        charge["applicability"] = {"timing": "periods"}
        with self.assertRaisesRegex(ValidationError, "at least one period name"):
            GoldenRecord.model_validate({"schedules": [self.schedule]})
        charge["applicability"] = {"timing": "all_year"}
        charge["tiers"] = [
            {"limit": "open_ended", "upper_bound": 600, "basis": "kWh", "value": 0.079}
        ]
        with self.assertRaises(ValidationError):
            GoldenRecord.model_validate({"schedules": [self.schedule]})

    def test_subset_ignores_unlisted_schedules_and_counts_duplicate_charges(self):
        extra = {**self.schedule, "schedule_code": "RS", "schedule_name": "Other"}
        duplicate = deepcopy(self.schedule)
        duplicate["charges"].append(duplicate["charges"][0])
        scored = match_reference(self.reference, [duplicate, extra])
        self.assertEqual(scored["charges_matched"], 2)
        self.assertEqual(scored["charges_reported"], 3)
        self.assertIsNone(scored["schedules_reported"])
        self.reference.complete_document = True
        scored = match_reference(self.reference, [duplicate, extra])
        self.assertEqual(scored["schedules_reported"], 2)
        self.assertEqual(scored["charges_reported"], 5)

    def test_falls_back_to_name_when_a_code_is_missing(self):
        actual = deepcopy(self.schedule)
        actual["schedule_code"] = None
        actual["periods"][0]["windows"][0]["days"].reverse()
        self.assertEqual(
            match_reference(self.reference, [actual])["charges_matched"], 2
        )
        actual["schedule_name"] = "Another rate"
        self.assertEqual(
            match_reference(self.reference, [actual])["schedules_matched"], 0
        )

    def test_month_only_period_scores_ignore_a_redundant_full_week(self):
        schedule = deepcopy(self.schedule)
        period = schedule["periods"][0]
        period["windows"] = [{"months": [6, 7, 8, 9, 10], "season": "Summer"}]
        reference = GoldenRecord.model_validate({"schedules": [schedule]})
        actual = deepcopy(schedule)
        actual["periods"][0]["name"] = "June through October"
        for charge in actual["charges"]:
            if charge["applicability"]["periods"]:
                charge["applicability"]["periods"] = ["June through October"]
        window = actual["periods"][0]["windows"][0]
        window["season"] = None
        window["days"] = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        window.update(
            start="00:00", end="24:00", season_start="06-01", season_end="10-31"
        )
        self.assertEqual(
            match_reference(reference, [actual])["components"]["periods"]["matched"], 1
        )
        self.assertEqual(match_reference(reference, [actual])["charges_matched"], 2)
        window["days"].pop()
        self.assertEqual(
            match_reference(reference, [actual])["components"]["periods"]["matched"], 0
        )

    def test_percent_unit_alias_preserves_the_printed_magnitude(self):
        schedule = deepcopy(self.schedule)
        schedule["charges"] = [
            {"type": "city_dividend", "value": 5, "unit": "percent of total bill"}
        ]
        reference = GoldenRecord.model_validate({"schedules": [schedule]})
        actual = deepcopy(schedule)
        actual["charges"][0]["unit"] = "% of the total bill"
        self.assertEqual(match_reference(reference, [actual])["charges_matched"], 1)
        actual["charges"][0]["value"] = 0.05
        self.assertEqual(match_reference(reference, [actual])["charges_matched"], 0)

    def test_rejects_duplicate_schedule_codes_and_undefined_periods(self):
        with self.assertRaisesRegex(ValidationError, "unique codes"):
            GoldenRecord.model_validate({"schedules": [self.schedule, self.schedule]})
        self.schedule["periods"] = []
        with self.assertRaisesRegex(ValidationError, "corresponding period"):
            GoldenRecord.model_validate({"schedules": [self.schedule]})

    def test_practical_metrics_are_available_without_reference(self):
        scan = {
            "status": "completed",
            "model": "fixture",
            "total": 2,
            "completed": 2,
            "elapsed_seconds": 5,
            "results": [
                {
                    "page_start": 1,
                    "page_end": 2,
                    "schedules": [
                        {
                            **self.schedule,
                            "validation": {"status": "passed", "issues": []},
                            "citations": [
                                {
                                    "field": "charges[0].value",
                                    "page": 1,
                                    "snippet": "$0.45",
                                }
                            ],
                        }
                    ],
                }
            ],
        }
        metrics = metrics_for(scan)
        self.assertEqual(metrics["seconds_per_excerpt"], 2.5)
        self.assertEqual(metrics["charge_amounts"], 2)
        self.assertEqual(metrics["cited_charge_amounts"], 1)
        self.assertNotIn("reference", metrics)
        self.assertEqual(
            metrics_for(scan, self.reference)["reference"]["charges_matched"], 2
        )
