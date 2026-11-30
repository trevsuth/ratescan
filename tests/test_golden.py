from copy import deepcopy
from pathlib import Path
from unittest import TestCase

from pydantic import ValidationError

from api.benchmarks import metrics_for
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
